/* Яндекс Метрика для гостевых страниц (подключает templates/partials/metrika.html).
   Номер счётчика, посадочная и цель приходят data-атрибутами тега <script>.
   Вебвизор выключен: на страницах есть формы входа и регистрации. */
(() => {
  const tag = document.currentScript;
  const id = Number(tag?.dataset.counter);
  if (!id) return;

  // Стандартная заглушка Метрики: вызовы ym() копятся, пока не загрузится tag.js.
  window.ym = window.ym || function () { (window.ym.a = window.ym.a || []).push(arguments); };
  window.ym.l = Date.now();
  const s = document.createElement("script");
  s.async = true;
  s.src = "https://mc.yandex.ru/metrika/tag.js";
  document.head.appendChild(s);

  const landing = tag.dataset.landing;
  window.ym(id, "init", {
    clickmap: true,
    trackLinks: true,
    accurateTrackBounce: true,
    webvisor: false,
    // Параметр визита: по нему в отчётах Метрики делится конверсия вариантов.
    params: landing ? { landing } : undefined,
  });
  if (tag.dataset.goal) window.ym(id, "reachGoal", tag.dataset.goal);

  // Клики по главным действиям: <a data-goal="cta_demo">.
  document.addEventListener("click", (event) => {
    const el = event.target.closest("[data-goal]");
    if (el) window.ym(id, "reachGoal", el.dataset.goal, landing ? { landing } : undefined);
  });

  // Плашка про cookie: показывается, пока посетитель её не закрыл.
  const note = document.getElementById("cookie-note");
  if (!note) return;
  let seen = false;
  try { seen = localStorage.getItem("cookie-note") === "1"; } catch (e) { /* приватный режим */ }
  if (seen) return;
  note.hidden = false;
  note.querySelector("button")?.addEventListener("click", () => {
    note.hidden = true;
    try { localStorage.setItem("cookie-note", "1"); } catch (e) { /* приватный режим */ }
  });
})();
