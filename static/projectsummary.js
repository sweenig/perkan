// Project summary page: time by project for a sprint (donut), and time on one project's cards over time.
// Data: GET /api/sprint/<id|active>/burnup (by_project) and GET /api/project-summary. The URL keeps the choices:
// ?sprint=<id> (default: the active sprint), ?project=<name>, ?pbucket=day|week|month and ?phide=1|0.

// ---- time by project, for one sprint
async function showSprintPie() {
  const ref = params().get('sprint') || 'active';
  if (pieChart) { pieChart.destroy(); pieChart = null; }
  $('buPieWrap').hidden = true;
  $('buPieEmpty').hidden = true;
  $('buSub').textContent = '';
  let data;
  try {
    data = await api(`/api/sprint/${encodeURIComponent(ref)}/burnup?step=day`);
  } catch (err) {
    $('buPieEmpty').hidden = false;
    $('buPieEmpty').textContent = err.message + (ref === 'active' ? '. Pick a sprint above, or start one on the Sprints page.' : '.');
    return;
  }
  $('psSprint').value = data.sprint.id;
  renderPie(data);
}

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
const projHideQuery = () => { const h = params().get('phide'); return h === '1' ? '&hide_non_working=true' : (h === '0' ? '&hide_non_working=false' : ''); };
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
  $('buProjHide').hidden = !name || bucket !== 'day';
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
  hideBtn.setAttribute('aria-pressed', String(!!d.hide_non_working));
  hideBtn.textContent = d.hide_non_working ? 'Show non-working time' : 'Hide non-working time';
  hideBtn.title = d.hide_non_working ? `${d.hidden_days} non-working days are left off; their time is added to the next working day.` : '';
  projHidden = !!d.hide_non_working;
  const text = '#e6e8ee', grid = '#2a2a3a';
  $('buProjTotal').textContent = d.first
    ? `${fmtMinutesBoth(d.total_minutes)} worked across ${d.cards.length} cards, ${fmtDate(d.first, { month: 'short', day: 'numeric', year: 'numeric' })} to ${fmtDate(d.last, { month: 'short', day: 'numeric', year: 'numeric' })}.`
    : `No time worked on ${d.project} yet (${d.cards.length} cards).`;
  if (d.buckets.length) {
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
          y: { stacked: true, beginAtZero: true, title: { display: true, text: 'Minutes worked', color: text }, ticks: { color: text }, grid: { color: grid } },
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
  renderProjTable();
}

// the card table: click a header to sort by it (again to reverse); default is completed date, newest first
const PROJ_COLS = [
  { key: 'title', label: 'Card', text: true, value: (c) => c.title },
  { key: 'column', label: 'Column', text: true, value: (c) => c.column },
  { key: 'sprint', label: 'Sprint', text: true, value: (c) => c.sprint },
  { key: 'minutes', label: 'Work minutes', value: (c) => c.minutes },
  { key: 'completed', label: 'Completed', value: (c) => c.completed_at },
];
let projCards = [], projSort = { key: 'completed', dir: 'desc' };

function renderProjTable() {
  const col = PROJ_COLS.find((c) => c.key === projSort.key);
  const sign = projSort.dir === 'asc' ? 1 : -1;
  // empty values (not completed, no sprint, unknown time) go last whichever way it is sorted
  const empty = (v) => v === null || v === undefined || v === '';
  const rows = [...projCards].sort((a, b) => {
    const x = col.value(a), y = col.value(b);
    if (empty(x) || empty(y)) return empty(x) === empty(y) ? 0 : (empty(x) ? 1 : -1);
    const r = col.text ? String(x).localeCompare(String(y), undefined, { sensitivity: 'base' }) : (x < y ? -1 : (x > y ? 1 : 0));
    return r * sign || a.title.localeCompare(b.title, undefined, { sensitivity: 'base' });
  });
  const done = (iso) => (iso ? fmtDate(iso.slice(0, 10), { month: 'short', day: 'numeric', year: 'numeric' }) : '');
  const t = el('table', 'bu-table');
  const head = el('tr');
  PROJ_COLS.forEach((c, i) => {
    const th = el('th', i >= 3 ? 'num' : '');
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
  const body = el('tbody');
  rows.forEach((c) => {
    const tr = el('tr');
    [c.title, c.column, c.sprint || '', c.minutes === null ? 'unknown' : c.minutes.toLocaleString(), done(c.completed_at)]
      .forEach((cell, i) => {
        const td = el('td', i >= 3 ? 'num' : '');
        if (i === 0) {        // the card's own page
          const a = el('a', '', cell);
          a.href = `/card/${encodeURIComponent(c.id)}`;
          td.appendChild(a);
        } else {
          td.textContent = cell;
        }
        tr.appendChild(td);
      });
    body.appendChild(tr);
  });
  t.appendChild(body);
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
