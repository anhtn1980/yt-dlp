(() => {
  const $ = (id) => document.getElementById(id);
  const state = { url: "", offset: 0, items: new Map(), polling: null, tasks: new Map() };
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

  function addRows(items) {
    for (const v of items) {
      if (state.items.has(v.id)) continue;
      state.items.set(v.id, v);
      const check = el("input", { type: "checkbox", className: "vi-check", value: v.id });
      check.addEventListener("change", updateCount);
      const row = el("li", { className: "video-item" },
        check,
        el("img", { src: v.thumbnail, alt: "", loading: "lazy" }),
        el("div", { className: "vi-copy" },
          el("div", { className: "vi-title", textContent: v.title || v.id }),
          el("div", { className: "vi-meta", textContent: [duration(v.duration), date(v.upload_date)].filter(Boolean).join(" · ") })),
        ...["mp4", "mp3"].map(f => {
          const b = el("button", { type: "button", className: "paste-btn", textContent: f.toUpperCase() });
          b.addEventListener("click", () => enqueue([v.id], f).catch(e => alert(e.message)));
          return b;
        }));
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
      $("select-all").checked = false;
    }
    $("channel-go").disabled = true;
    $("channel-go").textContent = "LOADING…";
    try {
      const data = await post("/api/channel/list", { url: state.url, offset: state.offset, limit: PAGE });
      state.offset += PAGE;
      addRows(data.items);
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
  async function enqueue(ids, format) {
    for (let i = 0; i < ids.length; i += MAX_BATCH) {
      await enqueueChunk(ids.slice(i, i + MAX_BATCH), format);
    }
  }

  async function enqueueChunk(ids, format) {
    const urls = ids.map(id => state.items.get(id).url);
    const data = await post("/api/download/batch", { urls, format });
    data.tasks.forEach((t, i) => {
      const v = state.items.get(ids[i]);
      const status = el("span", { className: "vi-state", textContent: "queued" });
      const link = el("a", { className: "hidden", textContent: "↓ Tải file" });
      $("queue").prepend(el("li", { className: "video-item" },
        el("div", { className: "vi-copy" },
          el("div", { className: "vi-title", textContent: `${format.toUpperCase()} · ${v.title || v.id}` }),
          el("div", { className: "vi-meta" }, status, " ", link))));
      state.tasks.set(t.task_id, { status, link });
    });
    if (!state.polling) state.polling = setInterval(poll, 1500);
  }

  async function poll() {
    for (const [id, ui] of state.tasks) {
      try {
        const r = await fetch("/api/download/status/" + id);
        const t = await r.json();
        const pct = t.percent == null ? "" : ` ${Math.round(t.percent)}%`;
        ui.status.textContent = t.state + pct;
        if (t.state === "completed") {
          ui.link.href = "/api/download/file/" + id;
          ui.link.classList.remove("hidden");
          state.tasks.delete(id);
        } else if (t.state === "error") {
          ui.status.textContent = "error: " + (t.error || "");
          ui.status.classList.add("err");
          state.tasks.delete(id);
        }
      } catch { /* retry on next tick */ }
    }
    if (!state.tasks.size) { clearInterval(state.polling); state.polling = null; }
  }

  $("channel-form").addEventListener("submit", e => { e.preventDefault(); loadList(false); });
  $("load-more").addEventListener("click", () => loadList(true));
  $("select-all").addEventListener("change", e => {
    document.querySelectorAll(".vi-check").forEach(c => { c.checked = e.target.checked; });
    updateCount();
  });
  for (const f of ["mp4", "mp3"]) {
    $("batch-" + f).addEventListener("click", () => enqueue(selected(), f).catch(err => alert(err.message)));
  }
})();
