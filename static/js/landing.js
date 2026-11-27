/* Лендинг для гостя: меню, появление секций, слоган и вертикальная карусель. */
(() => {
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
  // меню
  const toggle = document.querySelector(".nav-toggle"), menu = document.getElementById("lp-menu");
  toggle?.addEventListener("click", () => {
    const open = toggle.getAttribute("aria-expanded") !== "true";
    toggle.setAttribute("aria-expanded", String(open)); menu.hidden = !open;
    requestAnimationFrame(() => menu.classList.toggle("is-open", open));
  });
  menu?.addEventListener("click", e => { if (e.target.closest("a")) { toggle.click(); } });
  // появление секций — один раз
  const io = new IntersectionObserver(es => es.forEach(e => { if (e.isIntersecting) { e.target.classList.add("in"); io.unobserve(e.target); } }), { threshold: .15 });
  document.querySelectorAll(".reveal").forEach(el => reduce ? el.classList.add("in") : io.observe(el));
  // слоган: слова загораются по одному, когда пересекают линию на 60% высоты экрана
  const words = [...document.querySelectorAll(".tw")];
  if (reduce) words.forEach(w => w.classList.add("on"));
  else {
    let order = 0;
    const wio = new IntersectionObserver(es => es.sort((a, b) => words.indexOf(a.target) - words.indexOf(b.target)).forEach(e => {
      if (e.isIntersecting) { e.target.style.setProperty("--k", order++ % 7); e.target.classList.add("on"); wio.unobserve(e.target); }
    }), { rootMargin: "0px 0px -40% 0px" });
    words.forEach(w => wio.observe(w));
  }
  // вертикальная карусель: один жест — одна карточка
  const vc = document.querySelector(".vc"); if (!vc) return;
  const cards = [...vc.querySelectorAll(".vc-card")], steps = [...vc.querySelectorAll("[data-go]")], count = vc.querySelector(".vc-count b");
  let idx = 0, lastStep = 0, lastWheel = 0, gesture = false, touchY = null;
  function render() {
    cards.forEach((c, i) => {
      const off = Math.max(-2, Math.min(2, i - idx));
      c.style.setProperty("--off", off); c.style.setProperty("--abs", Math.abs(off));
      c.toggleAttribute("data-far", Math.abs(off) > 1); c.classList.toggle("is-on", off === 0); c.inert = off !== 0;
    });
    steps.forEach((s, i) => s.toggleAttribute("aria-current", i === idx) || (i === idx && s.setAttribute("aria-current", "step")));
    steps.forEach((s, i) => i === idx ? s.setAttribute("aria-current", "step") : s.removeAttribute("aria-current"));
    if (count) count.textContent = String(idx + 1).padStart(2, "0");
  }
  function go(i) { idx = Math.max(0, Math.min(cards.length - 1, i)); lastStep = performance.now(); render(); }
  function align() { const top = vc.getBoundingClientRect().top + scrollY; if (Math.abs(scrollY - top) > 1) scrollTo(0, top); }
  // Карусель «держит» страницу, пока секция стоит на весь экран и есть куда листать.
  function wantsCapture(dir) {
    const r = vc.getBoundingClientRect();
    if (dir > 0) return r.top <= 2 && r.bottom > innerHeight * .5 && idx < cards.length - 1;
    return r.top >= -2 && r.top < innerHeight * .5 && idx > 0;
  }
  function tryStep(dir) {
    const now = performance.now();
    if (now - lastStep < 650) return;          // тяжесть: не чаще раза в 0,65 с
    go(idx + dir);
  }
  if (!reduce) {
    addEventListener("wheel", e => {
      const dir = Math.sign(e.deltaY); if (!dir) return;
      const now = performance.now(); const newGesture = now - lastWheel > 180; lastWheel = now;
      if (!wantsCapture(dir)) return;
      e.preventDefault(); align();
      if (newGesture) gesture = false;
      if (!gesture && Math.abs(e.deltaY) > 2) { gesture = true; tryStep(dir); }   // один жест — одна карточка
    }, { passive: false });
    addEventListener("touchstart", e => { touchY = e.touches[0].clientY; }, { passive: true });
    addEventListener("touchmove", e => {
      if (touchY === null) return; const dy = touchY - e.touches[0].clientY, dir = Math.sign(dy);
      if (dir && wantsCapture(dir)) { e.preventDefault(); align(); if (Math.abs(dy) > 50) { tryStep(dir); touchY = null; } }
    }, { passive: false });
    addEventListener("touchend", () => { touchY = null; });
    addEventListener("keydown", e => {
      const map = { ArrowDown: 1, PageDown: 1, " ": 1, ArrowUp: -1, PageUp: -1 }; const dir = map[e.key];
      if (dir && wantsCapture(dir)) { e.preventDefault(); align(); tryStep(dir); }
    });
  }
  steps.forEach(s => s.addEventListener("click", () => go(+s.dataset.go)));
  vc.querySelector(".vc-skip")?.addEventListener("click", () => { go(cards.length - 1); const next = vc.nextElementSibling; next?.scrollIntoView({ behavior: reduce ? "auto" : "smooth" }); });
  render();
})();
