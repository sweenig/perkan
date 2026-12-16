// AI-assisted tools generated or optimized code for the burn-up thumbnail in the Perkan page header; human developers reviewed, tested, and validated it for security and reproducibility.
// The header thumbnail of the active sprint's burn-up (its slot is in templates/_menu.html, so every page has it),
// and the drawing helper the Burn-up page shares. Data: GET /api/sprint/active/burnup/summary, refreshed every
// 15 s while the page is visible, one request per refresh; sprint null (no active sprint) hides the slot.
(function () {
  const SVG_NS = 'http://www.w3.org/2000/svg';
  const W = 120, H = 32, PAD = 3;
  const REFRESH_MS = 15000;

  // x position (0..1) of an instant: each shown day is an equal band, placed by that band's exact start and end
  // (DST safe). An instant in a hidden stretch (a weekend, the night) sits at the edge between the bands around it.
  function xFraction(iso, bands) {
    const t = Date.parse(iso);
    const n = bands.length;
    for (let i = 0; i < n; i++) {
      const a = Date.parse(bands[i].start), b = Date.parse(bands[i].end);
      if (t < a) return i / n;
      if (t <= b) return (i + (t - a) / (b - a)) / n;
    }
    return 1;
  }

  function node(tag, attrs) {
    const e = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) e.setAttribute(k, v);
    return e;
  }

  // the cumulative-minutes line with a light area under it and a dot at the latest point; data has points
  // ([at, minutes] pairs) and bands. Returns the line's path data.
  function drawSparkline(svgEl, data) {
    svgEl.replaceChildren();
    const pts = data.points;
    const maxV = Math.max(...pts.map((p) => p[1]), 1);
    const x = (f) => PAD + f * (W - 2 * PAD);
    const y = (v) => H - PAD - (v / maxV) * (H - 2 * PAD);
    const xy = pts.map((p) => [x(xFraction(p[0], data.bands)), y(p[1])]);
    const d = xy.map((p, i) => `${i ? 'L' : 'M'}${p[0].toFixed(1)} ${p[1].toFixed(1)}`).join(' ');
    const last = xy[xy.length - 1];
    svgEl.appendChild(node('line', { class: 'bu-mini-base', x1: PAD, x2: W - PAD, y1: H - PAD, y2: H - PAD }));   // the whole sprint's width: what is right of the line is still to come
    svgEl.appendChild(node('path', { class: 'bu-mini-area', d: `${d} L${last[0].toFixed(1)} ${H - PAD} L${xy[0][0].toFixed(1)} ${H - PAD} Z` }));
    svgEl.appendChild(node('path', { class: 'bu-mini-line', d }));
    svgEl.appendChild(node('circle', { class: 'bu-mini-dot', cx: last[0], cy: last[1], r: 2.5 }));
    return d;
  }

  const fmtDays = (n) => `${n.toLocaleString(undefined, { minimumFractionDigits: 1, maximumFractionDigits: 2 })} d`;

  let snapshot = null, inFlight = false;

  async function refresh() {
    const slot = document.getElementById('buMini');
    if (!slot || inFlight) return;
    inFlight = true;
    try {
      const res = await fetch('/api/sprint/active/burnup/summary');
      const data = await res.json();
      const next = JSON.stringify(data);
      if (next === snapshot) return;                    // nothing changed: leave the drawing alone
      snapshot = next;
      if (!data.sprint || !data.points.length) { slot.hidden = true; return; }
      drawSparkline(slot.querySelector('svg'), data);
      slot.querySelector('.bu-mini-total').textContent = fmtDays(data.total_days);
      slot.title = `${data.sprint.name}: ${data.total_minutes.toLocaleString()} min worked (${fmtDays(data.total_days)} of ${(data.day_minutes / 60).toLocaleString(undefined, { maximumFractionDigits: 1 })} h). Open the Burn-up page.`;
      slot.setAttribute('aria-label', slot.title);
      slot.hidden = false;
    } catch (e) { /* the thumbnail is optional: stay as it was */ }
    finally { inFlight = false; }
  }

  window.BurnupShared = { xFraction, drawSparkline };
  refresh();
  setInterval(() => { if (document.visibilityState === 'visible') refresh(); }, REFRESH_MS);
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') refresh(); });
})();
