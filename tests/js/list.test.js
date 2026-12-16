// AI-assisted tools generated or optimized code for behaviour tests of the Perkan list page; human developers reviewed, tested, and validated it for security and reproducibility.
const test = require('node:test');
const assert = require('node:assert/strict');
const { openPage, sampleData } = require('./harness');

const open = (url = '/list', data = sampleData()) => openPage('list', url, data);
const titles = (page) => [...page.document.querySelectorAll('.list-cell-title .list-cell-content')].map((e) => e.textContent.replace(/^(📅 |⚠ )+/, ''));   // the meeting badge is not part of the title
const pill = (page, name) => page.document.querySelector(`.project-filter-pill[data-project="${name}"]`);

test('project filter: ?project= is read on load, marks that pill and filters the cards', async () => {
  const page = await open('/list?project=Alpha&keep=1');
  assert.equal(page.run('listActiveProjectFilter'), 'Alpha');
  assert.equal(pill(page, 'Alpha').getAttribute('aria-pressed'), 'true');
  assert.equal(pill(page, 'Beta').getAttribute('aria-pressed'), 'false');
  assert.deepEqual(titles(page), ['Alpha card']);
  page.close();
});

test('project filter: picking and un-picking a pill writes and removes ?project=, keeping other parameters', async () => {
  const page = await open('/list?keep=1');
  const historyLength = page.window.history.length;
  pill(page, 'Beta').click();
  await page.settle();
  assert.equal(page.window.location.search, '?keep=1&project=Beta');
  assert.equal(page.run('listActiveProjectFilter'), 'Beta');
  assert.deepEqual(titles(page), ['Beta card']);
  pill(page, 'Beta').click();
  await page.settle();
  assert.equal(page.window.location.search, '?keep=1');
  assert.equal(page.run('listActiveProjectFilter'), null);
  assert.deepEqual(titles(page), ['Alpha card', 'Beta card']);
  assert.equal(page.window.history.length, historyLength, 'replaceState: Back is not flooded');
  page.close();
});

test('project filter: a project that has no cards here is dropped from state and from the URL', async () => {
  const page = await open('/list?project=Nobody&keep=1');
  assert.equal(page.run('listActiveProjectFilter'), null);
  assert.equal(page.window.location.search, '?keep=1');
  assert.deepEqual(titles(page), ['Alpha card', 'Beta card']);
  page.close();
});

test('autoRepaint repaints when the data changed elsewhere, and keeps the scroll position', async () => {
  const page = await open();
  assert.deepEqual(titles(page), ['Alpha card', 'Beta card']);
  page.data.cards.push({ id: 'c3', title: 'Added elsewhere', column: 'todo', project: 'Alpha', sprint: 's1' });
  page.window.scrollX = 3; page.window.scrollY = 40;
  await page.window.autoRepaint();
  assert.deepEqual(titles(page), ['Alpha card', 'Beta card', 'Added elsewhere']);
  assert.deepEqual(page.scrolledTo, [3, 40]);
  page.close();
});

test('autoRepaint leaves the page alone when nothing changed', async () => {
  const page = await open();
  const card = page.document.querySelector('.list-cell-title');
  await page.window.autoRepaint();
  assert.equal(page.document.querySelector('.list-cell-title'), card, 'same row: not repainted');
  assert.equal(page.scrolledTo, undefined);
  page.close();
});

// Each of these is a reason not to touch the page, however much the data changed.
const modal = (cls) => (page) => { const m = page.document.createElement('div'); m.className = cls; page.document.body.appendChild(m); };
const busy = {
  'the card edit modal is shown': modal('modal'),
  'the split modal is shown': modal('split-modal'),
  'a project picker dropdown is open': modal('project-picker-dropdown'),
  'a card is being dragged': (page) => page.run("listDraggedCardId = 'c1'"),
  'a form field has focus': (page) => { const i = page.document.createElement('input'); page.document.body.appendChild(i); i.focus(); },
  'the tab is hidden': (page) => Object.defineProperty(page.document, 'visibilityState', { value: 'hidden', configurable: true }),
};
for (const [why, makeBusy] of Object.entries(busy)) {
  test(`autoRepaint does not repaint while ${why}, and catches up afterwards`, async () => {
    const page = await open();
    makeBusy(page);
    page.data.cards.push({ id: 'c3', title: 'Added elsewhere', column: 'todo', project: 'Alpha', sprint: 's1' });
    await page.window.autoRepaint();
    assert.deepEqual(titles(page), ['Alpha card', 'Beta card'], 'not repainted while busy');
    page.run('listDraggedCardId = null');
    page.document.querySelectorAll('.modal, .split-modal, .project-picker-dropdown, input').forEach((m) => m.remove());
    Object.defineProperty(page.document, 'visibilityState', { value: 'visible', configurable: true });
    await page.window.autoRepaint();
    assert.deepEqual(titles(page), ['Alpha card', 'Beta card', 'Added elsewhere'], 'repainted once free');
    page.close();
  });
}

test('a meeting card shows the calendar badge before its title, like the board; a regular card does not', async () => {
  const data = sampleData();
  data.cards[0].meeting = true;
  const page = await open('/list', data);
  const cells = [...page.document.querySelectorAll('.list-cell-title .list-cell-content')];
  assert.equal(cells[0].querySelector('.card-meeting').textContent, '📅');
  assert.ok(cells[0].textContent.trim().endsWith('Alpha card'));
  assert.equal(cells[1].querySelector('.card-meeting'), null);
  page.close();
});

test('an outlier card shows the warning badge before its title; other cards do not', async () => {
  const data = sampleData();
  data.cards[0].outlier = true;
  const page = await open('/list', data);
  const cells = [...page.document.querySelectorAll('.list-cell-title .list-cell-content')];
  assert.equal(cells[0].querySelector('.card-outlier').getAttribute('aria-label'), 'Outlier');
  assert.equal(cells[1].querySelector('.card-outlier'), null);
  page.close();
});
