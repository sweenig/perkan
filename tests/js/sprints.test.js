// AI-assisted tools generated or optimized code for behaviour tests of the Perkan sprints page; human developers reviewed, tested, and validated it for security and reproducibility.
const test = require('node:test');
const assert = require('node:assert/strict');
const { openPage, sampleData } = require('./harness');

const open = (url = '/sprints', data = sampleData()) => openPage('sprints', url, data);
const titles = (page) => [...page.document.querySelectorAll('.sp-card-title')].map((e) => e.textContent);
const pill = (page, name) => page.document.querySelector(`.project-filter-pill[data-project="${name}"]`);

test('project filter: ?project= is read on load and marks that pill', async () => {
  const page = await open('/sprints?project=Alpha&keep=1');
  assert.equal(page.run('state.project'), 'Alpha');
  assert.equal(pill(page, 'Alpha').getAttribute('aria-pressed'), 'true');
  assert.equal(pill(page, 'Beta').getAttribute('aria-pressed'), 'false');
  page.close();
});

test('project filter: picking and un-picking a pill writes and removes ?project=, keeping other parameters', async () => {
  const page = await open('/sprints?keep=1');
  const historyLength = page.window.history.length;
  pill(page, 'Beta').click();
  assert.equal(page.window.location.search, '?keep=1&project=Beta');
  assert.equal(page.run('state.project'), 'Beta');
  pill(page, 'Beta').click();
  assert.equal(page.window.location.search, '?keep=1');
  assert.equal(page.run('state.project'), null);
  assert.equal(page.window.history.length, historyLength, 'replaceState: Back is not flooded');
  page.close();
});

test('project filter: a project that has no cards here is dropped from state and from the URL', async () => {
  const page = await open('/sprints?project=Nobody');
  assert.equal(page.run('state.project'), null);
  assert.equal(page.window.location.search, '');
  page.close();
});

test('autoRefresh repaints when the data changed elsewhere, and keeps the scroll position', async () => {
  const page = await open();
  assert.deepEqual(titles(page), ['Alpha card', 'Beta card']);
  page.data.cards.push({ id: 'c3', title: 'Added elsewhere', column: 'todo', project: 'Alpha', sprint: 's1' });
  page.window.scrollX = 3; page.window.scrollY = 40;
  await page.window.autoRefresh();
  assert.deepEqual(titles(page), ['Alpha card', 'Beta card', 'Added elsewhere']);
  assert.deepEqual(page.scrolledTo, [3, 40]);
  page.close();
});

test('autoRefresh leaves the page alone when nothing changed', async () => {
  const page = await open();
  const row = page.document.querySelector('.sp-card');
  await page.window.autoRefresh();
  assert.equal(page.document.querySelector('.sp-card'), row, 'same element: not repainted');
  assert.equal(page.scrolledTo, undefined);
  page.close();
});

// Each of these is a reason not to touch the page, however much the data changed.
const busy = {
  'a dialog is open': (page) => page.document.getElementById('sprintDialog').setAttribute('open', ''),
  'the card edit modal is shown': (page) => { const m = page.document.createElement('div'); m.className = 'modal'; page.document.body.appendChild(m); },
  'a card is being dragged': (page) => page.run("state.dragId = 'c1'"),
  'a form field has focus': (page) => { const i = page.document.getElementById('spName'); i.focus(); },
  'the tab is hidden': (page) => Object.defineProperty(page.document, 'visibilityState', { value: 'hidden', configurable: true }),
};
for (const [why, makeBusy] of Object.entries(busy)) {
  test(`autoRefresh does not repaint while ${why}, and catches up afterwards`, async () => {
    const page = await open();
    makeBusy(page);
    page.data.cards.push({ id: 'c3', title: 'Added elsewhere', column: 'todo', project: 'Alpha', sprint: 's1' });
    await page.window.autoRefresh();
    assert.deepEqual(titles(page), ['Alpha card', 'Beta card'], 'not repainted while busy');
    page.run("state.dragId = null");
    page.document.querySelectorAll('dialog[open]').forEach((d) => d.removeAttribute('open'));
    page.document.querySelectorAll('.modal').forEach((m) => m.remove());
    page.document.activeElement && page.document.activeElement.blur();
    Object.defineProperty(page.document, 'visibilityState', { value: 'visible', configurable: true });
    await page.window.autoRefresh();
    assert.deepEqual(titles(page), ['Alpha card', 'Beta card', 'Added elsewhere'], 'repainted once free');
    page.close();
  });
}
