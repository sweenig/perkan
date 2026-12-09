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
