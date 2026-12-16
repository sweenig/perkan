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

// ---- /card/new: the blank card page that replaces the board's New Task dialog

// Every non-GET request the page sends (method, url, body); they answer with `answer[method]` or a stub card.
function recordWrites(page, answer = {}) {
  const writes = [];
  const real = page.window.fetch;
  page.window.fetch = async (u, init) => {
    if (init && init.method && init.method !== 'GET') {
      writes.push({ method: init.method, url: u, body: init.body ? JSON.parse(init.body) : undefined });
      return { ok: true, status: 200, json: async () => answer[init.method] || { id: 'new1' } };
    }
    return real(u, init);
  };
  return writes;
}

const openNew = (url = '/card/new', data = sampleData()) => openPage('cardnew', url, data);
const val = (page, id) => page.document.getElementById(id);

test('new card page: a blank form with Create and Cancel, and no notes, history or card actions', async () => {
  const page = await openNew();
  const doc = page.document;
  assert.equal(doc.title, 'New card - Personal Kanban');
  assert.equal(doc.querySelector('.card-page-save').textContent, 'Create');
  assert.ok(doc.querySelector('.card-page-cancel'));
  for (const cls of ['.card-page-notes', '.card-page-history', '.card-page-split', '.card-page-duplicate',
                     '.card-page-merge', '.card-page-delete']) assert.equal(doc.querySelector(cls), null, cls);
  assert.ok(val(page, 'cpCloseAfter'), 'Close after is on the new card page');
  assert.equal(doc.querySelector('.card-page-title').value, '');
  page.close();
});

test('new card page: ?column= and ?project= pre-fill the column and the project', async () => {
  const page = await openNew('/card/new?column=done&project=Beta');
  assert.equal(val(page, 'cpColumn').value, 'done');
  assert.equal(val(page, 'cpProject').value, 'Beta');
  const blank = await openNew('/card/new?column=nope');
  assert.equal(val(blank, 'cpColumn').value, 'todo', 'an unknown column falls back to the first');
  page.close();
  blank.close();
});

test('new card page: "Started minutes ago" shows only for a column that counts as work', async () => {
  const data = sampleData();
  data.columns.push({ id: 'doing', title: 'Doing', color: '#ff00ae', hidden: false, is_done: false, counts_as_work: true });
  const page = await openNew('/card/new', data);
  const field = val(page, 'cpStartedAgo').parentElement;
  assert.equal(field.style.display, 'none');
  const sel = val(page, 'cpColumn');
  sel.value = 'doing';
  sel.dispatchEvent(new page.window.Event('change'));
  assert.equal(field.style.display, '');
  page.close();
});

test('new card page: Create without a title posts nothing', async () => {
  const page = await openNew();
  const writes = recordWrites(page);
  page.document.querySelector('.card-page-save').click();
  await page.settle();
  assert.deepEqual(writes, []);
  assert.match(page.document.querySelector('.card-page-msg').textContent, /title is required/);
  page.close();
});

test('new card page: Create posts the form to /api/card; the sprint is left to the server unless chosen', async () => {
  const data = sampleData();
  data.columns.push({ id: 'doing', title: 'Doing', color: '#ff00ae', hidden: false, is_done: false, counts_as_work: true });
  const page = await openNew('/card/new?column=doing', data);
  const doc = page.document;
  doc.querySelector('.card-page-title').value = 'Brand new';
  val(page, 'cpDesc').value = 'Body';
  val(page, 'cpProject').value = 'Alpha';
  val(page, 'cpAssignee').value = 'Sam';
  val(page, 'cpTags').value = 'a, b';
  val(page, 'cpOriginalEstimate').value = '30';
  val(page, 'cpStartedAgo').value = '15';
  val(page, 'cpCloseAfter').value = '45';
  doc.querySelector('.card-page-meeting input').checked = true;
  const writes = recordWrites(page, { POST: { id: 'new9' } });
  doc.querySelector('.card-page-save').click();
  await page.settle();
  assert.equal(writes.length, 1);
  assert.deepEqual([writes[0].method, writes[0].url], ['POST', '/api/card']);
  assert.deepEqual(writes[0].body, { title: 'Brand new', description: 'Body', project: 'Alpha', assignee: 'Sam', tags: ['a', 'b'],
                                     links: [], column: 'doing', meeting: true, original_estimate: 30, close_after_minutes: 45, started_ago_minutes: 15 });
  page.close();
  const chosen = await openNew();
  chosen.document.querySelector('.card-page-title').value = 'With sprint';
  val(chosen, 'cpSprint').value = 's1';
  const more = recordWrites(chosen);
  chosen.document.querySelector('.card-page-save').click();
  await chosen.settle();
  assert.equal(more[0].body.sprint, 's1');
  chosen.close();
});

test('the history pane shows the time in each column and the time spent on work', async () => {
  const page = await openPage('card', '/card/c1', sampleData(), {
    routes: {
      '/api/card/c1': () => ({ id: 'c1', title: 'A card', description: '', column: 'todo', project: 'Alpha', tags: [], links: [] }),
      '/api/card/c1/history': () => ({ id: 'c1', column: 'todo', created_at: '2026-12-01T10:00:00Z', started_at: null, completed_at: null,
        column_since: null, history: [], notes: [], estimates: null,
        time_in_columns: { known: true, work_minutes: 268, columns: [
          { id: 'todo', title: 'To Do', minutes: 1500, stays: 1, counts_as_work: false },
          { id: 'doing', title: 'Doing', minutes: 268, stays: 2, counts_as_work: true }] } }),
    },
  });
  const rows = [...page.document.querySelectorAll('#cpTimes li')].map((li) => li.textContent);
  assert.deepEqual(rows, ['To Do 1 d 1 h', 'Doing (work) 4 h 28 m (2 stays)']);
  assert.match(page.document.getElementById('cpTimes').textContent, /Time spent on work: 4 h 28 m/);
  page.close();
});
