"""FastAPI backend for the yt-dlp Web UI (M1)."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import threading
import uuid
import unicodedata
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Iterator, Literal
from urllib.parse import urlparse

import yt_dlp
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

ROOT_DIR = Path(__file__).resolve().parents[1]
STATIC_DIR = ROOT_DIR / "static"
DOWNLOAD_DIR = ROOT_DIR / "downloads"
DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)

# Cốc Cốc stores its Chromium profile under this default Windows location.
# Override COCCOC_PROFILE_PATH if the browser uses a different profile folder.
COCCOC_PROFILE_DIR = Path(
    os.environ.get(
        "COCCOC_PROFILE_PATH",
        str(Path.home() / "AppData/Local/CocCoc/Browser/User Data/Default"),
    )
).expanduser()
COCCOC_USER_DATA_DIR = COCCOC_PROFILE_DIR.parent

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("yt-dlp-web-ui")
executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="yt-dlp")
tasks: dict[str, dict[str, Any]] = {}
tasks_lock = threading.Lock()
cancel_events: dict[str, threading.Event] = {}
LIBRARY_FILE = DOWNLOAD_DIR / ".library.json"
library_lock = threading.Lock()
_YT_ID = re.compile(r"(?:[?&]v=|youtu\.be/|/shorts/|/embed/|/live/)([\w-]{11})")
_TASK_PREFIX = re.compile(r"^[0-9a-f]{32}-")
ACTIVE_STATES = {"queued", "starting", "downloading", "processing"}

app = FastAPI(
    title="yt-dlp Web UI",
    version="0.2.0",
    description="A responsive browser interface for the yt-dlp engine.",
)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


class MP4Options(BaseModel):
    max_height: Literal[360, 480, 720, 1080] | None = None
    max_mb: int | None = Field(default=None, ge=1, le=100000)


class URLRequest(MP4Options):
    url: str = Field(min_length=8, max_length=4096)
    overwrite: bool = False


class ChannelListRequest(BaseModel):
    url: str = Field(min_length=8, max_length=4096)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=50, ge=1, le=100)


class CancelRequest(BaseModel):
    task_ids: list[str]


class BatchRequest(MP4Options):
    urls: list[str]
    format: str
    overwrite: bool = False
    folder: str = ""


MAX_BATCH = 100
_CHANNEL_PATH = re.compile(r"^/(@[^/]+|channel/[^/]+|c/[^/]+|user/[^/]+)/?$")


def channel_videos_url(url: str) -> str:
    """Point a bare YouTube channel URL at its Videos tab."""
    parsed = urlparse(url)
    host = parsed.hostname or ""
    if (host == "youtube.com" or host.endswith(".youtube.com")) and _CHANNEL_PATH.match(parsed.path):
        return parsed._replace(path=parsed.path.rstrip("/") + "/videos", query="", fragment="").geturl()
    return url


def validate_public_http_url(raw_url: str) -> str:
    """Accept HTTP(S) URLs and reject obvious local/private network targets."""
    parsed = urlparse(raw_url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise HTTPException(status_code=400, detail="Please enter a valid HTTP or HTTPS URL.")
    if parsed.username or parsed.password:
        raise HTTPException(status_code=400, detail="URLs containing embedded credentials are not accepted.")
    try:
        addresses = socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
        for item in addresses:
            address = ipaddress.ip_address(item[4][0])
            if not address.is_global:
                raise HTTPException(status_code=400, detail="Links to local or private network addresses are not allowed.")
    except socket.gaierror:
        raise HTTPException(status_code=400, detail="The URL host could not be resolved.") from None
    except ValueError:
        raise HTTPException(status_code=400, detail="The URL host or port is invalid.") from None
    return raw_url.strip()


def _find_coccoc_cookie_db(profile_dir: Path) -> Path:
    """Find the active Chromium cookie DB without scanning extension storage."""
    candidates = (
        profile_dir / "Network" / "Cookies",
        profile_dir / "Cookies",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(
        f"Cốc Cốc cookie database was not found in profile: {profile_dir}"
    )


def _sqlite_snapshot(source: Path, destination: Path) -> None:
    """Create a transactionally consistent SQLite snapshot, including WAL data."""
    # Open the live browser database in SQLite read-only mode from the
    # start. PRAGMA query_only alone is not equivalent: sqlite3.connect()
    # otherwise first requests a read-write connection, which can fail for
    # Chromium's live Cookies database even when read-only access is allowed.
    # Path.as_uri() safely quotes Windows drive letters and spaces.
    src = None
    dst = None
    stage = "opening source database in read-only mode"
    try:
        source_uri = source.resolve().as_uri() + "?mode=ro"
        src = sqlite3.connect(source_uri, uri=True, timeout=15)
        src.execute("PRAGMA query_only = ON")
        stage = "opening destination snapshot database"
        dst = sqlite3.connect(str(destination.resolve()), timeout=15)
        stage = "copying SQLite database with backup API"
        src.backup(dst, pages=256, sleep=0.1)
        dst.commit()
    except (sqlite3.Error, OSError) as exc:
        raise RuntimeError(
            f"SQLite snapshot failed while {stage}; "
            f"source={source.resolve()}; destination={destination.resolve()}; "
            f"destination_parent_exists={destination.parent.is_dir()}; "
            f"destination_parent_writable={os.access(destination.parent, os.W_OK)}; "
            f"cause={type(exc).__name__}: {exc}"
        ) from exc
    finally:
        if dst is not None:
            dst.close()
        if src is not None:
            src.close()


@contextmanager
def coccoc_cookie_options(options: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Give yt-dlp a private snapshot of Cốc Cốc cookies.

    yt-dlp's Chromium reader copies the live Cookies DB with shutil.copy().
    On Windows that copy can fail while Cốc Cốc has the database open. SQLite's
    backup API reads a consistent snapshot instead, including committed WAL
    pages. Local State is copied so yt-dlp can use the browser's local
    encryption metadata. Temporary sensitive files are removed on exit.
    """
    configured = dict(options)
    cookie_file = os.environ.get("YT_DLP_COOKIES_FILE")
    if cookie_file:
        source = Path(cookie_file).expanduser().resolve()
        if not source.is_file():
            raise FileNotFoundError(f"Configured cookies.txt file was not found: {source}")
        with source.open("r", encoding="utf-8-sig") as handle:
            header = handle.readline().strip()
        if header not in {"# Netscape HTTP Cookie File", "# HTTP Cookie File"}:
            raise ValueError("Configured cookies file must use the Netscape cookies.txt format.")
        with tempfile.TemporaryDirectory(prefix="yt-dlp-cookies-") as temp_root:
            snapshot_file = Path(temp_root) / "cookies.txt"
            shutil.copyfile(source, snapshot_file)
            configured["cookiefile"] = str(snapshot_file)
            yield configured
            return
    # Keep the newer Web UI variable as a compatibility alias.
    cookies_file = os.environ.get("YT_DLP_WEB_UI_COOKIES_FILE")
    if cookies_file:
        configured["cookiefile"] = cookies_file
        yield configured
        return
    if not COCCOC_PROFILE_DIR.is_dir():
        yield configured
        return

    cookie_db = _find_coccoc_cookie_db(COCCOC_PROFILE_DIR)
    with tempfile.TemporaryDirectory(prefix="yt-dlp-coccoc-") as temp_root:
        snapshot_user_data = Path(temp_root) / "User Data"
        snapshot_profile = snapshot_user_data / COCCOC_PROFILE_DIR.name
        snapshot_cookie_db = snapshot_profile / cookie_db.relative_to(COCCOC_PROFILE_DIR)
        snapshot_cookie_db.parent.mkdir(parents=True, exist_ok=True)

        try:
            _sqlite_snapshot(cookie_db, snapshot_cookie_db)
            local_state = COCCOC_USER_DATA_DIR / "Local State"
            if local_state.is_file():
                shutil.copy2(local_state, snapshot_user_data / "Local State")
        except (RuntimeError, sqlite3.Error, OSError) as exc:
            # Do not block public videos because the browser profile is
            # unreadable: continue without cookies and log the cause.
            logger.warning(
                "Cốc Cốc cookie snapshot unavailable; continuing without "
                "browser cookies. Videos that require sign-in may fail. "
                "Set YT_DLP_WEB_UI_COOKIES_FILE to a cookies.txt to use "
                "explicit cookies. Cause: %s: %s",
                type(exc).__name__,
                exc,
            )
            yield configured
            return

        configured["cookiesfrombrowser"] = (
            "chrome",
            str(snapshot_profile),
            None,
            None,
        )
        yield configured


def open_ydl(options: dict[str, Any]) -> yt_dlp.YoutubeDL:
    """Create YoutubeDL; if browser cookies cannot be decrypted, retry without them."""
    try:
        ydl = yt_dlp.YoutubeDL(options)
        if "cookiesfrombrowser" in options:
            ydl.cookiejar  # loaded lazily; force it now so decryption errors surface here
        return ydl
    except yt_dlp.utils.DownloadError as exc:
        if "cookiesfrombrowser" not in options:
            raise
        logger.warning(
            "Browser cookies could not be loaded (%s); continuing without cookies. "
            "Chromium App-Bound Encryption cannot be decrypted by yt-dlp; "
            "set YT_DLP_WEB_UI_COOKIES_FILE to use a cookies.txt instead.",
            exc,
        )
        fallback = {k: v for k, v in options.items() if k != "cookiesfrombrowser"}
        return yt_dlp.YoutubeDL(fallback)


def video_key(url: str) -> str:
    """Stable id for a video: the YouTube id when present, otherwise the URL."""
    match = _YT_ID.search(url)
    return match.group(1) if match else url


def _load_library() -> dict[str, Any]:
    try:
        return json.loads(LIBRARY_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def downloaded_file(key: str, media_type: str) -> str | None:
    """Return the saved file name if this video was downloaded in this format and the file still exists."""
    with library_lock:
        entry = _load_library().get(f"{key}:{media_type}")
    if entry and (DOWNLOAD_DIR / entry["filename"]).is_file():
        return entry["filename"]
    return None


def record_download(key: str, media_type: str, filename: str) -> None:
    with library_lock:
        library = _load_library()
        library[f"{key}:{media_type}"] = {"filename": filename}
        temp = LIBRARY_FILE.with_suffix(".tmp")
        temp.write_text(json.dumps(library, ensure_ascii=False), encoding="utf-8")
        temp.replace(LIBRARY_FILE)


def is_in_progress(key: str, media_type: str) -> bool:
    with tasks_lock:
        return any(
            task["media_type"] == media_type and task["state"] in ACTIVE_STATES
            and video_key(task["url"]) == key
            for task in tasks.values()
        )


def find_duplicate(url: str, media_type: str) -> tuple[str, str] | None:
    """Return ("downloaded", filename) or ("in_progress", "") if this video+format already exists or is running."""
    key = video_key(url)
    filename = downloaded_file(key, media_type)
    if filename:
        return "downloaded", filename
    if is_in_progress(key, media_type):
        return "in_progress", ""
    return None


def download_name(name: str) -> str:
    name = name.translate(str.maketrans("đĐ", "dD"))
    name = "".join(c for c in unicodedata.normalize("NFD", name) if not unicodedata.combining(c))
    name = "-".join(name.strip(" .").split()) or "Video"
    if re.match(r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", name, re.I):
        name = "_" + name
    return name


def resolve_folder(raw: str) -> Path:
    """Folder for a download list: empty = downloads/, relative = inside downloads/, absolute = as given."""
    raw = (raw or "").strip()
    if not raw:
        return DOWNLOAD_DIR
    path = Path(raw)
    if ".." in path.parts:
        raise HTTPException(status_code=400, detail="Folder must not contain '..'.")
    if path.is_absolute() and path.name:
        base = path.parent
        while not base.exists() and base != base.parent:
            base = base.parent
        path = base.joinpath(*(download_name(p) for p in path.relative_to(base).parts))
    elif not path.is_absolute():
        if path.anchor:
            raise HTTPException(status_code=400, detail="Use a full path or a relative folder name.")
        path = DOWNLOAD_DIR.joinpath(*(download_name(p) for p in path.parts))
        if DOWNLOAD_DIR.resolve() not in path.resolve().parents:
            raise HTTPException(status_code=400, detail="A relative folder must stay inside the downloads folder.")
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"Cannot use folder {path}: {exc}") from None
    return path


def update_task(task_id: str, **changes: Any) -> None:
    with tasks_lock:
        if task_id in tasks:
            tasks[task_id].update(changes)


def progress_hook(task_id: str):
    def hook(data: dict[str, Any]) -> None:
        cancel = cancel_events.get(task_id)
        if cancel is not None and cancel.is_set():
            raise yt_dlp.utils.DownloadCancelled()
        status = data.get("status")
        info = data.get("info_dict") or {}
        phase = "media"
        if info.get("vcodec") == "none":
            phase = "audio"
        elif info.get("acodec") == "none":
            phase = "video"
        if status == "downloading":
            total = data.get("total_bytes") or data.get("total_bytes_estimate")
            downloaded = data.get("downloaded_bytes", 0)
            percent = round(downloaded * 100 / total, 1) if total else None
            update_task(
                task_id,
                state="downloading",
                phase=phase,
                percent=percent,
                downloaded_bytes=downloaded,
                total_bytes=total,
                speed=data.get("速度") or data.get("speed"),
                eta=data.get("eta"),
            )
        elif status == "finished":
            update_task(task_id, state="downloading", phase=phase, percent=100)
    return hook


def processing_hook(task_id: str):
    def hook(data: dict[str, Any]) -> None:
        merging = data.get("postprocessor") == "Merger" and data.get("status") != "finished"
        update_task(task_id, state="processing", phase="merging" if merging else "processing",
                    percent=None, message="Merging MP4…" if merging else "Finalizing media…")
    return hook


def publish_download(path: Path, prefix: str) -> Path:
    title = download_name(path.stem.removeprefix(prefix))
    number = 1
    while True:
        suffix = "" if number == 1 else f"-{number}"
        dest = path.with_name(title + suffix + path.suffix)
        try:
            dest.touch(exist_ok=False)
        except FileExistsError:
            number += 1
            continue
        try:
            path.replace(dest)
        except OSError:
            dest.unlink(missing_ok=True)
            raise
        return dest


def fit_mp4(path: Path, limit: int, cancel: threading.Event) -> None:
    if path.stat().st_size <= limit:
        return
    with tempfile.TemporaryDirectory(dir=path.parent) as work:
        encoded = Path(work) / "encoded.mp4"
        duration = float(subprocess.check_output([
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "csv=p=0", str(path)], text=True, timeout=60))
        budget = int(limit * 8 * 0.93 / duration)
        audio = min(96000, budget // 5)
        for factor in (1, 0.75):
            video = int((budget - audio) * factor)
            if video < 16000:
                break
            with subprocess.Popen([
                "ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(path),
                "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "libx264", "-b:v", str(video),
                "-c:a", "aac", "-b:a", str(audio), str(encoded)]) as proc:
                while proc.poll() is None:
                    if cancel.wait(0.25):
                        proc.kill()
                        raise RuntimeError("Cancelled")
                if proc.returncode:
                    raise RuntimeError("FFmpeg không thể nén video.")
            if 0 < encoded.stat().st_size <= limit:
                encoded.replace(path)
                return
        raise ValueError("Không thể nén video đủ nhỏ. Hãy tăng giới hạn MB.")


def run_download(task_id: str, url: str, media_type: str, batch: bool = False, overwrite: bool = False, folder: Path | None = None, max_height: int | None = None, max_mb: int | None = None) -> None:
    target = folder or DOWNLOAD_DIR
    prefix = f"{task_id}-"
    cancel = cancel_events.setdefault(task_id, threading.Event())
    if cancel.is_set():
        update_task(task_id, state="cancelled", message="Cancelled.")
        return
    options: dict[str, Any] = {
        "outtmpl": str(target / (prefix + "%(title).160B.%(ext)s")),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "progress_hooks": [progress_hook(task_id)],
        "concurrent_fragment_downloads": 4,
        "postprocessor_hooks": [processing_hook(task_id)],
        "restrictfilenames": False,
        "windowsfilenames": True,
    }
    if batch:
        # Space out requests in a batch to reduce the chance of throttling.
        options.update({"sleep_interval": 3, "max_sleep_interval": 8})
    if media_type == "mp3":
        options.update({
            "format": "bestaudio/best",
            "postprocessors": [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "192",
            }],
        })
    else:
        options.update({
            "format": "/".join(f + (f"[height<={max_height}]" if max_height else "") + audio
                               for f, audio in (("bv*[ext=mp4]", "+ba[ext=m4a]"), ("b[ext=mp4]", ""), ("b", ""))),
            "merge_output_format": "mp4",
            "postprocessors": [{
                "key": "FFmpegVideoConvertor",
                "preferedformat": "mp4",
            }],
        })

    try:
        update_task(task_id, state="starting", message="Reading local Cốc Cốc cookies…")
        with coccoc_cookie_options(options) as cookie_options:
            with open_ydl(cookie_options) as ydl:
                ydl.download([url])
        matches = sorted(target.glob(prefix + "*"), key=lambda p: p.stat().st_mtime, reverse=True)
        matches = [p for p in matches if p.is_file() and p.suffix.lower() not in {".part", ".ytdl"}]
        if not matches:
            raise RuntimeError("Download finished but the output file could not be located.")
        output = matches[0].resolve()
        if target.resolve() not in output.parents:
            raise RuntimeError("Output path validation failed.")
        key = video_key(url)
        if media_type == "mp4" and max_mb and output.stat().st_size > max_mb * 1_000_000:
            update_task(task_id, state="processing", phase="compressing", message="Đang nén MP4…")
            try:
                fit_mp4(output, max_mb * 1_000_000, cancel)
            except Exception:
                output.unlink(missing_ok=True)
                raise
        previous = downloaded_file(key, media_type)
        output = publish_download(output, prefix)
        try:
            stored = str(output.relative_to(DOWNLOAD_DIR.resolve()))
        except ValueError:
            stored = str(output)
        record_download(key, media_type, stored)
        if overwrite and previous and (DOWNLOAD_DIR / previous).resolve() != output:
            try:
                (DOWNLOAD_DIR / previous).unlink()
            except OSError:
                logger.warning("Could not remove previous download %s", previous)
        update_task(
            task_id,
            state="completed",
            percent=100,
            filename=output.name,
            filepath=str(output),
            message="Your file is ready.",
        )
    except Exception as exc:  # yt-dlp raises several extractor/postprocessor exception types
        if cancel.is_set():
            for leftover in target.glob(prefix + "*"):
                try:
                    leftover.unlink()
                except OSError:
                    pass
            update_task(task_id, state="cancelled", message="Cancelled.")
            return
        logger.exception("Download task %s failed", task_id)
        update_task(task_id, state="error", error=str(exc)[:500], message="Download failed.")


def queue_download(url: str, media_type: str, batch: bool = False, overwrite: bool = False, folder: Path | None = None, max_height: int | None = None, max_mb: int | None = None) -> str:
    task_id = uuid.uuid4().hex
    cancel_events[task_id] = threading.Event()
    with tasks_lock:
        tasks[task_id] = {
            "task_id": task_id,
            "media_type": media_type,
            "url": url,
            "state": "queued",
            "percent": 0,
            "message": "Queued",
            "filename": None,
            "error": None,
        }
    executor.submit(run_download, task_id, url, media_type, batch, overwrite, folder, max_height, max_mb)
    return task_id


def list_channel(url: str, offset: int, limit: int) -> dict[str, Any]:
    """Read a channel's video list (metadata only; nothing is downloaded)."""
    options = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "extract_flat": "in_playlist",
        "playlist_items": f"{offset + 1}:{offset + limit}",
    }
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(channel_videos_url(url), download=False)
    items = []
    for entry in info.get("entries") or []:
        if not entry or not entry.get("id"):
            continue
        thumbnails = entry.get("thumbnails") or []
        items.append({
            "id": entry["id"],
            "title": entry.get("title"),
            "duration": entry.get("duration"),
            "upload_date": entry.get("upload_date"),
            "thumbnail": thumbnails[0]["url"] if thumbnails else f"https://i.ytimg.com/vi/{entry['id']}/mqdefault.jpg",
            "url": entry.get("url") or f"https://www.youtube.com/watch?v={entry['id']}",
            "downloaded": {fmt: downloaded_file(entry["id"], fmt) is not None for fmt in ("mp4", "mp3")},
            "downloading": {fmt: is_in_progress(entry["id"], fmt) for fmt in ("mp4", "mp3")},
        })
    return {
        "channel": info.get("title") or info.get("uploader"),
        "items": items,
        "has_more": len(items) == limit,
    }


@app.post("/api/channel/list")
async def channel_list(request: ChannelListRequest) -> dict[str, Any]:
    url = validate_public_http_url(request.url)
    try:
        return await __import__("asyncio").to_thread(list_channel, url, request.offset, request.limit)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Could not read channel: {type(exc).__name__}: {str(exc)[:900]}") from None


@app.post("/api/download/batch")
async def create_batch(request: BatchRequest) -> dict[str, Any]:
    if request.format not in {"mp4", "mp3"}:
        raise HTTPException(status_code=404, detail="Unknown download format.")
    if not 1 <= len(request.urls) <= MAX_BATCH:
        raise HTTPException(status_code=400, detail=f"A batch must contain 1-{MAX_BATCH} URLs.")
    urls = [validate_public_http_url(item) for item in request.urls]
    folder = resolve_folder(request.folder)
    batch = len(urls) > 1
    queued, skipped, seen = [], [], set()
    for u in urls:
        key = video_key(u)
        duplicate = None if request.overwrite else find_duplicate(u, request.format)
        if key in seen or duplicate:
            skipped.append({"url": u, "reason": duplicate[0] if duplicate else "in_progress",
                            "filename": duplicate[1] if duplicate else ""})
            continue
        seen.add(key)
        queued.append({"task_id": queue_download(u, request.format, batch, request.overwrite, folder, request.max_height, request.max_mb), "url": u})
    return {"tasks": queued, "skipped": skipped}


def library_entries() -> list[dict[str, Any]]:
    """Downloaded files recorded by the app that still exist on disk."""
    with library_lock:
        library = _load_library()
    entries = []
    for lib_key, entry in library.items():
        path = DOWNLOAD_DIR / entry["filename"]
        if not path.is_file():
            continue
        entries.append({
            "id": hashlib.sha1(lib_key.encode()).hexdigest()[:16],
            "title": _TASK_PREFIX.sub("", path.stem),
            "format": lib_key.rpartition(":")[2],
            "path": path,
            "mtime": path.stat().st_mtime,
        })
    return entries


def folder_label(folder: Path) -> str:
    try:
        relative = folder.resolve().relative_to(DOWNLOAD_DIR.resolve())
    except ValueError:
        return str(folder)
    return str(relative) if str(relative) != "." else "downloads"


@app.get("/api/library")
async def library() -> dict[str, Any]:
    groups: dict[Path, list[dict[str, Any]]] = {}
    for entry in sorted(library_entries(), key=lambda e: e["mtime"], reverse=True):
        groups.setdefault(entry["path"].parent.resolve(), []).append(
            {key: entry[key] for key in ("id", "title", "format")})
    return {"folders": [{"folder": folder_label(path), "path": str(path), "items": items}
                        for path, items in groups.items()]}


@app.post("/api/library/open-folder/{entry_id}")
def open_library_folder(entry_id: str) -> dict[str, bool]:
    for entry in library_entries():
        if entry["id"] == entry_id:
            try:
                os.startfile(str(entry["path"].resolve().parent), "explore")
            except (AttributeError, OSError) as exc:
                raise HTTPException(503, "Không mở được thư mục bằng Windows Explorer.") from exc
            return {"opened": True}
    raise HTTPException(404, "File không còn trong thư viện.")


@app.get("/api/library/play/{entry_id}")
async def library_play(entry_id: str) -> FileResponse:
    # Only files recorded in the library can be played, never arbitrary paths.
    for entry in library_entries():
        if entry["id"] == entry_id:
            return FileResponse(entry["path"])
    raise HTTPException(status_code=404, detail="File not found in library.")


@app.post("/api/download/cancel")
async def cancel_downloads(request: CancelRequest) -> dict[str, list[str]]:
    """Stop queued or running downloads. Tasks that already finished are left alone."""
    cancelled = []
    with tasks_lock:
        for task_id in request.task_ids:
            task = tasks.get(task_id)
            if not task or task["state"] not in ACTIVE_STATES or task["state"] == "processing":
                continue
            cancel_events[task_id].set()
            if task["state"] == "queued":
                task.update(state="cancelled", message="Cancelled.")
            cancelled.append(task_id)
    return {"cancelled": cancelled}


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {
        "status": "ok",
        "service": "yt-dlp-web-ui",
        "milestone": "M1",
        "revision": os.environ.get("YT_DLP_WEB_UI_REVISION", "unknown"),
    }


@app.post("/api/video/info")
async def video_info(request: URLRequest) -> dict[str, Any]:
    url = validate_public_http_url(request.url)
    options = {"quiet": True, "no_warnings": True, "noplaylist": True, "skip_download": True}
    try:
        info = await __import__("asyncio").to_thread(_extract_info_with_coccoc_cookies, url, options)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Could not read video information: {type(exc).__name__}: {str(exc)[:900]}") from None
    return {
        "title": info.get("title"),
        "thumbnail": info.get("thumbnail"),
        "duration": info.get("duration"),
        "uploader": info.get("uploader"),
        "webpage_url": info.get("webpage_url"),
    }


def _extract_info_with_coccoc_cookies(url: str, options: dict[str, Any]) -> dict[str, Any]:
    with coccoc_cookie_options(options) as cookie_options:
        with open_ydl(cookie_options) as ydl:
            return ydl.extract_info(url, download=False)


@app.post("/api/download/{media_type}")
async def create_download(media_type: str, request: URLRequest) -> dict[str, str]:
    if media_type not in {"mp4", "mp3"}:
        raise HTTPException(status_code=404, detail="Unknown download format.")
    url = validate_public_http_url(request.url)
    if not request.overwrite:
        duplicate = find_duplicate(url, media_type)
        if duplicate:
            raise HTTPException(status_code=409, detail=f"DUPLICATE|{duplicate[1]}")
    return {"task_id": queue_download(url, media_type, overwrite=request.overwrite,
                                      max_height=request.max_height, max_mb=request.max_mb), "state": "queued"}


@app.get("/api/download/status/{task_id}")
async def download_status(task_id: str) -> dict[str, Any]:
    with tasks_lock:
        task = tasks.get(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="Task not found.")
        return dict(task)


@app.get("/api/download/file/{task_id}")
async def download_file(task_id: str) -> FileResponse:
    with tasks_lock:
        task = tasks.get(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="Task not found.")
        if task.get("state") != "completed" or not task.get("filename"):
            raise HTTPException(status_code=409, detail="The file is not ready yet.")
        filepath = task["filepath"]
    path = Path(filepath).resolve()
    if not path.is_file():
        raise HTTPException(status_code=404, detail="The output file is no longer available.")
    return FileResponse(path, filename=path.name, media_type="application/octet-stream")


@app.get("/api/download/history")
async def download_history() -> dict[str, list[dict[str, Any]]]:
    with tasks_lock:
        recent = sorted(tasks.values(), key=lambda item: item["task_id"], reverse=True)[:20]
        return {"items": [dict(item) for item in recent]}
