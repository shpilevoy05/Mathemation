/* Демо-кабинет для гостя: настоящие экраны ученицы-примера, но ничего не
   сохраняется. Скрипт подключается раньше app.js и
   — переводит ссылки кабинета на демо-маршруты, а закрытые разделы объясняет;
   — не пускает запросы на запись (кроме проверки ответа в демо);
   — проверяет ответы через /demo/api/check/ без записи попытки;
   — ведёт по разделам подсказками-обучением. */
(function () {
  const dataNode = document.getElementById("demo-data");
  if (!dataNode) return;
  const DEMO = JSON.parse(dataNode.textContent);
  const ROUTES = DEMO.routes || {};
  const CHECK_URL = "/demo/api/check/";
  const PUBLIC = ["/demo/", "/pricing/", "/legal/", "/signup/", "/invite/", "/accounts/login/", "/static/", "/media/"];
  const SAVE_NOTE = "В демо ничего не сохраняется. Зарегистрируйтесь, чтобы заниматься по-настоящему.";
  const CLOSED_NOTE = "Этот раздел откроется после регистрации.";
  const here = location.pathname;

  // Окна, которые кабинет открывает сам при входе, в демо заменяет обучение.
  document.querySelectorAll("dialog[data-auto-open]").forEach(dialog => dialog.removeAttribute("data-auto-open"));

  // ---------- Тост ----------
  let toastTimer = null;
  function toast(text) {
    let node = document.querySelector(".demo-toast");
    if (!node) {
      node = document.createElement("div");
      node.className = "demo-toast"; node.setAttribute("role", "status");
      document.body.append(node);
    }
    node.replaceChildren(document.createTextNode(text + " "));
    if (DEMO.signup_url) {
      const link = document.createElement("a");
      link.href = DEMO.signup_url; link.textContent = "Зарегистрироваться";
      node.append(link);
    }
    node.classList.add("is-on");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => node.classList.remove("is-on"), 4200);
  }

  // ---------- Ссылки ----------
  const sameOrigin = url => url.origin === location.origin;
  const isPublic = path => path === "/" || PUBLIC.some(prefix => path.startsWith(prefix));
  function demoPath(path) {
    if (DEMO.role === "parent" && path === "/") return "/demo/parent/";
    return ROUTES[path] || null;
  }
  document.querySelectorAll("a[href]:not([data-demo-keep])").forEach(link => {
    const url = new URL(link.getAttribute("href"), location.href);
    if (!sameOrigin(url)) return;
    const target = demoPath(url.pathname);
    if (target) link.setAttribute("href", target + url.search + url.hash);
  });
  document.addEventListener("click", event => {
    const link = event.target.closest("a[href]");
    if (!link || link.target === "_blank" || event.defaultPrevented) return;
    const url = new URL(link.getAttribute("href"), location.href);
    if (!sameOrigin(url) || url.hash && url.pathname === here || isPublic(url.pathname)) return;
    event.preventDefault();
    toast(CLOSED_NOTE);
  }, true);

  // ---------- Запись ----------
  const nativeFetch = window.fetch.bind(window);
  window.fetch = function (input, init = {}) {
    const url = new URL(typeof input === "string" ? input : input.url, location.href);
    const method = (init.method || (typeof input === "string" ? "GET" : input.method) || "GET").toUpperCase();
    // Проверка ответа (общая и в бесплатных уроках) ничего не записывает.
    if (method === "GET" || method === "HEAD" || !sameOrigin(url) || url.pathname === CHECK_URL || /^\/demo\/api\/lessons\/\d+\/check\/$/.test(url.pathname)) {
      return nativeFetch(input, init);
    }
    toast(SAVE_NOTE);
    return Promise.resolve(new Response(JSON.stringify({ detail: SAVE_NOTE }), {
      status: 403, headers: { "Content-Type": "application/json" },
    }));
  };

  function csrf() {
    return (document.cookie.match(/(?:^|; )csrftoken=([^;]+)/) || [])[1] || "";
  }
  async function check(assignment, answer) {
    const response = await nativeFetch(CHECK_URL, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRFToken": decodeURIComponent(csrf()) },
      body: JSON.stringify({ assignment: Number(assignment), answer }),
    });
    if (response.status === 404) return { correct: null, message: "Эту задачу в демо проверить нельзя — попробуйте задачу на главной демо-кабинета." };
    if (response.status === 429) return { correct: null, message: "Слишком много проверок подряд. Подождите минуту." };
    if (!response.ok) return { correct: null, message: "Не получилось проверить ответ. Попробуйте ещё раз." };
    return response.json();
  }
  function showVerdict(node, result) {
    node.hidden = false;
    node.className = `verdict ${result.correct === true ? "is-correct" : result.correct === false ? "is-wrong" : "is-unclear"}`;
    node.textContent = result.correct === true
      ? "Верно! В настоящем кабинете задача засчиталась бы в план и карту навыков."
      : result.correct === false
        ? "Пока неверно. В настоящем кабинете ошибка ушла бы в отработку — здесь можно просто попробовать ещё раз."
        : result.message;
  }

  document.addEventListener("submit", async event => {
    const form = event.target;
    // Бесплатный урок по демоверсии: свой адрес проверки, задача не из банка.
    const lessonForm = form.closest("[data-demo-lesson-form]");
    if (lessonForm) {
      event.preventDefault(); event.stopImmediatePropagation();
      const verdict = lessonForm.parentElement.querySelector("[data-verdict]");
      const button = lessonForm.querySelector("button[type=submit]");
      const answer = String(new FormData(lessonForm).get("answer") || "");
      if (!answer.trim()) { showVerdict(verdict, { correct: null, message: "Введите ответ." }); return; }
      button.disabled = true;
      let result;
      try {
        const response = await nativeFetch(lessonForm.dataset.checkUrl, {
          method: "POST", credentials: "same-origin",
          headers: { "Content-Type": "application/json", "X-CSRFToken": decodeURIComponent(csrf()) },
          body: JSON.stringify({ answer }),
        });
        result = response.status === 429
          ? { correct: null, message: "Слишком много проверок подряд. Подождите минуту." }
          : response.ok ? await response.json() : { correct: null, message: "Не получилось проверить ответ. Попробуйте ещё раз." };
      } catch (_) {
        result = { correct: null, message: "Не получилось проверить ответ. Проверьте соединение." };
      }
      showVerdict(verdict, result);
      if (result.correct === true) verdict.textContent = "Верно! В полной версии решённая задача засчиталась бы в план и карту навыков.";
      if (result.correct === false) verdict.textContent = "Пока неверно. Посмотрите разбор ещё раз и попробуйте снова.";
      button.disabled = false;
      return;
    }
    // Ответ на задачу: проверяем по-настоящему, но без записи попытки.
    const attempt = form.closest("[data-attempt-form], [data-demo-try-form]");
    if (attempt) {
      event.preventDefault(); event.stopImmediatePropagation();
      const task = attempt.closest("[data-task], [data-demo-try]");
      const id = attempt.dataset.assignment || task?.dataset.assignmentId;
      const verdict = task?.querySelector("[data-verdict]");
      const button = attempt.querySelector("button[type=submit], button:not([type])");
      const answer = new FormData(attempt).get("answer") || "";
      if (!String(answer).trim()) { if (verdict) showVerdict(verdict, { correct: null, message: "Введите ответ." }); return; }
      if (button) button.disabled = true;
      const result = await check(id, String(answer));
      if (verdict) showVerdict(verdict, result);
      if (button) button.disabled = false;
      return;
    }
    if (form.closest("[data-hint-form]")) {
      event.preventDefault(); event.stopImmediatePropagation();
      toast("ИИ-наставник отвечает на вопросы после регистрации.");
      return;
    }
    if ((form.method || "get").toLowerCase() === "post") {
      event.preventDefault(); event.stopImmediatePropagation();
      toast(SAVE_NOTE);
    }
  }, true);

  // «Попробуйте сами»: листаем задачи по одной.
  const tryCard = document.querySelector("[data-demo-try]");
  if (tryCard) {
    const items = [...tryCard.querySelectorAll("[data-demo-try-item]")];
    const counter = tryCard.querySelector("[data-demo-try-count]");
    let index = 0;
    const show = next => {
      index = (next + items.length) % items.length;
      items.forEach((item, i) => { item.hidden = i !== index; });
      if (counter) counter.textContent = `${index + 1} из ${items.length}`;
      const verdict = tryCard.querySelector("[data-verdict]");
      if (verdict) verdict.hidden = true;
      const form = tryCard.querySelector("[data-demo-try-form]");
      if (form) { form.dataset.assignment = items[index].dataset.assignmentId; form.reset(); }
    };
    tryCard.querySelector("[data-demo-try-next]")?.addEventListener("click", () => show(index + 1));
    if (items.length) show(0);
  }

  // ---------- Обучение ----------
  const TOURS = {
    "/demo/": {
      steps: [
        { target: ".student-hero", title: "Это кабинет Ани", text: "Аня в 11 классе, готовится к профилю, цель — 80 баллов. Наверху — главное: сколько дней подряд она занимается, прогноз и цель." },
        { target: ".forecast-card", title: "Прогноз балла", text: "Оценка при текущем темпе по ответам Ани — интервалом, а не одной цифрой. Чем больше решено, тем он точнее." },
        { target: ".today-card", title: "План на сегодня", text: "Короткий список: что решить и что повторить. Платформа сама выбирает, что важнее, — сначала то, что мешает остальным темам." },
        { target: "[data-demo-try]", title: "Попробуйте сами", text: "Решите задачу из банка — ответ проверится сразу. В демо ничего не сохраняется." },
        { target: ".quest-card", title: "Чтобы не бросить", text: "Квесты недели, серия и уровень. За занятия начисляются монеты — их тратят на оформление, а не на ответы." },
      ],
      next: { url: "/demo/map/", label: "Карта навыков" },
    },
    "/demo/map/": {
      steps: [
        { target: ".kmap-tabs", title: "Два вида карты", text: "«Граф» показывает, как навыки зависят друг от друга. «По заданиям» — те же навыки, разложенные по номерам ЕГЭ." },
        { target: ".kmap-stage, .kmap-panelset", title: "Нажмите на тему", text: "Подсветится, что нужно знать до неё и что она откроет. Цвет — насколько тема освоена." },
      ],
      next: { url: "/demo/track/", label: "Дорожка" },
    },
    "/demo/track/": {
      steps: [
        { target: ".track-summary", title: "Сколько пройдено", text: "Сколько навыков освоено и сколько осталось до пробника." },
        { target: ".track-path", title: "Дорожка", text: "Тот же план, только наглядно: освоенное позади, ближайшая цель светится, закрытые точки показывают, чего им не хватает." },
      ],
      next: { url: "/demo/forecast/", label: "Прогноз" },
    },
    "/demo/forecast/": {
      steps: [
        { target: ".forecast-hero", title: "Сейчас и потолок", text: "Слева — прогноз при текущем темпе, справа — потолок: сколько можно успеть, если заниматься больше." },
        { target: "[data-forecast-hours]", title: "Подвигайте ползунок", text: "Часы в неделю меняют прогноз. В демо можно крутить сколько угодно — сценарий просто не сохранится." },
        { target: ".contract-card", title: "Договор с собой", text: "Сколько часов в неделю нужно, чтобы успеть к цели к дате экзамена." },
      ],
      next: { url: "/demo/practice/", label: "Отработка" },
    },
    "/demo/practice/": {
      steps: [
        { target: ".review-today", title: "Отработка и повторы", text: "Сюда попадают ошибки и темы, которые пора повторить. Каждая возвращается в свой день — до того, как забудется." },
      ],
      next: { url: "/demo/mocks/result/", label: "Пробник" },
    },
    "/demo/mocks/result/": {
      steps: [
        { target: ".page-heading", title: "Результат пробника", text: "Пробник в формате ЕГЭ с таймером. Первая часть проверяется сразу." },
        { target: ".review-result, .dashboard-grid", title: "Вторая часть", text: "Развёрнутые решения проверяет эксперт по критериям ЕГЭ и отмечает шаг, на котором решение сломалось." },
      ],
      next: { url: "/demo/arena/", label: "Арена" },
    },
    "/demo/arena/": {
      steps: [
        { target: ".league-card", title: "Ранг арены", text: "Растёт от побед в коротких партиях." },
        { target: ".arena-setup", title: "Партия", text: "Против друга, случайного соперника или бота — на тех же задачах, что и в тренировке." },
      ],
      next: { url: "/demo/parent/", label: "Отчёт для родителя" },
    },
    "/demo/parent/": {
      steps: [
        { target: ".parent-hero", title: "Кабинет родителя", text: "Так видит подготовку мама Ани. Главное — прогноз при текущем темпе." },
        { target: ".contract-card", title: "Успевает ли к цели", text: "Главный вывод недели: идёт ли ребёнок к цели при нынешнем темпе и сколько часов нужно, чтобы успеть." },
        { target: ".parent-section, .parent-grid", title: "Что сделано и что мешает", text: "Занятия, темы и пробники за неделю — без журнала оценок и слежки за каждой задачей." },
      ],
      final: true,
    },
    "/demo/leagues/": { steps: [{ target: ".page-heading", title: "Лига месяца", text: "Соревнование с учениками своего уровня по набранному опыту. Участие — по желанию." }] },
    "/demo/shop/": { steps: [{ target: ".shop-hero", title: "Магазин", text: "Монеты за занятия тратятся на аватары, рамки и темы оформления." }] },
    "/demo/schedule/": { steps: [{ target: ".calendar", title: "Расписание", text: "План по дням: что было сделано и что запланировано дальше." }] },
    "/demo/diagnostics/": { steps: [{ target: ".page-heading", title: "Входная диагностика", text: "38 задач первой части проверяют навыки всего экзамена — с неё начинается работа на платформе." }] },
    "/demo/daily/": { steps: [{ target: ".task-card, .daily-hero", title: "Задание дня", text: "Одна задача в день за дополнительные монеты. Можно решить прямо здесь — ответ проверится, но не сохранится." }] },
    "/demo/mocks/": { steps: [{ target: ".page-heading", title: "Пробники", text: "Полный вариант ЕГЭ с таймером. Посмотрите, как выглядит результат Ани." }], next: { url: "/demo/mocks/result/", label: "Результат пробника" } },
  };

  const storage = {
    get(key) { try { return localStorage.getItem(key); } catch (error) { return null; } },
    set(key, value) { try { localStorage.setItem(key, value); } catch (error) { /* приватный режим */ } },
  };

  // Подсказка привязана к документу, а не к окну: при прокрутке рамка и
  // карточка едут вместе с блоком, без пересчёта на каждый кадр. Затемнение —
  // тень вокруг рамки; прозрачный слой под ней ловит клик «мимо».
  const Coach = (() => {
    let state = null, observer = null;
    function clear() {
      document.querySelectorAll(".coach-catcher, .coach-spot, .coach-tip").forEach(node => node.remove());
      window.removeEventListener("resize", place);
      document.removeEventListener("keydown", onKey);
      observer?.disconnect(); observer = null;
    }
    function close(done) {
      if (state && done) storage.set(`demo-tour:${here}`, "done");
      clear(); state = null;
    }
    function onKey(event) {
      if (event.key === "Escape") close(true);
      if (event.key === "ArrowRight") go(1);
      if (event.key === "ArrowLeft") go(-1);
    }
    function targetOf(step) { return document.querySelector(step.target); }
    function place() {
      if (!state) return;
      const el = targetOf(state.steps[state.index]);
      const spot = document.querySelector(".coach-spot"), tip = document.querySelector(".coach-tip");
      if (!el || !spot || !tip) return;
      const r = el.getBoundingClientRect(), pad = 8;
      const pageW = document.documentElement.clientWidth;
      const box = {
        x: Math.max(4, r.left + scrollX - pad), y: r.top + scrollY - pad,
        w: Math.min(r.width + pad * 2, pageW - 8), h: r.height + pad * 2,
      };
      Object.assign(spot.style, { left: `${box.x}px`, top: `${box.y}px`, width: `${box.w}px`, height: `${box.h}px` });
      // Сторону выбираем по месту в окне сейчас; дальше карточка просто
      // прокручивается вместе с рамкой.
      const tw = tip.offsetWidth, th = tip.offsetHeight, gap = 14;
      const viewTop = box.y - scrollY, viewBottom = viewTop + box.h;
      let top, side;
      if (viewBottom + gap + th < innerHeight - 8 || viewTop - gap - th < 8) { top = box.y + box.h + gap; side = "bottom"; }
      else { top = box.y - gap - th; side = "top"; }
      const left = Math.min(Math.max(16 + scrollX, box.x + Math.min(box.w / 2, 80) - 40), scrollX + pageW - tw - 16);
      tip.style.top = `${top}px`; tip.style.left = `${left}px`; tip.dataset.side = side;
      tip.style.setProperty("--arrow-x", `${Math.min(Math.max(18, box.x + Math.min(box.w / 2, 80) - left), tw - 32)}px`);
    }
    function render() {
      clear();
      const step = state.steps[state.index], el = targetOf(step);
      el.scrollIntoView({ block: "center" });
      const catcher = document.createElement("div"); catcher.className = "coach-catcher";
      catcher.addEventListener("click", () => close(true));
      const spot = document.createElement("div"); spot.className = "coach-spot";
      const tip = document.createElement("div");
      tip.className = "coach-tip"; tip.setAttribute("role", "dialog"); tip.setAttribute("aria-modal", "false");
      tip.setAttribute("aria-labelledby", "coach-title"); tip.tabIndex = -1;
      const last = state.index === state.steps.length - 1;
      const stepLabel = document.createElement("p"); stepLabel.className = "coach-step";
      stepLabel.textContent = `${state.title} · ${state.index + 1} из ${state.steps.length}`;
      const title = document.createElement("h3"); title.id = "coach-title"; title.textContent = step.title;
      const text = document.createElement("p"); text.textContent = step.text;
      const actions = document.createElement("div"); actions.className = "coach-actions";
      const skip = document.createElement("button"); skip.type = "button"; skip.className = "coach-skip";
      skip.textContent = last ? "Закрыть" : "Пропустить"; skip.addEventListener("click", () => close(true));
      actions.append(skip);
      if (state.index > 0) {
        const back = document.createElement("button"); back.type = "button"; back.className = "coach-back";
        back.textContent = "Назад"; back.addEventListener("click", () => go(-1)); actions.append(back);
      }
      let primary;
      if (!last) {
        primary = document.createElement("button"); primary.type = "button"; primary.textContent = "Далее";
        primary.addEventListener("click", () => go(1));
      } else if (state.next) {
        primary = document.createElement("a"); primary.href = state.next.url; primary.textContent = `${state.next.label} →`;
        primary.addEventListener("click", () => storage.set(`demo-tour:${here}`, "done"));
      } else if (state.final && DEMO.signup_url) {
        primary = document.createElement("a"); primary.href = DEMO.signup_url;
        primary.textContent = DEMO.price ? `Начать: ${DEMO.price.trial_days} дней бесплатно` : "Начать заниматься";
      } else {
        primary = document.createElement("button"); primary.type = "button"; primary.textContent = "Готово";
        primary.addEventListener("click", () => close(true));
      }
      primary.className = "coach-next"; actions.append(primary);
      tip.append(stepLabel, title, text);
      // Цена — в конце демо, когда гость уже увидел, за что платит.
      if (last && state.final && DEMO.price) {
        const price = document.createElement("div"); price.className = "coach-price";
        const amount = document.createElement("p");
        const strong = document.createElement("strong"); strong.textContent = DEMO.price.amount;
        amount.append(strong, ` ${DEMO.price.period}`);
        const note = document.createElement("p");
        note.textContent = `Первые ${DEMO.price.trial_days} дней бесплатно, без карты. Отмена в любой момент. `;
        const plans = document.createElement("a"); plans.href = DEMO.price.pricing_url; plans.textContent = "Все тарифы";
        note.append(plans);
        price.append(amount, note);
        tip.append(price); tip.classList.add("has-price");
      }
      tip.append(actions);
      document.body.append(catcher, spot, tip);
      place(); tip.focus({ preventScroll: true });
      window.addEventListener("resize", place);
      document.addEventListener("keydown", onKey);
      // Графики и карта дорисовываются позже — рамка следует за размером блока.
      if ("ResizeObserver" in window) { observer = new ResizeObserver(() => place()); observer.observe(el); observer.observe(document.body); }
    }
    function go(delta) {
      if (!state) return;
      const nextIndex = state.index + delta;
      if (nextIndex < 0 || nextIndex >= state.steps.length) return;
      state.index = nextIndex; render();
    }
    function start(tour) {
      const steps = tour.steps.filter(step => targetOf(step));
      if (!steps.length) return;
      state = { ...tour, steps, index: 0, title: "Обучение" };
      render();
    }
    return { start, close };
  })();

  const tour = TOURS[here];
  document.querySelectorAll("[data-demo-tour]").forEach(button => {
    button.hidden = !tour;
    button.addEventListener("click", () => tour && Coach.start(tour));
  });
  // Следующий раздел маршрута грузим заранее, пока гость читает подсказки.
  if (tour?.next) {
    const link = document.createElement("link");
    link.rel = "prefetch"; link.href = tour.next.url;
    document.head.append(link);
  }
  if (tour && storage.get(`demo-tour:${here}`) !== "done") {
    // Скрипт отложенный: разметка уже готова. Даём кадр на раскладку и
    // стартуем, не дожидаясь картинок и шрифтов.
    requestAnimationFrame(() => requestAnimationFrame(() => Coach.start(tour)));
  }
})();
