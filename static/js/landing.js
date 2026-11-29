/* Лендинг для гостя: мобильное меню и одноразовое «оживление» шага, когда он попал в экран. */
(() => {
  const toggle = document.querySelector(".nav-toggle"), menu = document.getElementById("lp-menu");
  toggle?.addEventListener("click", () => {
    const open = toggle.getAttribute("aria-expanded") !== "true";
    toggle.setAttribute("aria-expanded", String(open)); menu.hidden = !open;
    requestAnimationFrame(() => menu.classList.toggle("is-open", open));
  });
  menu?.addEventListener("click", e => { if (e.target.closest("a")) toggle.click(); });

  // Иллюстрации шагов показывают процесс (перенос пропущенного дня, рост
  // прогноза), поэтому оживают один раз — при первом появлении в экране.
  const steps = document.querySelectorAll(".step");
  if (!("IntersectionObserver" in window) || matchMedia("(prefers-reduced-motion: reduce)").matches) {
    steps.forEach(s => s.classList.add("is-on"));
    return;
  }
  const io = new IntersectionObserver(entries => entries.forEach(e => {
    if (e.isIntersecting) { e.target.classList.add("is-on"); io.unobserve(e.target); }
  }), { threshold: .35 });
  steps.forEach(s => io.observe(s));
})();
