(() => {
  const $ = (id) => document.getElementById(id);
  let folders = [];
  let current = []; // items of the selected folder
  let playing = -1;

  function el(tag, props = {}, ...children) {
    const node = Object.assign(document.createElement(tag), props);
    children.forEach(c => node.append(c));
    return node;
  }

  function render() {
    $("lib-path").textContent = $("lib-folder").value || "—";
    $("lib-open").disabled = !current.length;
    $("lib-list").replaceChildren(...current.map((item, i) => {
      const row = el("li", { className: "video-item clickable" + (i === playing ? " active" : "") },
        el("div", { className: "vi-copy" },
          el("div", { className: "vi-title", textContent: item.title }),
          el("div", { className: "vi-meta", textContent: item.format.toUpperCase() })));
      row.addEventListener("click", () => play(i));
      return row;
    }));
  }

  function play(index) {
    if (index < 0 || index >= current.length) return;
    playing = index;
    const item = current[index];
    const player = $("player");
    player.src = "/api/library/play/" + item.id;
    player.play().catch(() => {});
    $("now-playing").textContent = `▶ ${item.title} (${item.format.toUpperCase()})`;
    render();
  }

  function selectFolder() {
    const folder = folders.find(f => f.path === $("lib-folder").value);
    current = folder ? folder.items : [];
    playing = -1;
    render();
  }

  async function load() {
    const selected = $("lib-folder").value;
    const r = await fetch("/api/library");
    folders = (await r.json()).folders;
    $("lib-folder").replaceChildren(...folders.map(f => el("option", { value: f.path, textContent: `${f.folder} (${f.items.length})` })));
    if (folders.some(f => f.path === selected)) $("lib-folder").value = selected;
    const folder = folders.find(f => f.path === $("lib-folder").value);
    const playingId = playing >= 0 ? current[playing]?.id : null;
    current = folder ? folder.items : [];
    playing = playingId ? current.findIndex(i => i.id === playingId) : -1;
    render();
  }

  $("lib-folder").addEventListener("change", selectFolder);
  $("lib-open").addEventListener("click", async () => {
    if (!current.length) return;
    try {
      const response = await fetch("/api/library/open-folder/" + current[0].id, { method: "POST" });
      if (!response.ok) throw new Error((await response.json()).detail);
    } catch (error) {
      alert("Không mở được thư mục: " + error.message);
    }
  });
  $("lib-refresh").addEventListener("click", load);
  $("player").addEventListener("ended", () => play(playing + 1));
  window.addEventListener("library-changed", load);
  load();
})();
