/* Карта навыков: граф заданий ЕГЭ слева направо с «проваливанием» в темы
   задания и тот же путь списком — карточки заданий, внутри карточки тем.

   Данные приходят одним JSON (`map-data`): задания активного профиля, связи
   между ними, темы с освоением и состоянием, связи тем. Раскладка считается
   здесь: слои по длиннейшему пути, порядок внутри слоя — барицентры с
   перестановками соседей, чтобы связи пересекались как можно реже. На
   телефоне граф идёт сверху вниз, карточка темы выезжает шторкой. */
(() => {
  "use strict";
  const root = document.querySelector("[data-kmap]");
  const payload = document.getElementById("map-data");
  if (!root || !payload) return;

  const DATA = JSON.parse(payload.textContent || "{}");
  if (!DATA || !Array.isArray(DATA.tasks)) return;

  const NS = "http://www.w3.org/2000/svg";
  const REDUCED = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const OVERLAY = root.dataset.overlay === "1";
  const TH = DATA.threshold || 70;
  const TASKS = new Map(DATA.tasks.map(task => [task.number, task]));
  const TOPICS = new Map(DATA.topics.map(topic => [topic.id, topic]));
  const LINKS = DATA.links;
  // Четыре вида связей методиста. Порядок изучения задают обязательная и
  // желательная; «поддерживает» — контекст; «близкая тема» — без направления.
  const EDGE_CLASS = { prerequisite: "hard", soft_prerequisite: "soft", supports: "sup", related: "rel" };
  const ORDERING = new Set(["prerequisite", "soft_prerequisite"]);
  const needsOf = id => LINKS.filter(link => link.to === id && link.kind !== "related");
  const opensOf = id => LINKS.filter(link => link.from === id && link.kind !== "related");
  const relatedOf = id => LINKS.filter(link => link.kind === "related" && (link.from === id || link.to === id));
  const topicsOf = number => DATA.topics.filter(topic => topic.tasks.includes(number));

  const ease = t => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);
  const esc = value => String(value).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
  const plural = (n, one, few, many) => {
    const tail = n % 10, tens = n % 100;
    if (tail === 1 && tens !== 11) return one;
    if (tail >= 2 && tail <= 4 && (tens < 12 || tens > 14)) return few;
    return many;
  };
  const points = n => `${n} ${plural(n, "балл", "балла", "баллов")}`;
  const topicsWord = n => `${n} ${plural(n, "тема", "темы", "тем")}`;
  const tone = m => (m >= TH ? "t-done" : m > 0 ? "t-prog" : "t-zero");
  const taskStatus = task => !task.topic_count ? "темы ещё не размечены" : task.mastery >= TH ? "освоено" : task.mastery > 0 ? "в процессе" : "не начато";
  const isPhone = () => root.clientWidth < 620;
  // Порог читаемости подписей: мельче граф не сжимается, остальное листается.
  // Двадцать заданий на компьютере помещаются целиком, темы задания — нет.
  const minK = (deep = false) => (isPhone() ? 0.72 : deep ? 0.62 : 0);

  function svgEl(tag, attrs = {}, parent) {
    const node = document.createElementNS(NS, tag);
    for (const [key, value] of Object.entries(attrs)) if (value !== undefined && value !== null) node.setAttribute(key, value);
    if (parent) parent.append(node);
    return node;
  }
  function animate(ms, step) {
    if (REDUCED) ms = 1;
    const start = performance.now();
    return new Promise(done => {
      const frame = now => {
        const p = Math.min(1, (now - start) / ms);
        step(ease(p), p);
        if (p < 1) requestAnimationFrame(frame); else done();
      };
      requestAnimationFrame(frame);
    });
  }

  /* ── Раскладка по слоям (Sugiyama) ── */
  function layeredLayout(nodes, edges, { dir = "LR", gapMain = 220, gapCross = 64 } = {}) {
    const ids = nodes.map(node => node.id);
    const has = new Set(ids);
    const usable = edges.filter(edge => has.has(edge.s) && has.has(edge.t) && edge.s !== edge.t);
    // Цикл в данных разворачиваем, иначе слоёв не построить.
    const out = new Map(ids.map(id => [id, []]));
    usable.forEach(edge => out.get(edge.s).push(edge));
    const seen = new Map(), reversed = new Set();
    const dfs = id => {
      seen.set(id, 1);
      for (const edge of out.get(id)) {
        if (seen.get(edge.t) === 1) reversed.add(edge);
        else if (!seen.get(edge.t)) dfs(edge.t);
      }
      seen.set(id, 2);
    };
    ids.forEach(id => seen.get(id) || dfs(id));
    const dag = usable.map(edge => (reversed.has(edge) ? { s: edge.t, t: edge.s, edge } : { s: edge.s, t: edge.t, edge }));
    const preds = new Map(ids.map(id => [id, []]));
    dag.forEach(d => preds.get(d.t).push(d.s));
    const linked = new Set(dag.flatMap(d => [d.s, d.t]));
    const layerOf = new Map();
    const place = id => {
      if (layerOf.has(id)) return layerOf.get(id);
      layerOf.set(id, 0);
      const before = preds.get(id);
      const value = before.length ? 1 + Math.max(...before.map(place)) : 0;
      layerOf.set(id, value);
      return value;
    };
    const linkedIds = ids.filter(id => linked.has(id));
    linkedIds.forEach(place);
    // Источник тянем к первому потомку, чтобы он не висел в нулевом слое.
    for (let pass = 0; pass < 2; pass++) for (const id of linkedIds) {
      const next = dag.filter(d => d.s === id).map(d => layerOf.get(d.t));
      if (!preds.get(id).length && next.length) layerOf.set(id, Math.min(...next) - 1);
    }
    const maxLayer = Math.max(0, ...layerOf.values());
    const layers = Array.from({ length: maxLayer + 1 }, () => []);
    linkedIds.forEach(id => layers[layerOf.get(id)].push({ id, real: true }));
    // Длинная связь идёт через фиктивные узлы промежуточных слоёв.
    const chains = [];
    let dummy = 0;
    for (const d of dag) {
      const chain = [d.s];
      for (let l = layerOf.get(d.s) + 1; l < layerOf.get(d.t); l++) {
        const id = `~${dummy++}`;
        layers[l].push({ id, real: false });
        layerOf.set(id, l);
        chain.push(id);
      }
      chain.push(d.t);
      chains.push({ edge: d.edge, ids: chain, reversed: reversed.has(d.edge) });
    }
    const segsByLayer = layers.map(() => []);
    const up = new Map(), down = new Map();
    chains.forEach(chain => {
      for (let i = 0; i + 1 < chain.ids.length; i++) {
        const [a, b] = [chain.ids[i], chain.ids[i + 1]];
        segsByLayer[layerOf.get(a)].push([a, b]);
        (down.get(a) || down.set(a, []).get(a)).push(b);
        (up.get(b) || up.set(b, []).get(b)).push(a);
      }
    });
    const pos = new Map();
    const index = () => layers.forEach(layer => layer.forEach((node, i) => pos.set(node.id, i)));
    // Пересечения между слоем l и l+1 — перестановка в слое трогает только два соседних счёта.
    const crossAt = l => {
      const segs = segsByLayer[l] || [];
      let count = 0;
      for (let i = 0; i < segs.length; i++) {
        const a0 = pos.get(segs[i][0]), a1 = pos.get(segs[i][1]);
        for (let j = i + 1; j < segs.length; j++) {
          if ((a0 - pos.get(segs[j][0])) * (a1 - pos.get(segs[j][1])) < 0) count++;
        }
      }
      return count;
    };
    const total = () => layers.reduce((sum, _, l) => sum + crossAt(l), 0);
    index();
    let best = layers.map(layer => [...layer]), bestCount = total();
    for (let it = 0; it < 24 && bestCount > 0; it++) {
      const goingDown = it % 2 === 0;
      const order = goingDown ? layers.map((_, i) => i).slice(1) : layers.map((_, i) => i).slice(0, -1).reverse();
      for (const l of order) {
        const near = goingDown ? up : down;
        layers[l].forEach((node, i) => {
          const others = near.get(node.id) || [];
          node.bc = others.length ? others.reduce((sum, id) => sum + pos.get(id), 0) / others.length : i;
        });
        layers[l].sort((a, b) => a.bc - b.bc);
        layers[l].forEach((node, i) => pos.set(node.id, i));
      }
      layers.forEach((layer, l) => {
        for (let i = 0; i + 1 < layer.length; i++) {
          const before = crossAt(l - 1) + crossAt(l);
          [layer[i], layer[i + 1]] = [layer[i + 1], layer[i]];
          pos.set(layer[i].id, i); pos.set(layer[i + 1].id, i + 1);
          if (crossAt(l - 1) + crossAt(l) >= before) {
            [layer[i], layer[i + 1]] = [layer[i + 1], layer[i]];
            pos.set(layer[i].id, i); pos.set(layer[i + 1].id, i + 1);
          }
        }
      });
      const count = total();
      if (count < bestCount) { bestCount = count; best = layers.map(layer => [...layer]); }
    }
    // Поперёк слоя — к среднему соседей, с минимальным зазором.
    const cross = new Map();
    best.forEach(layer => layer.forEach((node, i) => cross.set(node.id, (i - (layer.length - 1) / 2) * gapCross)));
    for (let pass = 0; pass < 6; pass++) {
      const order = pass % 2 ? [...best.keys()].reverse() : [...best.keys()];
      for (const l of order) {
        const layer = best[l];
        const want = layer.map(node => {
          const others = [...(up.get(node.id) || []), ...(down.get(node.id) || [])];
          return others.length ? others.reduce((sum, id) => sum + cross.get(id), 0) / others.length : cross.get(node.id);
        });
        layer.forEach((node, i) => cross.set(node.id, (cross.get(node.id) + want[i]) / 2));
        for (let i = 1; i < layer.length; i++) {
          const gap = gapCross * (layer[i].real && layer[i - 1].real ? 1 : 0.55);
          cross.set(layer[i].id, Math.max(cross.get(layer[i].id), cross.get(layer[i - 1].id) + gap));
        }
      }
    }
    const placed = new Map();
    best.forEach((layer, l) => layer.forEach(node => placed.set(node.id, dir === "LR" ? { x: l * gapMain, y: cross.get(node.id) } : { x: cross.get(node.id), y: l * gapMain })));
    // Узлы без связей — компактной сеткой под графом.
    const lonely = ids.filter(id => !linked.has(id));
    if (lonely.length) {
      const xs = [...placed.values()].map(p => p.x), ys = [...placed.values()].map(p => p.y);
      const width = xs.length ? Math.max(...xs) - Math.min(...xs) : 0;
      const span = dir === "LR" ? Math.max(gapMain * 3, width) : Math.max(gapCross * 3, width);
      const step = dir === "LR" ? gapMain * 0.9 : gapCross * 1.15;
      const perRow = Math.max(1, Math.floor(span / step) + 1);
      const baseX = xs.length ? Math.min(...xs) : 0, baseY = (ys.length ? Math.max(...ys) : 0) + gapCross * 1.6;
      lonely.forEach((id, i) => placed.set(id, { x: baseX + (i % perRow) * step, y: baseY + Math.floor(i / perRow) * gapCross * 1.1, lonely: true }));
    }
    const routes = new Map();
    chains.forEach(chain => {
      const pts = chain.ids.map(id => placed.get(id));
      routes.set(chain.edge, chain.reversed ? pts.reverse() : pts);
    });
    return { pos: placed, routes };
  }

  /* Несвязанные куски графа раскладываются по отдельности и укладываются
     полками под пропорции холста: иначе слои ставят их друг под другом, и
     граф выходит узкой высокой колонкой с мелкими подписями. */
  function packedLayout(nodes, edges, opt, aspect = 1.6) {
    const ids = new Set(nodes.map(node => node.id));
    const usable = edges.filter(edge => ids.has(edge.s) && ids.has(edge.t) && edge.s !== edge.t);
    const parent = new Map([...ids].map(id => [id, id]));
    const find = id => (parent.get(id) === id ? id : (parent.set(id, find(parent.get(id))), parent.get(id)));
    usable.forEach(edge => parent.set(find(edge.s), find(edge.t)));
    const groups = new Map(), singles = [];
    for (const node of nodes) {
      const linked = usable.some(edge => edge.s === node.id || edge.t === node.id);
      if (!linked) { singles.push(node); continue; }
      const key = find(node.id);
      (groups.get(key) || groups.set(key, []).get(key)).push(node);
    }
    const parts = [...groups.values()].sort((a, b) => b.length - a.length);
    if (singles.length) parts.push(singles);
    if (parts.length < 2) return layeredLayout(nodes, edges, opt);
    const maxR = Math.max(10, ...nodes.map(node => node.r || 10));
    const boxes = parts.map(part => {
      const own = new Set(part.map(node => node.id));
      const result = layeredLayout(part, usable.filter(edge => own.has(edge.s)), opt);
      const pts = [...own].map(id => result.pos.get(id));
      const x0 = Math.min(...pts.map(p => p.x)) - maxR - 40, x1 = Math.max(...pts.map(p => p.x)) + maxR + 40;
      const y0 = Math.min(...pts.map(p => p.y)) - maxR - 16, y1 = Math.max(...pts.map(p => p.y)) + maxR + 44;
      return { result, own, x0, y0, w: x1 - x0, h: y1 - y0 };
    });
    const area = boxes.reduce((sum, box) => sum + box.w * box.h, 0);
    const width = Math.max(...boxes.map(box => box.w), Math.sqrt(area * aspect));
    const pos = new Map(), routes = new Map();
    let x = 0, y = 0, rowH = 0;
    for (const box of boxes) {
      if (x > 0 && x + box.w > width) { x = 0; y += rowH; rowH = 0; }
      const dx = x - box.x0, dy = y - box.y0;
      box.own.forEach(id => { const p = box.result.pos.get(id); pos.set(id, { ...p, x: p.x + dx, y: p.y + dy }); });
      box.result.routes.forEach((pts, edge) => routes.set(edge, pts.map(p => ({ x: p.x + dx, y: p.y + dy }))));
      x += box.w; rowH = Math.max(rowH, box.h);
    }
    return { pos, routes };
  }

  function gapsFor(nodes, dir) {
    const maxR = Math.max(10, ...nodes.map(node => node.r || 10));
    return dir === "LR"
      ? { gapMain: Math.max(170, maxR * 4.6), gapCross: Math.max(62, maxR * 2 + 40) }
      : { gapMain: Math.max(120, maxR * 2 + 54), gapCross: Math.max(92, maxR * 2 + 70) };
  }

  function bboxOf(items) {
    if (!items.length) return { x: -100, y: -100, w: 200, h: 200 };
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (const item of items) {
      // По горизонтали подпись шире узла: без запаса её режет край холста.
      const half = item.r || 10, wide = Math.max(half, 62);
      x0 = Math.min(x0, item.x - wide); y0 = Math.min(y0, item.y - half);
      x1 = Math.max(x1, item.x + wide); y1 = Math.max(y1, item.y + half + 24);
    }
    return { x: x0, y: y0, w: x1 - x0, h: y1 - y0 };
  }

  /* ── Камера над SVG: перетаскивание, колесо, щипок ── */
  class Camera {
    constructor(svg, layer, onChange) {
      this.svg = svg; this.layer = layer; this.onChange = onChange;
      this.x = 0; this.y = 0; this.k = 1;
    }
    apply() {
      this.layer.setAttribute("transform", `translate(${this.x} ${this.y}) scale(${this.k})`);
      this.svg.style.setProperty("--k", this.k);
      this.onChange?.();
    }
    /* minK — нижний порог читаемости: если граф при нём не помещается,
       камера показывает его начало, остальное листается пальцем. */
    fit(box, pad = 48, floor = 0) {
      const w = this.svg.clientWidth || 600, h = this.svg.clientHeight || 400;
      // Снизу легенда (на узком холсте — в две строки), сверху крошки.
      const room = h - pad * 2 - 70;
      let k = Math.max(0.25, Math.min(2.2, Math.min((w - pad * 2) / Math.max(box.w, 1), room / Math.max(box.h, 1))));
      k = Math.max(k, floor);
      const fitsW = box.w * k <= w - pad * 2, fitsH = box.h * k <= room;
      return {
        k,
        x: fitsW ? w / 2 - (box.x + box.w / 2) * k : pad / 2 - box.x * k,
        // Сверху — место под «хлебные крошки»: на телефоне они в две строки.
        y: fitsH ? h / 2 - (box.y + box.h / 2) * k - 4 : (w < 620 ? 100 : 64) - box.y * k,
      };
    }
    to(target, ms = 650) {
      const from = { x: this.x, y: this.y, k: this.k };
      return animate(ms, e => {
        this.x = from.x + (target.x - from.x) * e;
        this.y = from.y + (target.y - from.y) * e;
        this.k = from.k + (target.k - from.k) * e;
        this.apply();
      });
    }
    zoomAt(cx, cy, k) {
      k = Math.max(0.25, Math.min(4, k));
      this.x = cx - (cx - this.x) * (k / this.k);
      this.y = cy - (cy - this.y) * (k / this.k);
      this.k = k;
      this.apply();
    }
  }

  /* ═════════════ Граф ═════════════ */
  class GraphView {
    constructor(host, opts) {
      this.host = host; this.opts = opts;
      this.svg = host.querySelector("svg");
      this.cam = new Camera(this.svg, this.svg.querySelector(".kmap-cam"), () => this.queueCull());
      this.gHalo = this.svg.querySelector(".kmap-halo");
      this.gEdges = this.svg.querySelector(".kmap-edges");
      this.gNodes = this.svg.querySelector(".kmap-nodes");
      this.panel = host.querySelector(".kmap-panel");
      this.nodes = []; this.links = [];
      this.halo = null; this.animating = false; this.selected = null; this.deep = false;
      this.bindPointer();
      host.querySelector("[data-zoom-in]")?.addEventListener("click", () => this.zoomBy(1.3));
      host.querySelector("[data-zoom-out]")?.addEventListener("click", () => this.zoomBy(1 / 1.3));
      host.querySelector("[data-fit]")?.addEventListener("click", () => this.cam.to(this.cam.fit(bboxOf(this.nodes), 48, minK(this.deep)), 450));
      host.querySelector(".kmap-panel-close")?.addEventListener("click", () => this.select(null));
    }
    zoomBy(f) {
      const w = this.svg.clientWidth, h = this.svg.clientHeight, k = Math.max(0.25, Math.min(4, this.cam.k * f));
      this.cam.to({ k, x: w / 2 - (w / 2 - this.cam.x) * (k / this.cam.k), y: h / 2 - (h / 2 - this.cam.y) * (k / this.cam.k) }, 220);
    }
    dir() { return isPhone() ? "TB" : "LR"; }
    aspect() { return (this.svg.clientWidth || 800) / Math.max(1, (this.svg.clientHeight || 500) - 80); }

    setScene(nodes, edges, { fit = true } = {}) {
      this.gNodes.replaceChildren(); this.gEdges.replaceChildren();
      this.nodes = nodes; this.edges = edges;
      const byId = new Map(nodes.map(node => [node.id, node]));
      this.links = edges.filter(edge => byId.has(edge.s) && byId.has(edge.t)).map(edge => ({ ...edge, src: edge, sN: byId.get(edge.s), tN: byId.get(edge.t) }));
      this.layout();
      this.links.forEach(link => this.edgeEl(link));
      nodes.forEach(node => this.nodeEl(node));
      this.draw();
      if (fit) { Object.assign(this.cam, this.cam.fit(bboxOf(nodes), 48, minK(this.deep))); this.cam.apply(); }
    }
    layout() {
      const dir = this.dir();
      this.svg.dataset.dir = dir;
      const directed = this.edges.filter(edge => edge.type !== "related");
      const result = packedLayout(this.nodes, directed, { dir, ...gapsFor(this.nodes, dir) }, this.aspect());
      this.nodes.forEach(node => { const p = result.pos.get(node.id); node.x = p.x; node.y = p.y; node.lonely = !!p.lonely; });
      // Маршрут через фиктивные узлы хранится по исходному объекту связи.
      this.links.forEach(link => (link.route = result.routes.get(link.src) || null));
    }

    nodeEl(node) {
      const classes = ["kmap-node", node.kind, node.tone];
      if (node.portal) classes.push("portal");
      if (node.lonely) classes.push("lonely");
      if (node.unreach) classes.push("unreach");
      if (node.empty) classes.push("empty");
      const g = svgEl("g", { class: classes.join(" "), "data-id": node.id, tabindex: 0, role: "button", "aria-label": node.aria || node.label }, this.gNodes);
      svgEl("title", {}, g).textContent = node.label;
      svgEl("circle", { class: "glow", r: node.r + 7 }, g);
      if (node.unreach) svgEl("circle", { class: "risk", r: node.r + 4 }, g);
      svgEl("circle", { class: "core", r: node.r }, g);
      if (node.kind === "task") {
        const c = 2 * Math.PI * (node.r - 3);
        svgEl("circle", { class: "track", r: node.r - 3 }, g);
        svgEl("circle", { class: "arc", r: node.r - 3, "stroke-dasharray": `${(c * node.m) / 100} ${c}`, transform: "rotate(-90)" }, g);
        svgEl("text", { class: "num", dy: "0.35em", "text-anchor": "middle" }, g).textContent = node.n;
      } else if (!node.portal) {
        const c = 2 * Math.PI * node.r;
        svgEl("circle", { class: "arc", r: node.r, "stroke-dasharray": `${(c * node.m) / 100} ${c}`, transform: "rotate(-90)" }, g);
        if (node.m > 0) svgEl("circle", { class: "dot", r: node.r * 0.42 }, g);
      }
      if (node.portal) svgEl("text", { class: "ptag", "text-anchor": "middle", y: -node.r - 6 }, g).textContent = node.home ? `из №${node.home}` : "вне заданий";
      this.wrap(svgEl("text", { class: "lbl", "text-anchor": "middle", y: node.r + 15 }, g), node.label, node.kind === "task" ? 18 : 22);
      node.el = g;
    }
    wrap(text, value, width) {
      const words = String(value).split(" ");
      const lines = [];
      let line = "";
      for (const word of words) {
        if ((line + " " + word).trim().length > width && line) { lines.push(line); line = word; } else line = (line + " " + word).trim();
      }
      lines.push(line);
      lines.slice(0, 2).forEach((part, i) => {
        const span = svgEl("tspan", { x: 0, dy: i ? "1.15em" : 0 }, text);
        span.textContent = i === 1 && lines.length > 2 ? part.replace(/[,.;:]?$/, "…") : part;
      });
    }
    edgeEl(link) {
      link.cls = EDGE_CLASS[link.type] || "hard";
      const width = link.w ? Math.min(1.2 + Math.log2(link.w + 1) * 0.9, 4.5) : undefined;
      const marker = link.cls === "rel" ? undefined : `url(#kmap-arw-${link.cls === "sup" ? "sup" : "hard"})`;
      link.el = svgEl("path", { class: `kmap-edge ${link.cls}`, "stroke-width": width, "marker-end": marker }, this.gEdges);
    }
    anchor(node, toward, out) {
      const dx = toward.x - node.x, dy = toward.y - node.y, d = Math.hypot(dx, dy) || 1, s = node.s ?? 1;
      const reach = node.r * s + (out ? 2 : 6);
      return { x: node.x + (dx / d) * reach, y: node.y + (dy / d) * reach };
    }
    draw() {
      for (const node of this.nodes) node.el.setAttribute("transform", `translate(${node.x} ${node.y})${node.s != null && node.s !== 1 ? ` scale(${node.s})` : ""}`);
      const tb = this.svg.dataset.dir === "TB";
      for (const link of this.links) {
        if (link.route && link.route.length && !this.animating) {
          const pts = link.route.map((p, i) => (i === 0 ? this.anchor(link.sN, link.route[1] || link.tN, true) : i === link.route.length - 1 ? this.anchor(link.tN, link.route[i - 1], false) : p));
          let d = `M${pts[0].x} ${pts[0].y}`;
          for (let i = 1; i < pts.length; i++) {
            const a = pts[i - 1], b = pts[i];
            d += tb ? ` C${a.x} ${(a.y + b.y) / 2} ${b.x} ${(a.y + b.y) / 2} ${b.x} ${b.y}` : ` C${(a.x + b.x) / 2} ${a.y} ${(a.x + b.x) / 2} ${b.y} ${b.x} ${b.y}`;
          }
          link.el.setAttribute("d", d);
        } else {
          const a = this.anchor(link.sN, link.tN, true), b = this.anchor(link.tN, link.sN, false);
          link.el.setAttribute("d", `M${a.x} ${a.y} L${b.x} ${b.y}`);
        }
      }
      if (this.halo) {
        const box = bboxOf(this.nodes.filter(node => !node.portal)), pad = 30;
        Object.entries({ x: box.x - pad, y: box.y - pad, width: box.w + pad * 2, height: box.h + pad * 2 - 10 }).forEach(([key, value]) => this.halo.setAttribute(key, value));
      }
    }
    /* Подписи не налезают друг на друга: первыми ставятся узлы с большим числом связей. */
    queueCull() {
      if (this.cullQueued) return;
      this.cullQueued = true;
      requestAnimationFrame(() => { this.cullQueued = false; this.cull(); });
    }
    cull() {
      const degree = new Map();
      this.links.forEach(link => { degree.set(link.s, (degree.get(link.s) || 0) + 1); degree.set(link.t, (degree.get(link.t) || 0) + 1); });
      const placed = [], k = this.cam.k;
      for (const node of [...this.nodes].sort((a, b) => (degree.get(b.id) || 0) - (degree.get(a.id) || 0))) {
        const label = node.el?.querySelector(".lbl");
        if (!label) continue;
        const fs = node.kind === "task" ? 11.5 : 10.5, w = Math.min(node.label.length, node.kind === "task" ? 18 : 22) * fs * 0.56, h = fs * 2.3;
        const box = { x: node.x * k + this.cam.x - w / 2, y: (node.y + node.r * (node.s ?? 1)) * k + this.cam.y + 4, w, h };
        const off = placed.some(q => box.x < q.x + q.w && q.x < box.x + box.w && box.y < q.y + q.h && q.y < box.y + box.h) || (node.kind === "topic" && k < 0.5);
        label.classList.toggle("off", off);
        if (!off) placed.push(box);
      }
    }

    bindPointer() {
      const svg = this.svg, pointers = new Map();
      let pan = null, pinch = null, moved = false, downHit = null;
      svg.addEventListener("pointerdown", event => {
        pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
        svg.setPointerCapture(event.pointerId);
        moved = false;
        // После захвата указателя target у pointerup — сам svg, поэтому цель запоминаем здесь.
        downHit = event.target.closest("[data-id]");
        if (pointers.size === 2) {
          const [a, b] = [...pointers.values()];
          pinch = { d: Math.hypot(a.x - b.x, a.y - b.y), k: this.cam.k, cx: (a.x + b.x) / 2, cy: (a.y + b.y) / 2, x: this.cam.x, y: this.cam.y };
          pan = null;
          return;
        }
        pan = { x: event.clientX - this.cam.x, y: event.clientY - this.cam.y };
      });
      svg.addEventListener("pointermove", event => {
        if (!pointers.has(event.pointerId)) return this.hover(event.target.closest("[data-id]"));
        const prev = pointers.get(event.pointerId);
        if (Math.hypot(event.clientX - prev.x, event.clientY - prev.y) > 4) moved = true;
        pointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
        if (pinch && pointers.size === 2) {
          const [a, b] = [...pointers.values()], rect = svg.getBoundingClientRect();
          const k = Math.max(0.25, Math.min(4, pinch.k * Math.hypot(a.x - b.x, a.y - b.y) / pinch.d));
          const cx = pinch.cx - rect.left, cy = pinch.cy - rect.top;
          this.cam.x = cx - (cx - pinch.x) * (k / pinch.k);
          this.cam.y = cy - (cy - pinch.y) * (k / pinch.k);
          this.cam.k = k;
          this.cam.apply();
          return;
        }
        if (pan && moved) { this.cam.x = event.clientX - pan.x; this.cam.y = event.clientY - pan.y; this.cam.apply(); }
      });
      const release = event => {
        pointers.delete(event.pointerId);
        if (pointers.size < 2) pinch = null;
        if (!moved && event.type === "pointerup" && pointers.size === 0) this.click(downHit);
        pan = null;
      };
      svg.addEventListener("pointerup", release);
      svg.addEventListener("pointercancel", release);
      svg.addEventListener("wheel", event => {
        event.preventDefault();
        const rect = svg.getBoundingClientRect();
        this.cam.zoomAt(event.clientX - rect.left, event.clientY - rect.top, this.cam.k * Math.exp(-event.deltaY * 0.0015));
      }, { passive: false });
      svg.addEventListener("keydown", event => {
        if (event.key !== "Enter" && event.key !== " ") return;
        const hit = event.target.closest("[data-id]");
        if (!hit) return;
        event.preventDefault();
        this.click(hit);
      });
    }
    neighbours(id) {
      const set = new Set([id]);
      this.links.forEach(link => { if (link.s === id) set.add(link.t); if (link.t === id) set.add(link.s); });
      return set;
    }
    /* Цепочка вверх (что нужно) и вниз (что откроется) только по обязательным связям. */
    chain(id) {
      const up = new Set(), down = new Set();
      const walk = (from, set, forward) => this.links.forEach(link => {
        const [a, b] = forward ? [link.s, link.t] : [link.t, link.s];
        if (a === from && !set.has(b) && (link.cls === "hard" || link.cls === "soft")) { set.add(b); walk(b, set, forward); }
      });
      walk(id, up, false); walk(id, down, true);
      return { up, down };
    }
    hover(hit) {
      if (this.selected) return;
      const ids = hit ? this.neighbours(hit.dataset.id) : null, hot = hit?.dataset.id;
      this.nodes.forEach(node => { node.el.classList.toggle("dim", !!ids && !ids.has(node.id)); node.el.classList.toggle("hot", node.id === hot); });
      this.links.forEach(link => link.el.classList.toggle("dim", !!ids && link.s !== hot && link.t !== hot));
    }
    click(hit) {
      if (!hit) { if (this.opts.onBackground?.()) return; this.select(null); return; }
      const node = this.nodes.find(item => item.id === hit.dataset.id);
      if (node && this.opts.onNodeClick?.(node) === false) return;
      this.select(node);
    }
    select(node) {
      this.selected = node?.id || null;
      const { up, down } = node ? this.chain(node.id) : { up: new Set(), down: new Set() };
      this.nodes.forEach(item => {
        item.el.classList.toggle("sel", item.id === this.selected);
        item.el.classList.toggle("up", up.has(item.id));
        item.el.classList.toggle("down", down.has(item.id));
        item.el.classList.toggle("dim", !!node && item.id !== node.id && !up.has(item.id) && !down.has(item.id));
        item.el.classList.remove("hot");
      });
      this.links.forEach(link => {
        const onUp = !!node && (up.has(link.s) || link.s === node.id) && (up.has(link.t) || link.t === node.id);
        const onDown = !!node && (down.has(link.t) || link.t === node.id) && (down.has(link.s) || link.s === node.id);
        link.el.classList.toggle("up", onUp);
        link.el.classList.toggle("down", onDown && !onUp);
        link.el.classList.toggle("dim", !!node && !onUp && !onDown);
      });
      this.panel.classList.toggle("open", !!node);
      this.panel.querySelector(".kmap-panel-body").innerHTML = this.opts.renderPanel(node);
    }
  }

  /* ── Общие куски разметки для панели графа и списка ── */
  // Оценка методиста: меньше часа — в минутах, иначе в часах с одним знаком.
  function duration(hours) {
    if (hours < 1) return `≈ ${Math.max(1, Math.round(hours * 60))} мин`;
    return `≈ ${(Math.round(hours * 10) / 10).toString().replace(".", ",")} ч`;
  }
  function meter(m, cls = tone(m)) {
    return `<div class="kmap-meter ${cls}"><i style="width:${m}%"></i></div>`;
  }
  function linkRow(link, side) {
    const other = TOPICS.get(side === "need" ? link.from : link.to);
    if (!other) return "";
    const home = other.tasks.length ? `№${other.tasks.join(", №")}` : "вне заданий";
    const kind = {
      prerequisite: side === "need" ? `нужно ${link.min}%` : "обязательная",
      soft_prerequisite: "желательно",
      supports: "поддерживает",
      related: "близкая тема",
    }[link.kind] || "";
    const status = side === "need" && link.kind === "prerequisite" ? (link.met ? "ok" : "warn") : "";
    return `<li class="${status}"><button type="button" class="kmap-link" data-topic-link="${other.id}">${esc(other.title)}</button>
      <small>${side === "need" ? `${other.mastery}% · ` : ""}${kind} · ${home}</small></li>`;
  }
  function topicDetail(topic, { inGraph = false } = {}) {
    const needs = needsOf(topic.id), opens = opensOf(topic.id);
    const hard = needs.filter(link => link.kind === "prerequisite");
    const soft = needs.filter(link => link.kind === "soft_prerequisite");
    const helps = needs.filter(link => link.kind === "supports");
    const near = relatedOf(topic.id).map(link => (link.from === topic.id ? { ...link, from: link.to, to: link.from } : link));
    const tasks = topic.tasks.length ? `№${topic.tasks.join(", №")}` : "вне заданий";
    const facts = [`${topic.mastery}%`, esc(topic.state_label)];
    if (topic.hours) facts.push(duration(topic.hours));
    if (topic.decay_percent > 0) facts.push(`остыло на ${topic.decay_percent}%`);
    return `<p class="eyebrow">${esc(topic.group || topic.cluster)} · ${tasks}</p>
      <h3>${esc(topic.title)}</h3>
      ${meter(topic.mastery, `s-${topic.state}`)}
      <p class="kmap-facts">${facts.join(" · ")}</p>
      ${OVERLAY && !topic.reachable ? '<p class="kmap-risk-note">При текущем темпе к экзамену не успеть.</p>' : ""}
      ${hard.length ? `<p class="kmap-sub">Нужно сначала</p><ul class="kmap-links">${hard.map(link => linkRow(link, "need")).join("")}</ul>` : '<p class="kmap-sub muted">Обязательных требований нет — можно начинать.</p>'}
      ${soft.length ? `<p class="kmap-sub">Желательно сначала</p><ul class="kmap-links">${soft.map(link => linkRow(link, "need")).join("")}</ul>` : ""}
      ${helps.length ? `<p class="kmap-sub">Помогает</p><ul class="kmap-links">${helps.map(link => linkRow(link, "need")).join("")}</ul>` : ""}
      ${near.length ? `<p class="kmap-sub">Близкие темы</p><ul class="kmap-links">${near.map(link => linkRow(link, "need")).join("")}</ul>` : ""}
      ${opens.length ? `<p class="kmap-sub">Открывает</p><ul class="kmap-links">${opens.map(link => linkRow(link, "open")).join("")}</ul>` : ""}
      <div class="kmap-actions"><a class="button button-primary" href="${esc(topic.url)}">Открыть тему</a>${inGraph ? "" : (topic.tasks.length ? `<button type="button" class="button" data-graph-topic="${topic.id}">Показать в графе</button>` : "")}</div>`;
  }
  function taskNeighbours(number) {
    return {
      ins: DATA.task_edges.filter(edge => edge.to === number),
      outs: DATA.task_edges.filter(edge => edge.from === number),
    };
  }
  function taskLinksHtml(number) {
    const { ins, outs } = taskNeighbours(number);
    const button = n => `<button type="button" class="kmap-link" data-task-link="${n}">№${n}</button>`;
    return `${ins.length ? `<p class="kmap-inline"><b>Опирается на</b> ${ins.map(edge => button(edge.from)).join(" ")}</p>` : ""}
      ${outs.length ? `<p class="kmap-inline"><b>Нужно для</b> ${outs.map(edge => button(edge.to)).join(" ")}</p>` : ""}`;
  }
  function taskHead(task) {
    const counts = task.topic_count ? `${topicsWord(task.topic_count)}, освоено ${task.mastered_count}` : "";
    return `<p class="eyebrow">Задание №${task.number} · часть ${task.part} · ${points(task.points)}</p>
      <h3>${esc(task.title)}</h3>
      ${meter(task.mastery)}
      <p class="kmap-facts">${task.topic_count ? `${task.mastery}% · ${taskStatus(task)} · ${counts}` : taskStatus(task)}</p>
      ${OVERLAY && task.unreachable_count ? `<p class="kmap-risk-note">${topicsWord(task.unreachable_count)} при текущем темпе не успеть.</p>` : ""}`;
  }

  /* ═════════════ Вкладка «Граф» ═════════════ */
  function graphTab() {
    const host = root.querySelector('[data-kmap-panel="graph"]');
    const crumbs = host.querySelector(".kmap-crumbs");
    let level = null, busy = false;
    const gv = new GraphView(host, {
      renderPanel: node => panelFor(node),
      onNodeClick: node => {
        if (node.kind === "task") {
          if (TASKS.get(node.n).topic_count) { dive(node.n); return false; }
          return true;
        }
        if (node.portal && node.home) { const home = node.home, id = node.topicId; ascend().then(() => dive(home, id)); return false; }
        return true;
      },
      onBackground: () => { if (level) { ascend(); return true; } return false; },
    });
    host.addEventListener("click", event => {
      const dig = event.target.closest("[data-dive]");
      if (dig) { dive(+dig.dataset.dive); return; }
      const toList = event.target.closest("[data-list-task]");
      if (toList) { showTab("tasks"); tasksView.open(+toList.dataset.listTask); return; }
      const topicLink = event.target.closest("[data-topic-link]");
      if (topicLink) { focusTopic(+topicLink.dataset.topicLink); return; }
      const taskLink = event.target.closest("[data-task-link]");
      if (taskLink) dive(+taskLink.dataset.taskLink);
    });

    const taskNodes = () => DATA.tasks.map(task => ({
      id: `t${task.number}`, kind: "task", n: task.number, label: task.title, m: task.mastery, tone: tone(task.mastery),
      r: 15 + task.points * 5, empty: !task.topic_count, unreach: OVERLAY && task.unreachable_count > 0,
      aria: `Задание ${task.number}: ${task.title}, ${task.mastery}%`,
    }));
    const taskEdges = () => DATA.task_edges.map(edge => ({ s: `t${edge.from}`, t: `t${edge.to}`, type: edge.kind, w: edge.weight }));
    function topicScene(number) {
      const own = topicsOf(number), ownIds = new Set(own.map(topic => topic.id));
      const node = (topic, portal) => ({
        id: `n${topic.id}`, topicId: topic.id, kind: "topic", label: topic.title, m: topic.mastery, tone: `s-${topic.state}`,
        r: portal ? 8 : 11, portal, home: portal ? topic.tasks.find(n => n !== number) || null : null,
        unreach: OVERLAY && !topic.reachable, aria: `${topic.title}: ${topic.mastery}%, ${topic.state_label}`,
      });
      const inner = LINKS.filter(link => ownIds.has(link.from) && ownIds.has(link.to));
      const incoming = LINKS.filter(link => ownIds.has(link.to) && !ownIds.has(link.from));
      const outgoing = LINKS.filter(link => ownIds.has(link.from) && !ownIds.has(link.to));
      // Порталы — темы других заданий, связанные с этим. Если их слишком много,
      // оставляем только то, что нужно сначала: «куда ведёт» видно в панели.
      const outer = incoming.length + outgoing.length > 14 ? incoming : [...incoming, ...outgoing];
      const portalIds = [...new Set(outer.map(link => (ownIds.has(link.to) ? link.from : link.to)))];
      const nodes = [...own.map(topic => node(topic, false)), ...portalIds.map(id => TOPICS.get(id)).filter(Boolean).map(topic => node(topic, true))];
      const edges = [...inner, ...outer].map(link => ({ s: `n${link.from}`, t: `n${link.to}`, type: link.kind }));
      return { nodes, edges };
    }
    function panelFor(node) {
      if (!node) {
        if (level) return `${taskHead(TASKS.get(level))}<p class="muted">Кольцо — освоение темы. Нажмите на тему — подсветятся цепочки «что нужно сначала» и «что она откроет». Пунктирные кружки — темы других заданий.</p>${taskLinksHtml(level)}
          <div class="kmap-actions"><button type="button" class="button" data-list-task="${level}">Списком</button></div>`;
        return `<p class="eyebrow">Граф подготовки</p><h3>${DATA.tasks.length} заданий ЕГЭ</h3><p class="muted">Слева направо — порядок подготовки. Круг — задание, размер — баллы, дуга — освоение. Стрелка: темы одного задания нужны для другого, толщина — сколько таких тем. Нажмите на задание, чтобы провалиться в его темы.</p>`;
      }
      if (node.kind === "task") {
        const task = TASKS.get(node.n);
        return `${taskHead(task)}${task.topic_count ? "" : '<p class="muted">Темы этого задания методист ещё размечает.</p>'}${taskLinksHtml(task.number)}
          ${task.topic_count && !level ? `<div class="kmap-actions"><button type="button" class="button button-primary" data-dive="${task.number}">Провалиться в темы</button></div>` : ""}`;
      }
      const topic = TOPICS.get(node.topicId);
      const portal = node.portal && node.home ? `<div class="kmap-actions"><button type="button" class="button" data-dive="${node.home}">Перейти в №${node.home}</button></div>` : "";
      return topicDetail(topic, { inGraph: true }) + portal;
    }
    function setCrumbs() {
      crumbs.innerHTML = level
        ? `<button type="button" class="kmap-pill" data-up>← Все задания</button><span class="kmap-crumb">№${level} · ${esc(TASKS.get(level).title)}</span>`
        : `<span class="kmap-crumb">Все задания ЕГЭ</span><span class="kmap-crumb-hint">нажмите на задание</span>`;
      crumbs.querySelector("[data-up]")?.addEventListener("click", () => ascend());
    }
    function showTop() {
      level = null; gv.deep = false;
      gv.halo?.remove(); gv.halo = null;
      gv.setScene(taskNodes(), taskEdges());
      gv.select(null); gv.cull(); setCrumbs();
    }
    function focusTopic(id) {
      const topic = TOPICS.get(id);
      if (!topic) return;
      const inScene = gv.nodes.find(node => node.topicId === id && !node.portal);
      if (inScene) { gv.select(inScene); return; }
      if (topic.tasks.length) dive(topic.tasks[0], id);
    }
    async function dive(number, topicId = null) {
      if (busy) return;
      if (level === number) { if (topicId) focusTopic(topicId); return; }
      if (level) await ascend();
      busy = true;
      try { await diveInner(number); } finally { busy = false; }
      if (topicId) focusTopic(topicId);
    }
    async function diveInner(number) {
      const origin = gv.nodes.find(node => node.n === number);
      if (!origin) return;
      origin.el.classList.add("opening");
      gv.nodes.forEach(node => node.el.classList.toggle("fade", node !== origin));
      gv.links.forEach(link => link.el.classList.add("fade"));
      const { nodes, edges } = topicScene(number);
      // Раскладка заранее, чтобы знать, куда лететь узлам и камере.
      const dir = gv.dir();
      const shadow = packedLayout(nodes, edges.filter(edge => edge.type !== "related"), { dir, ...gapsFor(nodes, dir) }, gv.aspect());
      nodes.forEach(node => { const p = shadow.pos.get(node.id); node.x = p.x; node.y = p.y; });
      const box = bboxOf(nodes), dx = origin.x - (box.x + box.w / 2), dy = origin.y - (box.y + box.h / 2);
      const targets = nodes.map(node => ({ x: node.x + dx, y: node.y + dy, r: node.r }));
      const camera = gv.cam.to(gv.cam.fit(bboxOf(targets), 56, minK(true)), 800);
      await new Promise(done => setTimeout(done, REDUCED ? 0 : 220));
      const ghosts = gv.nodes.filter(node => node !== origin).map(node => node.el);
      gv.halo?.remove();
      gv.halo = svgEl("rect", { class: "kmap-halo-r", rx: 22 }, gv.gHalo);
      gv.animating = true;
      gv.setScene(nodes, edges, { fit: false });
      gv.nodes.forEach((node, i) => { node.x = targets[i].x; node.y = targets[i].y; });
      gv.links.forEach(link => { if (link.route) link.route = link.route.map(p => ({ x: p.x + dx, y: p.y + dy })); });
      ghosts.forEach(el => { el.classList.remove("fade", "opening"); el.classList.add("ghost"); gv.gNodes.prepend(el); });
      gv.links.forEach((link, i) => { link.el.style.animationDelay = `${REDUCED ? 0 : 280 + i * 8}ms`; link.el.classList.add("grow"); });
      const scene = gv.nodes;
      await animate(700, (e, p) => {
        scene.forEach((node, i) => {
          const q = ease(Math.min(1, Math.max(0, (p * 700 - i * 8) / 520)));
          node.x = origin.x + (targets[i].x - origin.x) * q;
          node.y = origin.y + (targets[i].y - origin.y) * q;
          node.s = q;
        });
        gv.draw();
      });
      scene.forEach((node, i) => { node.x = targets[i].x; node.y = targets[i].y; node.s = 1; });
      gv.animating = false; gv.draw();
      await camera;
      level = number; gv.deep = true;
      gv.select(null); gv.cull(); setCrumbs();
    }
    async function ascend() {
      if (!level || busy) return;
      busy = true;
      try { await ascendInner(); } finally { busy = false; }
    }
    async function ascendInner() {
      const box = bboxOf(gv.nodes), cx = box.x + box.w / 2, cy = box.y + box.h / 2;
      const scene = gv.nodes, from = scene.map(node => ({ x: node.x, y: node.y }));
      gv.animating = true;
      gv.gEdges.replaceChildren(); gv.halo?.remove(); gv.halo = null;
      gv.panel.classList.remove("open");
      await animate(380, e => {
        scene.forEach((node, i) => { node.x = from[i].x + (cx - from[i].x) * e; node.y = from[i].y + (cy - from[i].y) * e; node.s = 1 - e; });
        gv.draw();
      });
      gv.animating = false;
      level = null; gv.deep = false;
      gv.setScene(taskNodes(), taskEdges(), { fit: false });
      gv.nodes.forEach(node => node.el.classList.add("appear"));
      await gv.cam.to(gv.cam.fit(bboxOf(gv.nodes), 48, minK(false)), 650);
      gv.select(null); gv.cull(); setCrumbs();
    }
    document.addEventListener("keydown", event => {
      if (event.key === "Escape" && !host.hidden && level) ascend();
    });
    let rendered = false;
    return {
      render() {
        if (busy) return;
        const was = level;
        showTop();
        rendered = true; this.stale = false;
        if (was) dive(was);
      },
      ensure() { if (!rendered || this.stale) this.render(); },
      stale: false,
      dive,
    };
  }

  /* ═════════════ Вкладка «По заданиям» ═════════════ */
  function tasksTab() {
    const host = root.querySelector('[data-kmap-panel="tasks"]');
    const head = host.querySelector(".kmap-a-head"), list = host.querySelector(".kmap-a-list"), detail = host.querySelector(".kmap-a-detail");
    let level = null, open = null, filter = "all", enter = false;

    const taskFilters = [["all", `Все ${DATA.tasks.length}`], ["p1", "Часть 1"], ["p2", "Часть 2"], ["weak", `Ниже ${TH}%`]];
    const topicFilters = () => {
      const items = [["all", "Все темы"], ["weak", `Ниже ${TH}%`], ["ready", "Можно начинать"], ["decayed", "Подзабылось"]];
      if (OVERLAY) items.push(["risk", "Не успеть"]);
      return items;
    };
    const topicMatch = topic => filter === "all" || (filter === "weak" && topic.mastery < TH) || (filter === "ready" && topic.state === "available")
      || (filter === "decayed" && topic.state === "decayed") || (filter === "risk" && !topic.reachable);
    const taskMatch = task => filter === "all" || (filter === "p1" && task.part === 1) || (filter === "p2" && task.part === 2) || (filter === "weak" && task.mastery < TH);

    /* Порядок тем внутри задания — по слоям обязательных связей: сначала то,
       что ничего не требует, дальше — то, что оно открывает. */
    function ordered(topics) {
      const ids = new Set(topics.map(topic => topic.id)), depth = new Map();
      const walk = (id, stack = new Set()) => {
        if (depth.has(id)) return depth.get(id);
        if (stack.has(id)) return 0;
        stack.add(id);
        const before = LINKS.filter(link => link.to === id && ids.has(link.from) && ORDERING.has(link.kind)).map(link => walk(link.from, stack));
        const value = before.length ? 1 + Math.max(...before) : 0;
        depth.set(id, value);
        return value;
      };
      topics.forEach(topic => walk(topic.id));
      return [...topics].sort((a, b) => depth.get(a.id) - depth.get(b.id) || a.title.localeCompare(b.title, "ru"));
    }
    function chainOf(id, ids) {
      const up = new Set(), down = new Set();
      const walk = (from, set, forward) => LINKS.forEach(link => {
        if (!ORDERING.has(link.kind)) return;
        const [a, b] = forward ? [link.from, link.to] : [link.to, link.from];
        if (a === from && ids.has(b) && !set.has(b)) { set.add(b); walk(b, set, forward); }
      });
      walk(id, up, false); walk(id, down, true);
      return { up, down };
    }

    function chips(items) {
      return `<div class="kmap-chips" role="group" aria-label="Фильтр">${items.map(([key, label]) => `<button type="button" data-filter="${key}" aria-pressed="${filter === key}">${esc(label)}</button>`).join("")}</div>`;
    }
    function taskCard(task, phone) {
      const isOpen = open === task.number;
      const sub = task.topic_count ? `${points(task.points)} · ${task.mastery}% · ${topicsWord(task.topic_count)}` : `${points(task.points)} · темы готовятся`;
      return `<li><button type="button" class="kmap-card task ${tone(task.mastery)}${isOpen ? " open" : ""}${OVERLAY && task.unreachable_count ? " risk" : ""}" data-task="${task.number}"${task.topic_count ? "" : ` aria-expanded="${isOpen}"`}>
          <span class="kmap-num">${task.number}</span>
          <span class="kmap-copy"><strong>${esc(task.title)}</strong><small>${sub}</small></span>
          <span class="kmap-caret" aria-hidden="true">${task.topic_count ? "›" : ""}</span>
          <span class="kmap-bar"><i style="width:${task.mastery}%"></i></span>
        </button>${phone && isOpen ? `<div class="kmap-inline-detail">${taskDetail(task)}</div>` : ""}</li>`;
    }
    function taskDetail(task) {
      return `${taskHead(task)}${taskLinksHtml(task.number)}
        <div class="kmap-actions">${task.topic_count ? `<button type="button" class="button button-primary" data-enter="${task.number}">Темы задания</button><button type="button" class="button" data-graph-task="${task.number}">В графе</button>` : '<span class="muted">Темы этого задания методист ещё размечает.</span>'}</div>`;
    }
    function topicCard(topic, phone, marks) {
      const isOpen = open === topic.id;
      const needCount = needsOf(topic.id).filter(link => link.kind === "prerequisite").length, openCount = opensOf(topic.id).length;
      const links = [needCount ? `нужно ${needCount}` : "без требований", openCount ? `открывает ${openCount}` : ""].filter(Boolean).join(" · ");
      const mark = marks.up.has(topic.id) ? " up" : marks.down.has(topic.id) ? " down" : "";
      const other = topic.tasks.filter(n => n !== level);
      return `<li><button type="button" class="kmap-card topic s-${topic.state}${isOpen ? " open" : ""}${mark}${marks.any && !isOpen && !mark ? " dim" : ""}" data-topic="${topic.id}" aria-expanded="${isOpen}">
          <span class="kmap-ring" style="--p:${topic.mastery}"><b>${topic.mastery}</b></span>
          <span class="kmap-copy"><strong>${esc(topic.title)}</strong><small>${links}${other.length ? ` · также №${other.join(", №")}` : ""}</small></span>
          <span class="kmap-state s-${topic.state}">${esc(topic.state_label)}</span>
          ${OVERLAY && !topic.reachable ? '<span class="kmap-risk">не успеть</span>' : ""}
        </button>${phone && isOpen ? `<div class="kmap-inline-detail">${topicDetail(topic)}</div>` : ""}</li>`;
    }

    function overview() {
      const ready = DATA.tasks.filter(task => task.topic_count);
      const done = ready.filter(task => task.mastery >= TH).length;
      const pointsDone = ready.filter(task => task.mastery >= TH).reduce((sum, task) => sum + task.points, 0);
      const pointsAll = DATA.tasks.reduce((sum, task) => sum + task.points, 0);
      return `<p class="eyebrow">Подготовка по заданиям</p><h3>Освоено ${done} из ${DATA.tasks.length}</h3>
        ${meter(Math.round((pointsDone / Math.max(1, pointsAll)) * 100))}
        <p class="kmap-facts">${pointsDone} из ${points(pointsAll)} в освоенных заданиях</p>
        <p class="muted">Нажмите на задание — откроются его темы: освоение каждой, что нужно сначала и что тема откроет дальше.</p>`;
    }
    function renderTasks(phone) {
      head.innerHTML = chips(taskFilters);
      const items = DATA.tasks.filter(taskMatch);
      const parts = [1, 2].map(part => [part, items.filter(task => task.part === part)]).filter(([, tasks]) => tasks.length);
      list.innerHTML = parts.length
        ? parts.map(([part, tasks]) => `<section><h2 class="kmap-part">Часть ${part} <span>${part === 1 ? "краткий ответ" : "развёрнутый ответ"}</span></h2><ol class="kmap-grid">${tasks.map(task => taskCard(task, phone)).join("")}</ol></section>`).join("")
        : '<p class="muted">Под этот фильтр заданий нет.</p>';
      if (!phone) detail.innerHTML = open && TASKS.get(open) ? taskDetail(TASKS.get(open)) : overview();
    }
    function renderTopics(phone) {
      const task = TASKS.get(level), all = topicsOf(level), ids = new Set(all.map(topic => topic.id));
      head.innerHTML = `<div class="kmap-a-crumbs"><button type="button" class="kmap-back" data-leave>← Все задания</button><span><b>№${task.number}</b> ${esc(task.title)}</span></div>${chips(topicFilters())}`;
      const chain = open && ids.has(open) ? chainOf(open, ids) : { up: new Set(), down: new Set() };
      const marks = { ...chain, any: chain.up.size + chain.down.size > 0 };
      const shown = ordered(all.filter(topicMatch));
      const groups = new Map();
      shown.forEach(topic => { const key = topic.group || ""; (groups.get(key) || groups.set(key, []).get(key)).push(topic); });
      const titled = groups.size > 1 || (groups.size === 1 && !groups.has(""));
      const summary = phone && !open ? `<div class="kmap-inline-detail summary">${taskHead(task)}${taskLinksHtml(task.number)}</div>` : "";
      list.innerHTML = summary + (shown.length
        ? [...groups.entries()].sort(([a], [b]) => (a === "") - (b === "") || 0).map(([group, topics]) => `<section>${titled ? `<h2 class="kmap-part">${esc(group || "Отдельные темы")} <span>${topicsWord(topics.length)}</span></h2>` : ""}<ol class="kmap-grid topics">${topics.map(topic => topicCard(topic, phone, marks)).join("")}</ol></section>`).join("")
        : '<p class="muted">Под этот фильтр тем нет.</p>');
      if (!phone) {
        const topic = open && TOPICS.get(open);
        detail.innerHTML = topic ? topicDetail(topic) : `${taskHead(task)}<p class="muted">Темы идут в порядке освоения: сначала те, что ничего не требуют. Нажмите на тему — подсветится, что нужно до неё (жёлтым) и что она откроет (синим).</p>${taskLinksHtml(task.number)}
          <div class="kmap-actions"><button type="button" class="button" data-graph-task="${task.number}">В графе</button></div>`;
      }
    }
    function render() {
      const phone = isPhone();
      detail.hidden = phone;
      host.classList.toggle("is-topics", !!level);
      if (level) renderTopics(phone); else renderTasks(phone);
      if (enter && !REDUCED) { list.classList.remove("kmap-enter"); void list.offsetWidth; list.classList.add("kmap-enter"); }
      enter = false;
    }
    function goTask(number, topicId = null) {
      if (!TASKS.get(number)?.topic_count) { level = null; open = number; filter = "all"; render(); return; }
      level = number; open = topicId; filter = "all"; enter = true; render();
      toHead();
      if (topicId) host.querySelector(`[data-topic="${topicId}"]`)?.scrollIntoView({ block: "nearest", behavior: REDUCED ? "auto" : "smooth" });
    }
    function leave() {
      const was = level;
      level = null; open = was; filter = "all"; enter = true; render();
      toHead();
    }
    // Вход в задание и выход из него начинаются с начала списка, а не с того
    // места, где была нажатая карточка.
    function toHead() {
      if (head.getBoundingClientRect().top < 0) head.scrollIntoView({ block: "start", behavior: REDUCED ? "auto" : "smooth" });
    }
    host.addEventListener("click", event => {
      const target = event.target;
      const pick = target.closest("[data-filter]");
      if (pick) { filter = pick.dataset.filter; render(); return; }
      if (target.closest("[data-leave]")) { leave(); return; }
      const into = target.closest("[data-enter]");
      if (into) { goTask(+into.dataset.enter); return; }
      const toGraph = target.closest("[data-graph-task]");
      if (toGraph) { showTab("graph"); graphView.dive(+toGraph.dataset.graphTask); return; }
      const topicInGraph = target.closest("[data-graph-topic]");
      if (topicInGraph) {
        const topic = TOPICS.get(+topicInGraph.dataset.graphTopic);
        showTab("graph");
        graphView.dive(topic.tasks.includes(level) ? level : topic.tasks[0], topic.id);
        return;
      }
      const taskLink = target.closest("[data-task-link]");
      if (taskLink) { const n = +taskLink.dataset.taskLink; if (level) goTask(n); else { open = n; render(); } return; }
      const topicLink = target.closest("[data-topic-link]");
      if (topicLink) {
        const topic = TOPICS.get(+topicLink.dataset.topicLink);
        if (!topic) return;
        if (level && topic.tasks.includes(level)) { open = topic.id; filter = "all"; render(); }
        else if (topic.tasks.length) goTask(topic.tasks[0], topic.id);
        return;
      }
      const card = target.closest("[data-task]");
      if (card) {
        const n = +card.dataset.task;
        // Задание с темами — сразу внутрь, как в графе; без тем — только карточка.
        if (TASKS.get(n)?.topic_count) { goTask(n); return; }
        open = open === n && isPhone() ? null : n;
        render();
        if (isPhone() && open) host.querySelector(`[data-task="${open}"]`)?.scrollIntoView({ block: "nearest", behavior: REDUCED ? "auto" : "smooth" });
        return;
      }
      const topicCardEl = target.closest("[data-topic]");
      if (topicCardEl) {
        const id = +topicCardEl.dataset.topic;
        open = open === id ? null : id;
        render();
      }
    });
    document.addEventListener("keydown", event => {
      if (event.key === "Escape" && !host.hidden && level) leave();
    });
    return { render, open: n => goTask(n) };
  }

  /* ═════════════ Вкладки ═════════════ */
  const tabs = root.querySelectorAll("[data-kmap-tab]");
  const graphView = graphTab();
  const tasksView = tasksTab();
  const views = { graph: graphView, tasks: tasksView };
  let current = null;
  function showTab(id) {
    if (!views[id]) id = "graph";
    tabs.forEach(tab => tab.setAttribute("aria-selected", String(tab.dataset.kmapTab === id)));
    root.querySelectorAll("[data-kmap-panel]").forEach(panel => (panel.hidden = panel.dataset.kmapPanel !== id));
    try { localStorage.setItem("kmap-tab", id); } catch (error) { /* хранилище недоступно — вкладка просто не запомнится */ }
    if (current === id) return;
    current = id;
    if (id === "graph") graphView.ensure(); else tasksView.render();
  }
  tabs.forEach(tab => tab.addEventListener("click", () => {
    history.replaceState(null, "", `#${tab.dataset.kmapTab}`);
    showTab(tab.dataset.kmapTab);
  }));
  // Пересчёт только при смене «телефон ↔ компьютер»: обычный ресайз не сбрасывает выбранное.
  let phoneMode = isPhone(), resizeTimer;
  addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      if (isPhone() === phoneMode) return;
      phoneMode = isPhone();
      if (current === "graph") graphView.render();
      else { tasksView.render(); graphView.stale = true; }
    }, 200);
  });
  let first = location.hash.slice(1);
  if (!views[first]) { try { first = localStorage.getItem("kmap-tab") || "graph"; } catch (error) { first = "graph"; } }
  showTab(first);
})();
