// Crosshair tooltip for the line charts drawn by web/svg.py. Delegated listeners, so
// charts swapped in by HTMX need no set-up. Text only (textContent), no HTML injection.
(function () {
  "use strict";
  const cache = new WeakMap();
  const money = {};
  function fmt(cents, cur) {
    if (!money[cur]) {
      try { money[cur] = new Intl.NumberFormat("fr-FR", { style: "currency", currency: cur }); }
      catch (e) { money[cur] = new Intl.NumberFormat("fr-FR", { minimumFractionDigits: 2 }); }
    }
    return money[cur].format(cents / 100);
  }
  function dataOf(fig) {
    if (!cache.has(fig)) {
      const el = fig.querySelector("script.chart-data");
      cache.set(fig, el ? JSON.parse(el.textContent) : null);
    }
    return cache.get(fig);
  }
  function day(iso) {
    const [y, m, d] = iso.split("-");
    return d + "/" + m + "/" + y;
  }
  function move(ev) {
    const fig = ev.target.closest && ev.target.closest("figure.line-chart");
    if (!fig) return;
    const data = dataOf(fig);
    const svg = fig.querySelector("svg");
    if (!data || !svg) return;
    const box = svg.getBoundingClientRect();
    const vx = (ev.clientX - box.left) / box.width * data.w;
    const t = Math.min(1, Math.max(0, (vx - data.x0) / (data.x1 - data.x0)));
    // days are not evenly spaced once thinned: pick the nearest by date
    const first = Date.parse(data.days[0]), last = Date.parse(data.days[data.days.length - 1]);
    const target = first + t * (last - first);
    let lo = 0, hi = data.days.length - 1;
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1;
      if (Date.parse(data.days[mid]) < target) lo = mid; else hi = mid;
    }
    const i = Math.abs(Date.parse(data.days[lo]) - target) <= Math.abs(Date.parse(data.days[hi]) - target) ? lo : hi;
    const x = data.x0 + (Date.parse(data.days[i]) - first) / Math.max(1, last - first) * (data.x1 - data.x0);
    const cross = svg.querySelector(".cross");
    cross.setAttribute("x1", x); cross.setAttribute("x2", x);
    cross.classList.add("on");
    const tip = fig.querySelector(".tip");
    tip.replaceChildren();
    const head = document.createElement("strong");
    head.textContent = day(data.days[i]);
    tip.append(head);
    for (const s of data.series) {
      const v = s.values[i];
      if (v === null || v === undefined) continue;
      const row = document.createElement("div");
      const key = document.createElement("span");
      key.className = "key " + s.cls;
      row.append(key, document.createTextNode(s.name + " : " + fmt(v, data.currency)));
      tip.append(row);
    }
    tip.hidden = false;
    const px = x / data.w * box.width;
    tip.style.left = (px > box.width * 0.6 ? px - tip.offsetWidth - 12 : px + 12) + "px";
  }
  function leave(ev) {
    const fig = ev.target.closest && ev.target.closest("figure.line-chart");
    if (!fig || fig.contains(ev.relatedTarget)) return;
    const tip = fig.querySelector(".tip");
    if (tip) tip.hidden = true;
    const cross = fig.querySelector(".cross");
    if (cross) cross.classList.remove("on");
  }
  document.addEventListener("pointermove", move);
  document.addEventListener("pointerout", leave);
})();
