// AI-assisted tools generated or optimized code for behaviour tests of the Perkan card page; human developers reviewed, tested, and validated it for security and reproducibility.
const test = require('node:test');
const assert = require('node:assert/strict');
const { openPage, sampleData } = require('./harness');

const estimates = (extra) => ({ original_estimate: null, final_estimate: null, estimate: null, work_minutes: 90,
                                original_error: null, final_error: null, ...extra });
const open = (est) => openPage('card', '/card/c1', sampleData(), {
  routes: {
    '/api/card/c1': () => ({ id: 'c1', title: 'A card', description: '', column: 'todo', project: 'Alpha', tags: [], links: [] }),
    '/api/card/c1/history': () => ({ id: 'c1', column: 'todo', created_at: '2026-12-01T10:00:00Z', started_at: null, completed_at: null,
                                     column_since: null, history: [], notes: [], time_in_columns: {}, estimates: est }),
  },
});
const line = (page) => page.document.getElementById('cpEstimates');

test('the estimates line shows both estimates, their error and the minutes worked', async () => {
  const page = await open(estimates({ original_estimate: 60, final_estimate: 120, original_error: 1.5, final_error: 0.75 }));
  assert.deepEqual([...line(page).children].map((s) => s.textContent),
    ['Original estimate: 60 min (1.5× the estimate)', 'Final estimate: 120 min (0.75× the estimate)', 'Worked: 90 min']);
  page.close();
});

test('a card without an estimate shows dashes and no error', async () => {
  const page = await open(estimates());
  assert.deepEqual([...line(page).children].map((s) => s.textContent),
    ['Original estimate: —', 'Final estimate: —', 'Worked: 90 min']);
  page.close();
});

test('a card with an estimate but no worked time yet shows the estimate without an error', async () => {
  const page = await open(estimates({ original_estimate: 60, work_minutes: null }));
  assert.deepEqual([...line(page).children].map((s) => s.textContent),
    ['Original estimate: 60 min', 'Final estimate: —', 'Worked: unknown']);
  page.close();
});
