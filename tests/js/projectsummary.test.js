// AI-assisted tools generated or optimized code for behaviour tests of the Perkan project summary page; human developers reviewed, tested, and validated it for security and reproducibility.
const test = require('node:test');
const assert = require('node:assert/strict');
const { openPage, sampleData } = require('./harness');

// Chart.js needs a canvas, which jsdom does not have: the page only needs something to construct and destroy.
const options = {
  skipScripts: ['vendor/chart.umd.js'],
  window: (w) => { w.Chart = class { constructor() {} destroy() {} resize() {} update() {} }; },
  routes: {
    '/api/sprints/time-by-project': () => ({ sprints: 2, by_project: [{ project: 'Alpha', minutes: 30, color: '#ff0000' }] }),
    '/api/project-summary': () => ({ project: 'Alpha', buckets: [], cards: [], totals: {} }),
  },
};
const sprints = () => [
  { id: 's1', name: 'Sprint one', state: 'active', start_date: '2026-11-30', end_date: '2026-12-04' },
  { id: 's2', name: 'Sprint two', state: 'closed', start_date: '2026-11-23', end_date: '2026-11-27' },
];
const open = (url = '/projectsummary', list = sprints()) => {
  const data = { ...sampleData(), sprints: list };
  return openPage('projectsummary', url, data, {
    ...options,
    routes: { ...options.routes, '/api/sprint/s1/burnup': () => ({ sprint: list[0], by_project: [] }),
                                 '/api/sprint/s2/burnup': () => ({ sprint: list[1], by_project: [] }),
                                 '/api/sprint/active/burnup': () => { if (!list.length) throw new Error('No active sprint'); return { sprint: list[0], by_project: [] }; } },
  });
};

test('the sprint dropdown is enabled when sprints exist, and picking one shows that sprint', async () => {
  const page = await open();
  const select = page.document.getElementById('psSprint');
  assert.equal(select.disabled, false);
  assert.equal(select.value, 's1');
  select.value = 's2';
  select.dispatchEvent(new page.window.Event('change'));
  await page.settle();
  assert.equal(page.window.location.search, '?sprint=s2');
  assert.equal(select.value, 's2');
  assert.equal(select.disabled, false);
  page.close();
});

test('"Show data from all sprints" disables the dropdown, and un-checking enables it again', async () => {
  const page = await open();
  const select = page.document.getElementById('psSprint');
  const all = page.document.getElementById('psAll');
  all.checked = true;
  all.dispatchEvent(new page.window.Event('change'));
  await page.settle();
  assert.equal(select.disabled, true);
  all.checked = false;
  all.dispatchEvent(new page.window.Event('change'));
  await page.settle();
  assert.equal(select.disabled, false);
  page.close();
});

test('with no sprints the dropdown says so and stays disabled', async () => {
  const page = await open('/projectsummary', []);
  const select = page.document.getElementById('psSprint');
  assert.equal(select.disabled, true);
  assert.equal(select.options[0].textContent, 'No sprints yet');
  page.close();
});

// ---- estimates: the card table's columns and the line under the totals
const card = (id, title, extra) => ({ id, title, column: 'done', minutes: 90, completed_at: '2026-12-01T10:00:00Z', sprint_id: 's1',
                                       original_estimate: null, final_estimate: null, ...extra });
const summary = () => ({
  project: 'Alpha', bucket: 'day', hide_empty: false, hidden_buckets: 0, first: '2026-12-01', last: '2026-12-01', total_minutes: 180,
  buckets: [], series: [], top: [], sprints: [{ id: 's1', name: 'Sprint one', state: 'active' }],
  cards: [card('c1', 'Estimated card', { original_estimate: 60, final_estimate: 120 }), card('c2', 'Unestimated card')],
  estimates: {
    original: { cards: 1, estimated_minutes: 60, worked_minutes: 90, ratio: 1.5 },
    final: { cards: 1, estimated_minutes: 120, worked_minutes: 90, ratio: 0.75 },
  },
});
const openProject = (data) => {
  const list = sprints();
  return openPage('projectsummary', '/projectsummary?project=Alpha', { ...sampleData(), sprints: list }, {
    ...options,
    routes: { ...options.routes, '/api/project-summary': () => data,
                                 '/api/sprint/s1/burnup': () => ({ sprint: list[0], by_project: [] }),
                                 '/api/sprint/active/burnup': () => ({ sprint: list[0], by_project: [] }) },
  });
};
const rowOf = (page, title) => [...page.document.querySelectorAll('#buProjTable tbody tr')]
  .find((r) => r.querySelector('td') && r.querySelector('td').textContent === title);

test('the card table has Original est. and Final est. columns, filled for an estimated card and blank for the other', async () => {
  const page = await openProject(summary());
  const heads = [...page.document.querySelectorAll('#buProjTable thead button')].map((b) => b.textContent);
  assert.deepEqual(heads.slice(0, 5), ['Card', 'Status', 'Original est.', 'Final est.', 'Work minutes']);
  assert.deepEqual([...rowOf(page, 'Estimated card').children].map((td) => td.textContent).slice(2, 5), ['60', '120', '90']);
  assert.deepEqual([...rowOf(page, 'Unestimated card').children].map((td) => td.textContent).slice(2, 5), ['', '', '90']);
  page.close();
});

test('the estimates line names the card count and ratio for both estimates', async () => {
  const page = await openProject(summary());
  const text = page.document.getElementById('buProjEstimates').textContent;
  assert.match(text, /Original estimate: 1 h estimated, 1\.5 h worked, 1\.5× over 1 card\./);
  assert.match(text, /Final estimate: 2 h estimated, 1\.5 h worked, 0\.75× over 1 card\./);
  page.close();
});

test('the estimates line says so when no estimated card has worked time', async () => {
  const data = summary();
  data.estimates = { original: { cards: 0 }, final: { cards: 0 } };
  const page = await openProject(data);
  const text = page.document.getElementById('buProjEstimates').textContent;
  assert.match(text, /Original estimate: no estimated card has worked time yet\. Final estimate: no estimated card/);
  page.close();
});
