// AI-assisted tools generated or optimized code for behaviour tests of the Perkan board page; human developers reviewed, tested, and validated it for security and reproducibility.
const test = require('node:test');
const assert = require('node:assert/strict');
const { openPage, sampleData } = require('./harness');

const open = (url = '/', data = sampleData()) => openPage('board', url, data);
const titles = (page) => [...page.document.querySelectorAll('.card .card-title')].map((e) => e.textContent);
const pill = (page, name) => page.document.querySelector(`.project-filter-pill[data-project="${name}"]`);

test('project filter: ?project= is read on load, marks that pill and filters the cards', async () => {
  const page = await open('/?project=Alpha&keep=1');
  assert.equal(page.run('activeProjectFilter'), 'Alpha');
  assert.equal(pill(page, 'Alpha').getAttribute('aria-pressed'), 'true');
  assert.equal(pill(page, 'Beta').getAttribute('aria-pressed'), 'false');
  assert.deepEqual(titles(page), ['Alpha card']);
  page.close();
});

test('project filter: picking and un-picking a pill writes and removes ?project=, keeping other parameters', async () => {
  const page = await open('/?keep=1');
  const historyLength = page.window.history.length;
  pill(page, 'Beta').click();
  await page.settle();
  assert.equal(page.window.location.search, '?keep=1&project=Beta');
  assert.equal(page.run('activeProjectFilter'), 'Beta');
  assert.deepEqual(titles(page), ['Beta card']);
  pill(page, 'Beta').click();
  await page.settle();
  assert.equal(page.window.location.search, '?keep=1');
  assert.equal(page.run('activeProjectFilter'), null);
  assert.deepEqual(titles(page), ['Alpha card', 'Beta card']);
  assert.equal(page.window.history.length, historyLength, 'replaceState: Back is not flooded');
  page.close();
});

test('project filter: a project that has no cards here is dropped from state and from the URL', async () => {
  const page = await open('/?project=Nobody&keep=1');
  assert.equal(page.run('activeProjectFilter'), null);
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
  const card = page.document.querySelector('.card');
  await page.window.autoRepaint();
  assert.equal(page.document.querySelector('.card'), card, 'same element: not repainted');
  assert.equal(page.scrolledTo, undefined);
  page.close();
});

// Each of these is a reason not to touch the page, however much the data changed.
const modal = (cls) => (page) => { const m = page.document.createElement('div'); m.className = cls; page.document.body.appendChild(m); };
const busy = {
  'the card edit modal is shown': modal('modal'),
  'the split modal is shown': modal('split-modal'),
  'a project picker dropdown is open': modal('project-picker-dropdown'),
  'a card is being dragged': (page) => page.run("draggedCardId = 'c1'"),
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
    page.run('draggedCardId = null');
    page.document.querySelectorAll('.modal, .split-modal, .project-picker-dropdown, input').forEach((m) => m.remove());
    Object.defineProperty(page.document, 'visibilityState', { value: 'visible', configurable: true });
    await page.window.autoRepaint();
    assert.deepEqual(titles(page), ['Alpha card', 'Beta card', 'Added elsewhere'], 'repainted once free');
    page.close();
  });
}

test('back-dating: a card in a working column has a back-date button that posts the minutes; other columns have none', async () => {
  const page = await open();
  page.data.columns.push({ id: 'doing', title: 'Doing', color: '#ff00ae', hidden: false, is_done: false, counts_as_work: true });
  page.data.cards.push({ id: 'c3', title: 'Under way', column: 'doing', project: 'Alpha', sprint: 's1' });
  await page.window.autoRepaint();
  const buttons = [...page.document.querySelectorAll('.card .card-backdate')];
  assert.equal(buttons.length, 1, 'only the card in the working column');
  assert.equal(buttons[0].closest('.card').dataset.id, 'c3');
  const calls = [];
  const realFetch = page.window.fetch;
  page.window.fetch = async (url, opts) => {
    if (!String(url).includes('/backdate')) return realFetch(url, opts);
    calls.push([url, opts && opts.body]);
    return { ok: true, json: async () => ({}) };
  };
  page.window.prompt = () => '18';
  buttons[0].click();
  await page.settle();
  assert.deepEqual(calls[0], ['/api/card/c3/backdate', '{"minutes":18}']);
  calls.length = 0;
  page.window.prompt = () => null;
  buttons[0].click();
  await page.settle();
  assert.equal(calls.filter((c) => c[0].includes('backdate')).length, 0, 'cancel sends nothing');
  page.close();
});

test('a board card links to its page for editing and has an actions button that opens the actions dialog', async () => {
  const page = await open();
  const card = page.document.querySelector('.card');
  assert.equal(card.querySelector('a.card-open').getAttribute('href'), '/card/c1');
  assert.equal(page.document.getElementById('cardEditModal'), null, 'the board has no field-editing dialog');
  assert.equal(page.document.getElementById('cardActionsModal').classList.contains('hidden'), true);
  card.querySelector('.card-actions').click();
  await page.settle();
  const modal = page.document.getElementById('cardActionsModal');
  assert.equal(modal.classList.contains('hidden'), false);
  assert.equal(page.document.getElementById('cardActionsTitle').textContent, 'Alpha card');
  assert.equal(page.document.getElementById('cardActionOpen').getAttribute('href'), '/card/c1');
  assert.equal(modal.querySelector('input, textarea'), null, 'the dialog holds actions, no fields');
  page.document.getElementById('cardActionClose').click();
  assert.equal(modal.classList.contains('hidden'), true);
  page.close();
});

test('the actions dialog Duplicate creates a copy of the card in its column', async () => {
  const page = await open();
  const posts = [];
  const real = page.window.fetch;
  page.window.fetch = async (u, init) => {
    if (init && init.method === 'POST') { posts.push({ url: u, body: JSON.parse(init.body) }); return { ok: true, status: 201, json: async () => ({ id: 'copy1' }) }; }
    return real(u, init);
  };
  await page.run("openCardActions(latestBoard.columns[0].cards[0])");
  page.document.getElementById('cardActionDuplicate').click();
  await page.settle();
  assert.equal(posts.length, 1);
  assert.equal(posts[0].url, '/api/card');
  assert.deepEqual({ title: posts[0].body.title, column: posts[0].body.column, project: posts[0].body.project },
                   { title: 'Alpha card', column: 'todo', project: 'Alpha' });
  page.close();
});

test('the actions dialog Delete asks first and deletes the card', async () => {
  const page = await open();
  const deletes = [];
  const real = page.window.fetch;
  page.window.fetch = async (u, init) => {
    if (init && init.method === 'DELETE') { deletes.push(u); return { ok: true, status: 200, json: async () => ({}) }; }
    return real(u, init);
  };
  await page.run("openCardActions(latestBoard.columns[0].cards[0])");
  page.window.confirm = () => false;
  page.document.getElementById('cardActionDelete').click();
  await page.settle();
  assert.deepEqual(deletes, []);
  page.window.confirm = () => true;
  page.document.getElementById('cardActionDelete').click();
  await page.settle();
  assert.deepEqual(deletes, ['/api/card/c1']);
  assert.equal(page.document.getElementById('cardActionsModal').classList.contains('hidden'), true);
  page.close();
});

test('an outlier card shows the warning badge in its card head; other cards do not', async () => {
  const data = sampleData();
  data.cards[0].outlier = true;
  const page = await open('/', data);
  const [first, second] = [...page.document.querySelectorAll('.card')];
  assert.equal(first.querySelector('.card-head .card-outlier').getAttribute('aria-label'), 'Outlier');
  assert.equal(second.querySelector('.card-outlier'), null);
  page.close();
});
