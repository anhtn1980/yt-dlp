(() => {
  const $ = (id) => document.getElementById(id);
  const state = { url: "", offset: 0, items: new Map(), polling: null, tasks: new Map(), rows: new Map() };
  const FORMATS = ["mp4", "mp3"];
  const PAGE = 50;

  function el(tag, props = {}, ...children) {
    const node = Object.assign(document.createElement(tag), props);
    children.forEach(c => node.append(c));
    return node;
  }
  async function post(path, body) {
    const r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.detail || "Request failed");
    return data;
  }
  function duration(s) {
    if (s == null) return "";
    const n = Math.floor(s);
    return [Math.floor(n / 3600), Math.floor((n % 3600) / 60), n % 60].filter((v, i) => v > 0 || i > 0).map(v => String(v).padStart(2, "0")).join(":");
  }
  function date(d) { return d && d.length === 8 ? `${d.slice(6)}/${d.slice(4, 6)}/${d.slice(0, 4)}` : ""; }
  function selected() { return [...document.querySelectorAll(".vi-check:checked")].map(c => c.value); }
  function updateCount() { $("library-count").textContent = `${selected().length}/${state.items.size} đã chọn`; }

  // Per-format download state lives on the video: v.fmt[f] = {state, percent, taskId, error}
  // state: none | queued | active | processing | done | error
  function initFmt(v) {
    v.fmt = {};
    for (const f of FORMATS) {
      const done = v.downloaded && v.downloaded[f];
      const busy = v.downloading && v.downloading[f];
      v.fmt[f] = { state: done ? "done" : busy ? "active" : "none" };
    }
  }

  function chipText(f, st) {
    const n = f.toUpperCase();
    switch (st.state) {
      case "done": return `${n} ✓ đã tải`;
      case "queued": return `${n} chờ…`;
      case "active": {
        const label = { video: "đang tải hình", audio: "đang tải âm thanh" }[st.phase] || "đang tải";
        return `${n} ${label}${st.percent == null ? "…" : " " + Math.round(st.percent) + "%"}`;
      }
      case "processing": return { merging: "Đang ghép MP4…", compressing: "Đang nén MP4…" }[st.phase] || `${n} đang xử lý…`;
      case "error": return `${n} lỗi`;
      case "cancelled": return `${n} đã dừng`;
      default: return `${n} chưa tải`;
    }
  }

  function renderStatus(id) {
    const v = state.items.get(id), row = state.rows.get(id);
    row.status.replaceChildren(...FORMATS.map(f => {
      const st = v.fmt[f];
      const cls = { done: "done", error: "err" }[st.state] || "";
      const chip = el("span", { className: "chip " + cls, textContent: chipText(f, st) });
      if (st.state === "active" && st.percent != null) chip.style.setProperty("--p", Math.round(st.percent) + "%");
      if (["queued", "active"].includes(st.state) && st.taskId) {
        const stop = el("button", { type: "button", className: "chip-x", textContent: "✕", title: "Dừng tải" });
        stop.addEventListener("click", () => cancel([st.taskId]));
        chip.append(" ", stop);
      }
      if (st.state === "done" && st.taskId) {
        chip.append(" ", el("a", { href: "/api/download/file/" + st.taskId, textContent: "↓", title: "Tải file về" }));
      }
      return chip;
    }));
    const err = FORMATS.map(f => v.fmt[f]).find(x => x.state === "error");
    row.error.textContent = err ? err.error || "Download failed." : "";
    row.error.classList.toggle("hidden", !err);
  }

  function addRows(items) {
    for (const v of items) {
      if (state.items.has(v.id)) continue;
      state.items.set(v.id, v);
      const check = el("input", { type: "checkbox", className: "vi-check", value: v.id });
      check.addEventListener("change", updateCount);
      initFmt(v);
      const status = el("div", { className: "vi-status" });
      const error = el("div", { className: "vi-err hidden" });
      const row = el("li", { className: "video-item" },
        check,
        el("img", { src: v.thumbnail, alt: "", loading: "lazy" }),
        el("div", { className: "vi-copy" },
          el("div", { className: "vi-title", textContent: v.title || v.id }),
          el("div", { className: "vi-meta", textContent: [duration(v.duration), date(v.upload_date)].filter(Boolean).join(" · ") }),
          status, error),
        ...FORMATS.map(f => {
          const b = el("button", { type: "button", className: "paste-btn", textContent: f.toUpperCase() });
          b.addEventListener("click", async () => {
            try {
              const skipped = await enqueue([v.id], f);
              if (skipped.length && confirm(`Video này đã tải hoặc đang tải (${skipped[0].filename || "đang xử lý"}). Ghi đè?`)) {
                await enqueue([v.id], f, true);
              }
            } catch (e) { alert(e.message); }
          });
          return b;
        }));
      state.rows.set(v.id, { status, error });
      renderStatus(v.id);
      $("video-list").append(row);
    }
    updateCount();
  }

  async function loadList(more) {
    if (!more) {
      state.url = $("channel-url").value.trim();
      state.offset = 0;
      state.items.clear();
      $("video-list").replaceChildren();
      state.rows.clear();
      $("notice").classList.add("hidden");
      $("select-all").checked = false;
    }
    $("channel-go").disabled = true;
    $("channel-go").textContent = "LOADING…";
    try {
      const data = await post("/api/channel/list", { url: state.url, offset: state.offset, limit: PAGE });
      state.offset += PAGE;
      addRows(data.items);
      if (!more) {
        const saved = localStorage.getItem("folder:" + state.url);
        $("save-folder").value = saved ?? (data.channel || "").replace(/[\\/:*?"<>|]/g, "_").trim();
      }
      $("library").classList.remove("hidden");
      $("load-more").classList.toggle("hidden", !data.has_more);
    } catch (e) {
      alert(e.message);
    } finally {
      $("channel-go").disabled = false;
      $("channel-go").textContent = "GET LIST";
    }
  }

  const MAX_BATCH = 100; // server limit per request
  async function enqueue(ids, format, forceOverwrite = false) {
    const skipped = [];
    for (let i = 0; i < ids.length; i += MAX_BATCH) {
      skipped.push(...await enqueueChunk(ids.slice(i, i + MAX_BATCH), format, forceOverwrite));
    }
    return skipped;
  }

  async function enqueueChunk(ids, format, forceOverwrite) {
    const urls = ids.map(id => state.items.get(id).url);
    const overwrite = forceOverwrite || $("overwrite").checked;
    const folder = $("save-folder").value.trim();
    localStorage.setItem("folder:" + state.url, folder);
    const data = await post("/api/download/batch", { urls, format, overwrite, folder, ...mp4Options("channel", format) });
    if (data.skipped.length && ids.length > 1) {
      $("notice").textContent = `Bỏ qua ${data.skipped.length} video đã tải hoặc đang tải (${format.toUpperCase()}). Bật “Ghi đè video đã tải” để tải lại.`;
      $("notice").classList.remove("hidden");
    }
    const idByUrl = new Map(ids.map((id, i) => [urls[i], id]));
    data.tasks.forEach((t) => {
      const id = idByUrl.get(t.url);
      state.items.get(id).fmt[format] = { state: "queued", taskId: t.task_id };
      state.tasks.set(t.task_id, { id, format });
      renderStatus(id);
    });
    syncCancelAll();
    if (data.tasks.length && !state.polling) state.polling = setInterval(poll, 1500);
    return data.skipped;
  }

  async function cancel(taskIds) {
    try { await post("/api/download/cancel", { task_ids: taskIds }); } catch (e) { alert(e.message); }
    poll();
  }

  function syncCancelAll() { $("cancel-all").classList.toggle("hidden", !state.tasks.size); }

  async function poll() {
    for (const [taskId, ui] of state.tasks) {
      try {
        const t = await (await fetch("/api/download/status/" + taskId)).json();
        const st = state.items.get(ui.id).fmt[ui.format];
        st.percent = t.percent;
        st.phase = t.phase;
        st.state = { completed: "done", error: "error", cancelled: "cancelled", processing: "processing", downloading: "active" }[t.state] || "queued";
        if (t.state === "error") st.error = t.error;
        renderStatus(ui.id);
        if (["completed", "error", "cancelled"].includes(t.state)) {
          state.tasks.delete(taskId);
          if (t.state === "completed") window.dispatchEvent(new Event("library-changed"));
        }
      } catch { /* retry on next tick */ }
    }
    syncCancelAll();
    if (!state.tasks.size) { clearInterval(state.polling); state.polling = null; }
  }

  $("channel-form").addEventListener("submit", e => { e.preventDefault(); loadList(false); });
  $("cancel-all").addEventListener("click", () => cancel([...state.tasks.keys()]));
  $("load-more").addEventListener("click", () => loadList(true));
  $("select-all").addEventListener("change", e => {
    document.querySelectorAll(".vi-check").forEach(c => { c.checked = e.target.checked; });
    updateCount();
  });
  for (const f of ["mp4", "mp3"]) {
    $("batch-" + f).addEventListener("click", () => enqueue(selected(), f).catch(err => alert(err.message)));
  }
})();
