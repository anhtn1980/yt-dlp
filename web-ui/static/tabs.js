(() => {
  const tabs = [...document.querySelectorAll(".tab")];
  const buttons = [...document.querySelectorAll(".tabs button")];
  function show(id) {
    if (!tabs.some(t => t.id === id)) id = "tab-link";
    tabs.forEach(t => t.classList.toggle("hidden", t.id !== id));
    buttons.forEach(b => b.classList.toggle("active", b.dataset.tab === id));
    try { localStorage.setItem("tab", id); } catch { /* storage unavailable */ }
  }
  buttons.forEach(b => b.addEventListener("click", () => show(b.dataset.tab)));
  let saved = null;
  try { saved = localStorage.getItem("tab"); } catch { /* storage unavailable */ }
  show(saved || "tab-link");
})();
