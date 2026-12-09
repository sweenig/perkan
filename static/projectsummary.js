// Project summary page: time by project for a sprint (donut), and time on one project's cards over time.
// Data: GET /api/sprint/<id|active>/burnup (by_project) and GET /api/project-summary. The URL keeps the choices:
// ?sprint=<id> (default: the active sprint), ?project=<name>, ?pbucket=day|week|month and ?phide=1|0.

// ---- time by project: one sprint, or every sprint that has started
const allSprints = () => params().get('allsprints') === '1';

async function showSprintPie() {
  const all = allSprints();
  const ref = params().get('sprint') || 'active';
  if (pieChart) { pieChart.destroy(); pieChart = null; }
  $('buPieWrap').hidden = true;
  $('buPieEmpty').hidden = true;
  $('buSub').textContent = '';
  $('psAll').checked = all;
  $('psSprint').disabled = all || ![...$('psSprint').options].some((o) => o.value !== '');   // the hidden "Select a sprint…" placeholder has no value; "No sprints yet" has none either
  $('psPieNote').textContent = all
    ? "Minutes the cards spent in working columns while they were in a sprint, added up over every sprint that has started. A carried-over card counts in each sprint only for the time it was there."
    : "Same measure as the burn-up: minutes the sprint's cards spent in working columns. Cards worked in parallel each count.";
  let data;
  try {
    data = await api(all ? '/api/sprints/time-by-project' : `/api/sprint/${encodeURIComponent(ref)}/burnup?step=day`);
  } catch (err) {
    $('buPieEmpty').hidden = false;
    $('buPieEmpty').textContent = err.message + (ref === 'active' ? '. Pick a sprint above, or start one on the Sprints page.' : '.');
    return;
  }
  if (all) {
    $('buSub').textContent = `${data.sprints} sprints`;
    $('buPieEmpty').textContent = 'No time was spent in any sprint yet.';
  } else {
    $('psSprint').value = data.sprint.id;
    $('buPieEmpty').textContent = 'No time was spent in this sprint yet.';
  }
  renderPie(data);
}

$('psAll').addEventListener('change', () => {
  const p = params();
  if ($('psAll').checked) p.set('allsprints', '1'); else p.delete('allsprints');
  history.replaceState(null, '', `?${p}`);
  showSprintPie();
});

function buildSprintSelect(sprints) {
  const select = $('psSprint');
  select.replaceChildren();
  if (!sprints.length) {
    select.appendChild(new Option('No sprints yet', ''));
    select.disabled = true;
    return;
  }
  select.appendChild(Object.assign(new Option('Select a sprint…', ''), { disabled: true, hidden: true }));
  sprints.forEach((s) => select.appendChild(new Option(sprintLabel(s), s.id)));
  select.addEventListener('change', () => {
    const p = params();
    p.set('sprint', select.value);
    history.replaceState(null, '', `?${p}`);
    showSprintPie();
  });
}

let pieChart = null;
function renderPie(data) {
  const rows = data.by_project || [];
  if (pieChart) { pieChart.destroy(); pieChart = null; }
  $('buPieEmpty').hidden = rows.length > 0;
  $('buPieWrap').hidden = rows.length === 0;
  if (!rows.length) return;
  const total = rows.reduce((a, r) => a + r.minutes, 0);
  const pct = (n) => `${Math.round((n / total) * 100)}%`;
  const text = '#e6e8ee';
  pieChart = new Chart($('buPie'), {
    type: 'doughnut',
    data: {
      labels: rows.map((r) => r.project || 'No project'),
      datasets: [{ data: rows.map((r) => r.minutes), backgroundColor: rows.map((r) => r.color || '#6b7280'), borderColor: '#131320', borderWidth: 2 }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      cutout: '35%',
      // a slice or a legend item selects that project in the summary below ("No project" has none to select)
      onClick: (_e, els) => { if (els.length) pickProject(rows[els[0].index].project); },
      onHover: (e, els, chart) => { chart.canvas.style.cursor = els.length && rows[els[0].index].project ? 'pointer' : 'default'; },
      plugins: {
        legend: {
          position: 'right',
          onClick: (_e, item) => pickProject(rows[item.index].project),
          onHover: (e, item, legend) => { legend.chart.canvas.style.cursor = rows[item.index].project ? 'pointer' : 'default'; },
          onLeave: (e, item, legend) => { legend.chart.canvas.style.cursor = 'default'; },
          labels: {
            color: text, boxWidth: 12, boxHeight: 12, padding: 10, usePointStyle: true, font: { size: 13 },
            generateLabels: (chart) => chart.data.labels.map((l, i) => ({
              text: `${l}  ${fmtMinutes(rows[i].minutes)} · ${pct(rows[i].minutes)}`,
              fillStyle: rows[i].color || '#6b7280', strokeStyle: rows[i].color || '#6b7280', fontColor: text, pointStyle: 'circle', index: i,
            })),
          },
        },
        tooltip: { callbacks: { label: (c) => ` ${c.label}: ${fmtMinutesBoth(c.parsed)} (${pct(c.parsed)})` } },
      },
    },
  });
}

// ---- project summary: time on one project's cards, by day / week / month, by card, and a table
let projHidden = false;
const projHideQuery = () => (params().get('phide') === '1' ? '&hide_empty=true' : '');   // empty days/weeks/months are shown unless asked
let projBars = null, projPie = null, projects = [];
const projBucket = () => (['week', 'month'].includes(params().get('pbucket')) ? params().get('pbucket') : 'day');

async function buildProjects() {
  try { projects = (await api('/api/projects')).projects || []; } catch (e) { projects = []; }
  const sel = $('buProjSel');
  sel.appendChild(Object.assign(el('option', '', 'Choose a project'), { value: '' }));
  projects.forEach((p) => sel.appendChild(Object.assign(el('option', '', p.name), { value: p.name })));
  sel.value = params().get('project') || '';
  if (sel.value) showProject();
}

// y axis for the bars: the top rounded up to a whole number of nice hour steps (0.25 h ... 500 h), so the minute
// ticks on the left and the hour ticks on the right sit at the same heights. Returns { max, ticks } in minutes.
function hourAxis(maxMinutes) {
  const hours = Math.max(maxMinutes, 1) / 60;
  const step = [0.25, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000].find((s) => hours / s <= 6) || 1000;
  const n = Math.max(1, Math.ceil(hours / step - 1e-9));
  return { max: n * step * 60, ticks: Array.from({ length: n + 1 }, (_, i) => i * step * 60) };
}

const CARD_PALETTE = ['#b78ef5', '#5ac3ab', '#f5a45d', '#76c7ee', '#e45df5', '#d5b82a', '#21c94c', '#ce7373'];
// a card's colour is its rank among the project's cards (same in the bars and the donut); "Other" has no id and is gray
const cardColor = (i, id) => (id === null ? '#6b7280' : CARD_PALETTE[i % CARD_PALETTE.length]);

// the card donut can be hidden; the choice is kept in this browser
const DONUT_KEY = 'perkan.projectDonutHidden';
let donutHidden = false;
try { donutHidden = localStorage.getItem(DONUT_KEY) === '1'; } catch (e) { /* storage blocked: shown */ }
function applyDonut() {
  $('buProjPieWrap').hidden = donutHidden;
  const b = $('buProjDonutBtn');
  b.setAttribute('aria-pressed', String(donutHidden));
  b.textContent = donutHidden ? 'Show card donut' : 'Hide card donut';
}

function pickProject(name) {
  const sel = $('buProjSel');
  if (!name || ![...sel.options].some((o) => o.value === name)) return;
  sel.value = name;
  showProject();
}

async function showProject() {
  const name = $('buProjSel').value, bucket = projBucket();
  const p = params();
  if (name) p.set('project', name); else p.delete('project');
  history.replaceState(null, '', `?${p}`);
  $('buProjBucket').hidden = !name;
  $('buProjHide').hidden = !name;
  $('buProjDonutBtn').hidden = !name;
  applyDonut();
  $('buProjEmpty').hidden = !!name;
  $('buProjBody').hidden = !name;
  document.querySelectorAll('#buProjBucket [data-bucket]').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.bucket === bucket)));
  if (projBars) { projBars.destroy(); projBars = null; }
  if (projPie) { projPie.destroy(); projPie = null; }
  if (!name) return;
  let d;
  try { d = await api(`/api/project-summary?project=${encodeURIComponent(name)}&bucket=${bucket}${projHideQuery()}`); } catch (e) {
    $('buProjTotal').textContent = `Could not load the project: ${e.message}`;
    return;
  }
  const hideBtn = $('buProjHide');
  const unit = { day: 'days', week: 'weeks', month: 'months' }[d.bucket];
  hideBtn.setAttribute('aria-pressed', String(!!d.hide_empty));
  hideBtn.textContent = d.hide_empty ? `Show empty ${unit}` : `Hide empty ${unit}`;
  hideBtn.title = d.hide_empty ? `${d.hidden_buckets} ${unit} with no work are left off the axis; all the time is still in the bars.` : '';
  projHidden = !!d.hide_empty;
  const text = '#e6e8ee', grid = '#2a2a3a';
  $('buProjTotal').textContent = d.first
    ? `${fmtMinutesBoth(d.total_minutes)} worked across ${d.cards.length} cards, ${fmtDate(d.first, { month: 'short', day: 'numeric', year: 'numeric' })} to ${fmtDate(d.last, { month: 'short', day: 'numeric', year: 'numeric' })}.`
    : `No time worked on ${d.project} yet (${d.cards.length} cards).`;
  // estimate accuracy: only cards that have the estimate and some worked time count; the others are left out
  const est = (t, name) => (t.cards
    ? `${name}: ${fmtMinutes(t.estimated_minutes)} estimated, ${fmtMinutes(t.worked_minutes)} worked, ${t.ratio}\u00D7 over ${t.cards} ${t.cards === 1 ? 'card' : 'cards'}`
    : `${name}: no estimated card has worked time yet`);
  const e = d.estimates || {};
  $('buProjEstimates').textContent = e.original
    ? `${est(e.original, 'Original estimate')}. ${est(e.final, 'Final estimate')}. (1\u00D7 = on target; above 1\u00D7 it took longer. Cards without the estimate are left out.)`
    : '';
  if (d.buckets.length) {
    const axis = hourAxis(Math.max(0, ...d.buckets.map((b) => b.minutes)));
    projBars = new Chart($('buProjBars'), {
      type: 'bar',
      // stacked: every card (the donut's top 25, plus Other) adds its minutes to the bar's height; same colours as the donut
      data: {
        labels: d.buckets.map((b) => b.label),
        datasets: d.series.map((s, i) => ({ label: s.title, data: s.minutes, backgroundColor: cardColor(i, s.id), borderColor: '#131320', borderWidth: 1 })),
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        interaction: { mode: 'nearest', intersect: true },
        scales: {
          x: { stacked: true, ticks: { color: text, maxRotation: 60, autoSkip: true }, grid: { color: grid } },
          // two scales for the same bars: minutes on the left, hours on the right, with gridlines at the same heights
          y: { stacked: true, min: 0, max: axis.max, afterBuildTicks: (s) => { s.ticks = axis.ticks.map((value) => ({ value })); },
            title: { display: true, text: 'Minutes worked', color: text }, ticks: { color: text }, grid: { color: grid } },
          y1: { position: 'right', min: 0, max: axis.max, afterBuildTicks: (s) => { s.ticks = axis.ticks.map((value) => ({ value })); },
            title: { display: true, text: 'Hours worked', color: text }, ticks: { color: text, callback: (v) => fmtHours(v) }, grid: { drawOnChartArea: false } },
        },
        plugins: {
          legend: { display: false },
          tooltip: {
            callbacks: {
              title: (items) => (items.length ? `${items[0].label}: ${fmtMinutesBoth(d.buckets[items[0].dataIndex].minutes)} in all` : ''),
              label: (c) => ` ${c.dataset.label}: ${fmtMinutesBoth(c.parsed.y)}`,
            },
          },
        },
      },
    });
  }
  if (d.top.length) {
    const total = d.top.reduce((a, r) => a + r.minutes, 0);
    const pct = (n) => `${Math.round((n / total) * 100)}%`;
    const fills = d.top.map((r, i) => cardColor(i, r.id));
    projPie = new Chart($('buProjPie'), {
      type: 'doughnut',
      data: { labels: d.top.map((r) => (r.cards ? `Other (${r.cards} cards)` : r.title)), datasets: [{ data: d.top.map((r) => r.minutes), backgroundColor: fills, borderColor: '#131320', borderWidth: 2 }] },
      options: {
        responsive: true, maintainAspectRatio: false, cutout: '35%',
        plugins: {
          legend: { display: d.top.length <= 10, position: 'right', labels: { color: text, boxWidth: 12, usePointStyle: true } },
          tooltip: { callbacks: { label: (c) => ` ${c.label}: ${fmtMinutesBoth(c.parsed)} (${pct(c.parsed)})` } },
        },
      },
    });
  }
  projCards = d.cards;
  projSprints = d.sprints || [];
  renderProjTable();
}

// the card table: click a header to sort by it (again to reverse); default is completed date, newest first
const PROJ_COLS = [
  { key: 'title', label: 'Card', text: true, value: (c) => c.title },
  { key: 'column', label: 'Status', text: true, value: (c) => c.column },
  { key: 'original', label: 'Original est.', value: (c) => c.original_estimate },
  { key: 'final', label: 'Final est.', value: (c) => c.final_estimate },
  { key: 'minutes', label: 'Work minutes', value: (c) => c.minutes },
  { key: 'hours', label: 'Work hours', value: (c) => c.minutes },
  { key: 'completed', label: 'Completed', value: (c) => c.completed_at },
];
const NUM_FROM = 2;       // from Original est. on, the columns are numbers/dates and align right
let projCards = [], projSprints = [], projSort = { key: 'completed', dir: 'desc' };
const collapsedSprints = new Set();      // sprint ids (or 'none') whose cards are folded away; kept while the page is open

function sortedCards(cards) {
  const col = PROJ_COLS.find((c) => c.key === projSort.key);
  const sign = projSort.dir === 'asc' ? 1 : -1;
  // empty values (not completed, unknown time) go last whichever way it is sorted
  const empty = (v) => v === null || v === undefined || v === '';
  return [...cards].sort((a, b) => {
    const x = col.value(a), y = col.value(b);
    if (empty(x) || empty(y)) return empty(x) === empty(y) ? 0 : (empty(x) ? 1 : -1);
    const r = col.text ? String(x).localeCompare(String(y), undefined, { sensitivity: 'base' }) : (x < y ? -1 : (x > y ? 1 : 0));
    return r * sign || a.title.localeCompare(b.title, undefined, { sensitivity: 'base' });
  });
}

// the card table is grouped by sprint (each group folds); a header click sorts the cards inside every group
function renderProjTable() {
  const done = (iso) => (iso ? fmtDate(iso.slice(0, 10), { month: 'short', day: 'numeric', year: 'numeric' }) : '');
  const t = el('table', 'bu-table');
  const head = el('tr');
  PROJ_COLS.forEach((c, i) => {
    const th = el('th', i >= NUM_FROM ? 'num' : '');
    const active = c.key === projSort.key;
    th.setAttribute('aria-sort', active ? (projSort.dir === 'asc' ? 'ascending' : 'descending') : 'none');
    const btn = el('button', 'bu-sort', c.label + (active ? (projSort.dir === 'asc' ? ' \u25B2' : ' \u25BC') : ''));
    btn.type = 'button';
    btn.addEventListener('click', () => {
      projSort = { key: c.key, dir: active ? (projSort.dir === 'asc' ? 'desc' : 'asc') : (c.text ? 'asc' : 'desc') };
      renderProjTable();
    });
    th.appendChild(btn);
    head.appendChild(th);
  });
  t.appendChild(el('thead')).appendChild(head);
  const groups = projSprints.map((sp) => ({ id: sp.id, label: sp.name, state: sp.state, cards: projCards.filter((c) => c.sprint_id === sp.id) }));
  const loose = projCards.filter((c) => !c.sprint_id || !projSprints.some((sp) => sp.id === c.sprint_id));
  if (loose.length) groups.push({ id: 'none', label: 'No sprint', state: '', cards: loose });
  groups.filter((g) => g.cards.length).forEach((g) => {
    const open = !collapsedSprints.has(g.id);
    const body = el('tbody');
    const total = g.cards.reduce((a, c) => a + (c.minutes || 0), 0);
    const tr = el('tr', 'bu-group');
    const th = el('th');
    th.colSpan = PROJ_COLS.length;
    const btn = el('button', 'bu-group-btn', `${open ? '\u25BE' : '\u25B8'} ${g.label}${g.state ? ` \u00B7 ${g.state}` : ''}`);
    btn.type = 'button';
    btn.setAttribute('aria-expanded', String(open));
    btn.appendChild(el('span', 'bu-group-sum', `${g.cards.length} ${g.cards.length === 1 ? 'card' : 'cards'} \u00B7 ${fmtMinutes(total)}`));
    btn.addEventListener('click', () => {
      if (collapsedSprints.has(g.id)) collapsedSprints.delete(g.id); else collapsedSprints.add(g.id);
      renderProjTable();
    });
    th.appendChild(btn);
    tr.appendChild(th);
    body.appendChild(tr);
    if (open) {
      sortedCards(g.cards).forEach((c) => {
        const row = el('tr');
        const mins = (v) => (v === null || v === undefined ? '' : v.toLocaleString());
        [c.title, c.column, mins(c.original_estimate), mins(c.final_estimate), c.minutes === null ? 'unknown' : c.minutes.toLocaleString(),
          c.minutes === null ? 'unknown' : (c.minutes / 60).toLocaleString(undefined, { minimumFractionDigits: 1, maximumFractionDigits: 1 }), done(c.completed_at)].forEach((cell, i) => {
          const td = el('td', i >= NUM_FROM ? 'num' : '');
          if (i === 0) {        // the card's own page
            const a = el('a', '', cell);
            a.href = `/card/${encodeURIComponent(c.id)}`;
            td.appendChild(a);
          } else {
            td.textContent = cell;
          }
          row.appendChild(td);
        });
        body.appendChild(row);
      });
    }
    t.appendChild(body);
  });
  const box = $('buProjTable');
  box.textContent = '';
  box.appendChild(t);
}

$('buProjSel').addEventListener('change', showProject);
$('buProjDonutBtn').addEventListener('click', () => {
  donutHidden = !donutHidden;
  try { localStorage.setItem(DONUT_KEY, donutHidden ? '1' : '0'); } catch (e) { /* not kept */ }
  applyDonut();
  if (projPie) projPie.resize();
});
$('buProjHide').addEventListener('click', () => {
  const p = params();
  p.set('phide', projHidden ? '0' : '1');
  history.replaceState(null, '', `?${p}`);
  showProject();
});
document.querySelectorAll('#buProjBucket [data-bucket]').forEach((b) => b.addEventListener('click', () => {
  const p = params();
  p.set('pbucket', b.dataset.bucket);
  history.replaceState(null, '', `?${p}`);
  showProject();
}));
buildProjects();

buildProjects();
(async function init() {
  let sprints = [];
  try { sprints = (await api('/api/sprints?include_closed=true')).sprints; } catch (e) { sprints = []; }
  buildSprintSelect(sprints);
  showSprintPie();
})();
