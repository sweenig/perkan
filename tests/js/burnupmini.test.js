// AI-assisted tools generated or optimized code for behaviour tests of the Perkan header burn-up thumbnail; human developers reviewed, tested, and validated it for security and reproducibility.
const test = require('node:test');
const assert = require('node:assert/strict');
const { openPage, sampleData } = require('./harness');

const summary = () => ({
  sprint: { id: 's1', name: 'Active one', start_date: '2026-11-30', end_date: '2026-12-04' },
  points: [['2026-11-30T00:00:00Z', 0], ['2026-12-01T00:00:00Z', 720], ['2026-12-02T12:00:00Z', 2160]],
  bands: [{ start: '2026-11-30T00:00:00Z', end: '2026-12-01T00:00:00Z' }, { start: '2026-12-01T00:00:00Z', end: '2026-12-02T00:00:00Z' },
          { start: '2026-12-02T00:00:00Z', end: '2026-12-03T00:00:00Z' }],
  total_minutes: 2160, total_days: 1.5, day_minutes: 1440, as_of: '2026-12-02T12:00:00Z',
});
const open = (name, url, withSprint = true) => {
  const data = sampleData();
  if (withSprint) data.summary = summary();
  return openPage(name, url, data);
};

test('with an active sprint every page shows the line and the total worked time in days, linking to the Burn-up page', async () => {
  for (const [name, url] of [['board', '/'], ['list', '/list'], ['sprints', '/sprints'], ['projectsummary', '/projectsummary'], ['card', '/card/c1']]) {
    const page = await open(name, url);
    const slot = page.document.getElementById('buMini');
    assert.equal(slot.hidden, false, name);
    assert.equal(slot.getAttribute('href'), '/burnup', name);
    assert.equal(slot.querySelector('.bu-mini-total').textContent, '1.5 d', name);
    assert.match(slot.querySelector('path.bu-mini-line').getAttribute('d'), /^M[\d.]+ [\d.]+ L/, name);
    assert.equal(slot.querySelectorAll('path.bu-mini-line, path.bu-mini-area, circle.bu-mini-dot').length, 3, name);
    assert.match(slot.title, /Active one.*2,160 min.*1\.5 d of 24 h/, name);
    page.close();
  }
});

test('without an active sprint the slot stays hidden and nothing is thrown', async () => {
  const page = await open('board', '/', false);
  assert.equal(page.document.getElementById('buMini').hidden, true);
  assert.deepEqual(page.errors, []);
  page.close();
});

test('it costs one request on load, and a refresh redraws only when the data changed', async () => {
  const page = await open('board', '/');
  const asked = () => page.urls.filter((u) => u === '/api/sprint/active/burnup/summary').length;
  assert.equal(asked(), 1);
  const slot = page.document.getElementById('buMini');
  const line = () => slot.querySelector('path.bu-mini-line');
  const before = line();
  page.document.dispatchEvent(new page.window.Event('visibilitychange'));
  await page.settle();
  assert.equal(asked(), 2);
  assert.equal(line(), before, 'unchanged data keeps the same drawing');
  page.data.summary = { ...summary(), total_minutes: 4320, total_days: 3 };
  page.document.dispatchEvent(new page.window.Event('visibilitychange'));
  await page.settle();
  assert.equal(slot.querySelector('.bu-mini-total').textContent, '3.0 d');
  page.close();
});

test('when the sprint ends the slot hides again', async () => {
  const page = await open('board', '/');
  const slot = page.document.getElementById('buMini');
  assert.equal(slot.hidden, false);
  page.data.summary = { sprint: null, points: [], bands: [], total_minutes: 0, total_days: 0 };
  page.document.dispatchEvent(new page.window.Event('visibilitychange'));
  await page.settle();
  assert.equal(slot.hidden, true);
  page.close();
});

test('the Burn-up page keeps drawing its own chart with the shared x positions, and also shows the thumbnail', async () => {
  const data = sampleData();
  data.summary = summary();
  const s = data.sprints[0];
  const full = { sprint: s, work_columns: [{ id: 'doing', title: 'Doing' }], unit: 'minutes', step: 'hour', tz: 'UTC', as_of: '2026-12-02T12:00:00Z',
    hide_non_working: false, hidden_days: 0, non_working: [], days: ['2026-12-01', '2026-12-02'],
    bands: [{ start: '2026-12-01T00:00:00Z', end: '2026-12-02T00:00:00Z' }, { start: '2026-12-02T00:00:00Z', end: '2026-12-03T00:00:00Z' }],
    day_edges: [], points: [
      { kind: 'start', at: '2026-12-01T00:00:00Z', day: '2026-12-01', local: '2026-12-01T00:00', minutes: 0, planned_minutes: 0, added_minutes: 0 },
      { kind: 'now', at: '2026-12-02T12:00:00Z', day: '2026-12-02', local: '2026-12-02T12:00', minutes: 600, planned_minutes: 600, added_minutes: 0 }],
    total_minutes: 600, planned_minutes: 600, added_minutes: 0, additions: [], cards: [], by_project: [], unknown: [], notes: [] };
  const page = await openPage('burnup', '/burnup', data, { routes: { '/api/sprint/active/burnup': () => full } });
  assert.equal(page.document.getElementById('buMini').hidden, false);
  assert.ok(page.document.querySelector('#buChart path.bu-line'), 'the full chart is drawn');
  assert.equal(typeof page.window.BurnupShared.xFraction, 'function');
  assert.equal(page.window.BurnupShared.xFraction('2026-12-02T00:00:00Z', full.bands), 0.5);
  page.close();
});
