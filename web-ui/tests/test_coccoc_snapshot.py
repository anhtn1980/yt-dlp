"""Unit tests for the Cốc Cốc cookie snapshot helper."""
from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yt_dlp

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import main  # noqa: E402


class CocCocCookieSnapshotTests(unittest.TestCase):
    def _make_cookie_db(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path)
        try:
            connection.execute("CREATE TABLE sample (value TEXT)")
            connection.execute("INSERT INTO sample(value) VALUES ('snapshot-ok')")
            connection.commit()
        finally:
            connection.close()

    def test_find_prefers_network_cookie_database(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            profile = Path(directory) / "Default"
            network_db = profile / "Network" / "Cookies"
            legacy_db = profile / "Cookies"
            self._make_cookie_db(network_db)
            self._make_cookie_db(legacy_db)

            self.assertEqual(main._find_coccoc_cookie_db(profile), network_db)

    def test_sqlite_snapshot_supports_windows_style_paths_with_spaces(self) -> None:
        # Windows profile paths commonly contain "User Data"; use a space in
        # the temporary root as well to catch URI/path quoting regressions.
        with tempfile.TemporaryDirectory(prefix="yt-dlp test ") as directory:
            source = Path(directory) / "User Data" / "Default" / "Network" / "Cookies"
            destination = Path(directory) / "private snapshot" / "Cookies"
            self._make_cookie_db(source)
            destination.parent.mkdir(parents=True)

            main._sqlite_snapshot(source, destination)

            connection = sqlite3.connect(destination)
            try:
                value = connection.execute("SELECT value FROM sample").fetchone()[0]
            finally:
                connection.close()
            self.assertEqual(value, "snapshot-ok")


    def test_cookie_options_fall_back_to_no_cookies_on_snapshot_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            user_data = Path(directory) / "User Data"
            profile = user_data / "Default"
            self._make_cookie_db(profile / "Network" / "Cookies")

            with (
                patch.object(main, "COCCOC_PROFILE_DIR", profile),
                patch.object(main, "COCCOC_USER_DATA_DIR", user_data),
                patch.object(
                    main,
                    "_sqlite_snapshot",
                    side_effect=RuntimeError("unable to open database file"),
                ),
                self.assertLogs(main.logger, level="WARNING") as logs,
            ):
                with main.coccoc_cookie_options({"quiet": True}) as options:
                    self.assertNotIn("cookiesfrombrowser", options)
                    self.assertNotIn("cookiefile", options)
            self.assertIn("unable to open database file", logs.output[0])

    def test_cookie_file_env_overrides_browser_profile(self) -> None:
        with (
            patch.dict(main.os.environ, {"YT_DLP_WEB_UI_COOKIES_FILE": "C:/c/cookies.txt"}),
            patch.object(main, "_sqlite_snapshot") as snapshot,
        ):
            with main.coccoc_cookie_options({"quiet": True}) as options:
                self.assertEqual(options["cookiefile"], "C:/c/cookies.txt")
                self.assertNotIn("cookiesfrombrowser", options)
            snapshot.assert_not_called()

    def test_open_ydl_retries_without_browser_cookies_on_decrypt_failure(self) -> None:
        calls: list[dict] = []

        class FakeYDL:
            def __init__(self, opts):
                calls.append(opts)
                self.opts = opts

            @property
            def cookiejar(self):
                if "cookiesfrombrowser" in self.opts:
                    raise main.yt_dlp.utils.DownloadError("Failed to decrypt with DPAPI")
                return object()

        with patch.object(main.yt_dlp, "YoutubeDL", FakeYDL):
            result = main.open_ydl({"quiet": True, "cookiesfrombrowser": ("chrome",)})

        self.assertEqual(result.opts, {"quiet": True})
        self.assertEqual(calls[1], {"quiet": True})

    def test_cookie_options_point_to_temporary_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            user_data = Path(directory) / "User Data"
            profile = user_data / "Default"
            cookie_db = profile / "Network" / "Cookies"
            self._make_cookie_db(cookie_db)
            (user_data / "Local State").write_text("{}", encoding="utf-8")

            with (
                patch.object(main, "COCCOC_PROFILE_DIR", profile),
                patch.object(main, "COCCOC_USER_DATA_DIR", user_data),
            ):
                with main.coccoc_cookie_options({"quiet": True}) as options:
                    browser, snapshot_profile, keyring, container = options["cookiesfrombrowser"]
                    snapshot_profile = Path(snapshot_profile)
                    self.assertEqual(browser, "chrome")
                    self.assertTrue((snapshot_profile / "Network" / "Cookies").is_file())
                    self.assertTrue((snapshot_profile.parent / "Local State").is_file())
                    self.assertIsNone(keyring)
                    self.assertIsNone(container)
                    temporary_profile = snapshot_profile

                self.assertFalse(temporary_profile.exists())

    def test_exported_cookie_file_is_used_without_changing_original(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "my cookies.txt"
            original = "# Netscape HTTP Cookie File\n.example.com\tTRUE\t/\tTRUE\t0\tsession\ttest-value\n"
            source.write_text(original, encoding="utf-8")
            with patch.dict("os.environ", {"YT_DLP_COOKIES_FILE": str(source)}):
                with main.coccoc_cookie_options({"quiet": True}) as options:
                    snapshot = Path(options["cookiefile"])
                    self.assertTrue(snapshot.is_file())
                    self.assertNotEqual(snapshot, source)
                    self.assertNotIn("cookiesfrombrowser", options)
                    with yt_dlp.YoutubeDL(options) as ydl:
                        self.assertEqual(len(ydl.cookiejar), 1)
                self.assertFalse(snapshot.exists())
            self.assertEqual(source.read_text(encoding="utf-8"), original)

    def test_exported_cookie_file_rejects_wrong_format(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "cookies.txt"
            source.write_text("not a Netscape cookie file\n", encoding="utf-8")
            with patch.dict("os.environ", {"YT_DLP_COOKIES_FILE": str(source)}):
                with self.assertRaisesRegex(ValueError, "Netscape cookies.txt format"):
                    with main.coccoc_cookie_options({}):
                        pass


class ChannelManagerTests(unittest.TestCase):
    def test_channel_url_gets_videos_tab(self) -> None:
        f = main.channel_videos_url
        self.assertEqual(f("https://www.youtube.com/@hatcattihon"), "https://www.youtube.com/@hatcattihon/videos")
        self.assertEqual(f("https://www.youtube.com/@hatcattihon/"), "https://www.youtube.com/@hatcattihon/videos")
        self.assertEqual(f("https://www.youtube.com/@x/videos"), "https://www.youtube.com/@x/videos")
        self.assertEqual(f("https://www.youtube.com/playlist?list=PL1"), "https://www.youtube.com/playlist?list=PL1")

    def test_list_channel_maps_flat_entries_and_paging(self) -> None:
        seen = {}

        class FakeYDL:
            def __init__(self, opts):
                seen.update(opts)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def extract_info(self, url, download):
                seen["url"] = url
                return {"title": "Kenh", "entries": [
                    {"id": "a1", "title": "One", "duration": 61, "url": "https://www.youtube.com/watch?v=a1"},
                    None,
                    {"id": "b2", "title": "Two"},
                ]}

        with patch.object(main.yt_dlp, "YoutubeDL", FakeYDL):
            result = main.list_channel("https://www.youtube.com/@k", 50, 2)

        self.assertEqual(seen["playlist_items"], "51:52")
        self.assertEqual(seen["extract_flat"], "in_playlist")
        self.assertEqual(seen["url"], "https://www.youtube.com/@k/videos")
        self.assertEqual([i["id"] for i in result["items"]], ["a1", "b2"])
        self.assertEqual(result["items"][1]["url"], "https://www.youtube.com/watch?v=b2")
        self.assertTrue(result["has_more"])

    def test_queue_download_registers_task_and_flags_batch(self) -> None:
        with patch.object(main, "executor") as executor:
            task_id = main.queue_download("https://www.youtube.com/watch?v=a1", "mp3", True)
        self.assertEqual(main.tasks[task_id]["state"], "queued")
        self.assertEqual(main.tasks[task_id]["url"], "https://www.youtube.com/watch?v=a1")
        executor.submit.assert_called_once_with(
            main.run_download, task_id, "https://www.youtube.com/watch?v=a1", "mp3", True, False, None, None, None)


class DuplicateDetectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        root = Path(self._dir.name)
        self._patches = [
            patch.object(main, "DOWNLOAD_DIR", root),
            patch.object(main, "LIBRARY_FILE", root / ".library.json"),
            patch.object(main, "validate_public_http_url", side_effect=lambda u: u),
            patch.object(main, "executor"),
        ]
        for p in self._patches:
            p.start()
        main.tasks.clear()
        self.root = root

    def tearDown(self) -> None:
        for p in self._patches:
            p.stop()
        main.tasks.clear()
        self._dir.cleanup()

    def test_video_key_extracts_youtube_id(self) -> None:
        self.assertEqual(main.video_key("https://www.youtube.com/watch?v=GgqaZ3RQCA4&t=19s"), "GgqaZ3RQCA4")
        self.assertEqual(main.video_key("https://youtu.be/GgqaZ3RQCA4"), "GgqaZ3RQCA4")
        self.assertEqual(main.video_key("https://example.com/v/1"), "https://example.com/v/1")

    def test_downloaded_file_requires_existing_file_and_same_format(self) -> None:
        (self.root / "x-a.mp4").write_bytes(b"1")
        main.record_download("GgqaZ3RQCA4", "mp4", "x-a.mp4")
        self.assertEqual(main.downloaded_file("GgqaZ3RQCA4", "mp4"), "x-a.mp4")
        self.assertIsNone(main.downloaded_file("GgqaZ3RQCA4", "mp3"))
        (self.root / "x-a.mp4").unlink()
        self.assertIsNone(main.downloaded_file("GgqaZ3RQCA4", "mp4"))

    def test_batch_skips_downloaded_in_progress_and_repeated_urls(self) -> None:
        import asyncio

        (self.root / "old.mp4").write_bytes(b"1")
        main.record_download("AAAAAAAAAAA", "mp4", "old.mp4")
        main.queue_download("https://www.youtube.com/watch?v=BBBBBBBBBBB", "mp4")
        urls = [f"https://www.youtube.com/watch?v={c * 11}" for c in "ABCC"]
        result = asyncio.run(main.create_batch(main.BatchRequest(urls=urls, format="mp4")))
        self.assertEqual([t["url"] for t in result["tasks"]], [urls[2]])
        self.assertEqual([x["reason"] for x in result["skipped"]], ["downloaded", "in_progress", "in_progress"])
        self.assertEqual(result["skipped"][0]["filename"], "old.mp4")

    def test_is_in_progress_only_for_active_same_format_tasks(self) -> None:
        task_id = main.queue_download("https://www.youtube.com/watch?v=CCCCCCCCCCC", "mp4")
        self.assertTrue(main.is_in_progress("CCCCCCCCCCC", "mp4"))
        self.assertFalse(main.is_in_progress("CCCCCCCCCCC", "mp3"))
        main.tasks[task_id]["state"] = "error"
        self.assertFalse(main.is_in_progress("CCCCCCCCCCC", "mp4"))

    def test_resolve_folder_rules(self) -> None:
        self.assertEqual(main.resolve_folder(""), self.root)
        sub = main.resolve_folder("Kênh  A")
        self.assertEqual(sub, self.root / "Kenh-A")
        self.assertTrue(sub.is_dir())
        with tempfile.TemporaryDirectory() as other:
            self.assertEqual(main.resolve_folder(other), Path(other))
        with self.assertRaises(main.HTTPException):
            main.resolve_folder("../escape")

    def test_library_lists_existing_files_by_folder_and_plays_only_known_ids(self) -> None:
        import asyncio

        sub = self.root / "Kenh A"
        sub.mkdir()
        (sub / ("a" * 32 + "-Bai giang 1.mp4")).write_bytes(b"1")
        main.record_download("AAAAAAAAAAA", "mp4", "Kenh A/" + "a" * 32 + "-Bai giang 1.mp4")
        main.record_download("BBBBBBBBBBB", "mp4", "missing.mp4")  # file removed -> not listed

        data = asyncio.run(main.library())

        self.assertEqual([f["folder"] for f in data["folders"]], ["Kenh A"])
        item = data["folders"][0]["items"][0]
        self.assertEqual((item["title"], item["format"]), ("Bai giang 1", "mp4"))
        played = asyncio.run(main.library_play(item["id"]))
        self.assertEqual(played.path, sub / ("a" * 32 + "-Bai giang 1.mp4"))
        with self.assertRaises(main.HTTPException):
            asyncio.run(main.library_play("deadbeefdeadbeef"))

    def test_cancel_marks_queued_and_signals_running_but_not_finished(self) -> None:
        import asyncio

        queued = main.queue_download("https://www.youtube.com/watch?v=QQQQQQQQQQQ", "mp4")
        running = main.queue_download("https://www.youtube.com/watch?v=RRRRRRRRRRR", "mp4")
        main.tasks[running]["state"] = "downloading"
        done = main.queue_download("https://www.youtube.com/watch?v=DDDDDDDDDDD", "mp4")
        main.tasks[done]["state"] = "completed"

        result = asyncio.run(main.cancel_downloads(main.CancelRequest(task_ids=[queued, running, done, "nope"])))

        self.assertEqual(result["cancelled"], [queued, running])
        self.assertEqual(main.tasks[queued]["state"], "cancelled")
        self.assertTrue(main.cancel_events[running].is_set())
        self.assertEqual(main.tasks[done]["state"], "completed")
        self.assertFalse(main.is_in_progress("QQQQQQQQQQQ", "mp4"))

    def test_progress_hook_raises_when_cancelled(self) -> None:
        task_id = main.queue_download("https://www.youtube.com/watch?v=HHHHHHHHHHH", "mp4")
        hook = main.progress_hook(task_id)
        hook({"status": "downloading", "downloaded_bytes": 1, "total_bytes": 10})  # no cancel: fine
        main.cancel_events[task_id].set()
        with self.assertRaises(main.yt_dlp.utils.DownloadCancelled):
            hook({"status": "downloading", "downloaded_bytes": 2, "total_bytes": 10})

    def test_overwrite_queues_downloaded_video(self) -> None:
        import asyncio

        (self.root / "old.mp4").write_bytes(b"1")
        main.record_download("AAAAAAAAAAA", "mp4", "old.mp4")
        url = "https://www.youtube.com/watch?v=AAAAAAAAAAA"
        result = asyncio.run(main.create_batch(main.BatchRequest(urls=[url], format="mp4", overwrite=True)))
        self.assertEqual(len(result["tasks"]), 1)
        self.assertEqual(result["skipped"], [])


if __name__ == "__main__":
    unittest.main()
