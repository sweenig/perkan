// AI-assisted tools generated or optimized code for behaviour tests of the Perkan burn-up page's sprint velocity bar chart; human developers reviewed, tested, and validated it for security and reproducibility.
const test = require('node:test');
const assert = require('node:assert/strict');
const { openPage, sampleData } = require('./harness');

const A = { project: 'Alpha', color: '#ff0000' }, B = { project: 'Beta', color: '#00aa00' };
const hours = () => ({
  sprints: [
    { id: 'a', name: 'Sprint 1', state: 'closed', start_date: '2026-11-02', end_date: '2026-11-06', minutes: 0, by_project: [], done_cards: 0, cards: 0 },
    { id: 'b', name: 'Sprint 2', state: 'closed', start_date: '2026-11-09', end_date: '2026-11-13', minutes: 2280, by_project: [{ ...A, minutes: 1500 }, { ...B, minutes: 780 }], done_cards: 6, cards: 7 },
    { id: 'c', name: 'Sprint 3', state: 'active', start_date: '2026-11-16', end_date: '2026-11-20', minutes: 900, by_project: [{ ...A, minutes: 900 }], done_cards: 2, cards: 5 },
  ],
  total_minutes: 3180, as_of: '2026-11-18T00:00:00Z',
});
// the cumulative chart's own endpoint is not under test: let it fail and the page shows its note
const open = (data) => openPage('burnup', '/burnup', sampleData(), {
  routes: {
    '/api/sprints/hours': () => data,
    '/api/sprint/active/burnup': () => { throw new Error('no data in this test'); },
  },
});
const q = (page, sel) => [...page.document.querySelectorAll(sel)];

test('the chart is titled as sprint velocity', async () => {
  const page = await open(hours());
  assert.match(page.document.querySelector('#buSprintsCard h2').textContent, /Sprint velocity/);
  page.close();
});

test('bars are stacked by project in the project colours, with a legend', async () => {
  const page = await open(hours());
  const segs = q(page, '#buBars rect.bu-bar');
  assert.equal(segs.length, 3);                                  // Sprint 2: Alpha + Beta, Sprint 3: Alpha
  assert.deepEqual(segs.map((s) => s.getAttribute('fill')), ['#ff0000', '#00aa00', '#ff0000']);
  const h = segs.map((s) => Number(s.getAttribute('height')));
  assert.ok(h[0] > h[1], 'Alpha has more hours than Beta in Sprint 2');
  assert.equal(Math.round((h[0] + h[1]) / h[2] * 100) / 100, Math.round(2280 / 900 * 100) / 100);
  assert.deepEqual(q(page, '#buBarsLegend .bu-legend-item').map((i) => i.textContent), ['Alpha', 'Beta', 'Sprint in progress']);
  assert.deepEqual(q(page, '#buBars text.bu-bar-value').map((t) => t.textContent), ['38 h', '15 h']);
  page.close();
});

test('sprints with no time are hidden by default and the toggle brings them back as a marked 0 h bar', async () => {
  const page = await open(hours());
  const btn = page.document.getElementById('buHideZero');
  assert.equal(btn.hidden, false);
  assert.equal(q(page, '#buBars text.bu-bar-value').length, 2);
  btn.click();
  assert.deepEqual(q(page, '#buBars text.bu-bar-value').map((t) => t.textContent), ['0 h', '38 h', '15 h']);
  assert.equal(q(page, '#buBars rect.bu-bar-zero').length, 1);
  btn.click();
  assert.equal(q(page, '#buBars text.bu-bar-value').length, 2);
  page.close();
});

test('the toggle is not offered when every sprint tracked time', async () => {
  const d = hours();
  d.sprints = d.sprints.slice(1);
  const page = await open(d);
  assert.equal(page.document.getElementById('buHideZero').hidden, true);
  page.close();
});

test('many sprints slant the labels so they cannot overlap; few keep them under the bars', async () => {
  const d = hours();
  d.sprints = Array.from({ length: 12 }, (_, i) => ({ ...d.sprints[1], id: 'x' + i, name: 'Sprint 12/0' + (i % 10) }));
  const many = await open(d);
  assert.ok(q(many, '#buBars text.bu-bar-tick').every((t) => /rotate\(-40/.test(t.getAttribute('transform'))));
  const few = await open(hours());
  assert.ok(q(few, '#buBars text.bu-bar-tick').every((t) => !t.getAttribute('transform')));
  many.close(); few.close();
});

test('the running sprint has a dashed outline and says in progress', async () => {
  const page = await open(hours());
  assert.equal(q(page, '#buBars rect.bu-bar-outline').length, 1);
  assert.ok(q(page, '#buBars rect.bu-bar-active').length >= 1);
  assert.match(page.document.getElementById('buBars').textContent, /in progress/);
  page.close();
});

test('hovering a bar shows the sprint, hours, projects and completed cards; leaving hides it', async () => {
  const page = await open(hours());
  const hits = q(page, '#buBars rect.bu-bar-hit');
  hits[0].dispatchEvent(new page.window.Event('pointerenter'));
  const tip = page.document.getElementById('buBarsTip');
  assert.equal(tip.hidden, false);
  assert.match(tip.textContent, /Sprint 2/);
  assert.match(tip.textContent, /38 h/);
  assert.match(tip.textContent, /6 of 7 cards completed/);
  assert.match(tip.textContent, /Alpha: 25 h/);
  assert.match(tip.textContent, /Beta: 13 h/);
  hits[0].dispatchEvent(new page.window.Event('pointerleave'));
  assert.equal(tip.hidden, true);
  page.close();
});

test('the arrow keys step through the bars', async () => {
  const page = await open(hours());
  const chart = page.document.getElementById('buBars');
  chart.dispatchEvent(new page.window.Event('focus'));
  const tip = page.document.getElementById('buBarsTip');
  assert.match(tip.textContent, /Sprint 3/);
  chart.dispatchEvent(new page.window.KeyboardEvent('keydown', { key: 'ArrowLeft' }));
  assert.match(tip.textContent, /Sprint 2/);
  page.close();
});

test('no started sprints: the chart card stays hidden', async () => {
  const page = await open({ sprints: [], total_minutes: 0, as_of: '2026-11-18T00:00:00Z' });
  assert.equal(page.document.getElementById('buSprintsCard').hidden, true);
  page.close();
});
