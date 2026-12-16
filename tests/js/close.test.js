// AI-assisted tools generated or optimized code for behaviour tests of the scheduled-close controls on the Perkan board and card page; human developers reviewed, tested, and validated it for security and reproducibility.
const test = require('node:test');
const assert = require('node:assert/strict');
const { openPage, sampleData } = require('./harness');

const CLOSE_AT = '2026-12-15T14:30:00Z';

function dataWithClose() {
  const d = sampleData();
  d.cards[0].close_at = CLOSE_AT;
  return d;
}

// Records every PUT the page sends, with its parsed body.
function recordPuts(page) {
  const puts = [];
  const real = page.window.fetch;
  page.window.fetch = async (u, init) => {
    if (init && init.method === 'PUT') { puts.push({ url: u, body: JSON.parse(init.body) }); return { ok: true, status: 200, json: async () => ({}) }; }
    return real(u, init);
  };
  return puts;
}

test('board: a card with a scheduled close shows when it closes, others show nothing', async () => {
  const page = await openPage('board', '/', dataWithClose());
  const marks = [...page.document.querySelectorAll('.card')].map((c) => (c.querySelector('.card-closes') || {}).textContent || null);
  assert.match(marks[0], /^⏲ closes 2026-12-15 \d\d:\d\d$/);
  assert.equal(marks[1], null);
  page.close();
});

test('edit dialog: shows the pending close with a Cancel, and Save sends close_at null after Cancel', async () => {
  const page = await openPage('board', '/', dataWithClose());
  await page.run("openCardEditModal(latestBoard.columns[0].cards[0])");
  const doc = page.document;
  assert.equal(doc.getElementById('editCardCloseHint').style.display, '');
  assert.match(doc.getElementById('editCardCloseAt').textContent, /^Closes automatically at 2026-12-15 \d\d:\d\d\.$/);
  const puts = recordPuts(page);
  doc.getElementById('editCardCloseCancel').click();
  doc.getElementById('editCardSaveBtn').click();
  await page.settle();
  assert.equal(puts.length, 1);
  assert.equal(puts[0].body.close_at, null);
  assert.equal('close_after_minutes' in puts[0].body, false);
  page.close();
});

test('edit dialog: minutes typed in "Close after" are sent as close_after_minutes; untouched sends nothing', async () => {
  const page = await openPage('board', '/', sampleData());
  await page.run("openCardEditModal(latestBoard.columns[0].cards[0])");
  const doc = page.document;
  assert.equal(doc.getElementById('editCardCloseHint').style.display, 'none');
  let puts = recordPuts(page);
  doc.getElementById('editCardSaveBtn').click();
  await page.settle();
  assert.equal('close_after_minutes' in puts[0].body || 'close_at' in puts[0].body, false);
  await page.run("openCardEditModal(latestBoard.columns[0].cards[0])");
  doc.getElementById('editCardCloseAfter').value = '45';
  puts = recordPuts(page);
  doc.getElementById('editCardSaveBtn').click();
  await page.settle();
  assert.equal(puts[0].body.close_after_minutes, 45);
  page.close();
});

test('card page: shows the pending close and Cancel sends close_at null', async () => {
  const routes = {
    '/api/card/c1': () => ({ id: 'c1', title: 'A card', description: '', column: 'todo', project: 'Alpha', tags: [], links: [], close_at: CLOSE_AT }),
    '/api/card/c1/history': () => ({ id: 'c1', column: 'todo', created_at: '2026-12-01T10:00:00Z', started_at: null, completed_at: null,
                                     column_since: null, history: [], notes: [], time_in_columns: {}, estimates: null }),
  };
  const page = await openPage('card', '/card/c1', sampleData(), { routes });
  const doc = page.document;
  assert.match(doc.getElementById('cpCloseAt').textContent, /^Closes automatically at /);
  const puts = recordPuts(page);
  doc.getElementById('cpCloseCancel').click();
  doc.querySelector('.card-page-save').click();
  await page.settle();
  assert.equal(puts[0].body.close_at, null);
  page.close();
});

// ---- the card page now covers what the dialog does: Split, Duplicate, Delete; and the Split dialog is shared

const cardRoutes = () => ({
  '/api/card/c1': () => ({ id: 'c1', title: 'A card', description: 'Body', column: 'todo', project: 'Alpha', assignee: 'Sam', tags: ['x'],
                           links: [{ text: 'Doc', url: 'https://example.com/d' }], original_estimate: 30 }),
  '/api/card/c1/history': () => ({ id: 'c1', column: 'todo', created_at: '2026-12-01T10:00:00Z', started_at: null, completed_at: null,
                                   column_since: null, history: [], notes: [], time_in_columns: {}, estimates: null }),
});

// Every non-GET request the page sends (method, url, body); POST and DELETE answer with a stub card.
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

test('card page: Delete asks first, deletes and leaves for the board', async () => {
  const page = await openPage('card', '/card/c1', sampleData(), { routes: cardRoutes() });
  const writes = recordWrites(page);
  let asked = 0;
  page.window.confirm = () => { asked++; return false; };
  page.document.querySelector('.card-page-delete').click();
  await page.settle();
  assert.equal(asked, 1);
  assert.deepEqual(writes, [], 'declining the confirm deletes nothing');
  page.window.confirm = () => true;
  page.document.querySelector('.card-page-delete').click();
  await page.settle();
  assert.deepEqual(writes.map((w) => [w.method, w.url]), [['DELETE', '/api/card/c1']]);
  page.close();
});

test('card page: Duplicate creates a copy in the same column from the form values', async () => {
  const page = await openPage('card', '/card/c1', sampleData(), { routes: cardRoutes() });
  const writes = recordWrites(page);
  page.document.querySelector('.card-page-duplicate').click();
  await page.settle();
  assert.equal(writes.length, 1);
  assert.equal(writes[0].method, 'POST');
  assert.equal(writes[0].url, '/api/card');
  assert.deepEqual({ title: writes[0].body.title, column: writes[0].body.column, project: writes[0].body.project,
                     assignee: writes[0].body.assignee, tags: writes[0].body.tags, description: writes[0].body.description },
                   { title: 'A card', column: 'todo', project: 'Alpha', assignee: 'Sam', tags: ['x'], description: 'Body' });
  assert.deepEqual(writes[0].body.links, [{ text: 'Doc', url: 'https://example.com/d' }]);
  page.close();
});

test('card page: Split opens the shared dialog; Save Both updates the original and creates the new card', async () => {
  const page = await openPage('card', '/card/c1', sampleData(), { routes: cardRoutes() });
  const writes = recordWrites(page);
  page.document.querySelector('.card-page-split').click();
  const modal = page.document.getElementById('splitTaskModal');
  assert.ok(modal, 'the split dialog is open');
  const titles = [...modal.querySelectorAll('.split-pane input:not(.link-text):not(.link-url):not(.modal-input)')].map((i) => i.value);
  assert.deepEqual(titles, ['A card', 'A card']);
  const right = modal.querySelectorAll('.split-pane')[1];
  right.querySelector('input').value = 'Second half';
  page.document.getElementById('splitTaskSaveBtn').click();
  await page.settle();
  assert.deepEqual(writes.map((w) => [w.method, w.url]), [['PUT', '/api/card/c1'], ['POST', '/api/card']]);
  assert.equal(writes[0].body.title, 'A card');
  assert.equal(writes[1].body.title, 'Second half');
  assert.equal(writes[1].body.column, 'todo');
  assert.equal(page.document.getElementById('splitTaskModal'), null, 'the dialog closes when done');
  page.close();
});

test('board: the edit dialog Split opens the same shared dialog, and Cancel closes it', async () => {
  const page = await openPage('board', '/', sampleData());
  await page.run("openCardEditModal(latestBoard.columns[0].cards[0])");
  page.document.getElementById('editCardSplitBtn').click();
  await page.settle();
  assert.ok(page.document.getElementById('splitTaskModal'));
  assert.equal(page.document.getElementById('cardEditModal').classList.contains('hidden'), true);
  page.document.getElementById('splitTaskCancelBtn').click();
  assert.equal(page.document.getElementById('splitTaskModal'), null);
  page.close();
});

test('saveBody: only changed estimates and an asked-for close are sent; a locked original never is', () => {
  return openPage('board', '/', sampleData()).then((p) => {
    const body = (v) => p.run('PerkanCard.saveBody(' + JSON.stringify(Object.assign({
      title: 't', description: '', project: '', assignee: '', tags: ' a , ,b ', meeting: false, links: [],
      original: '30', originalInitial: '30', originalLocked: false, final: '', finalInitial: '', closeAfter: '', cancelClose: false,
    }, v)) + ')');
    const plain = body({});
    assert.deepEqual([...plain.tags], ['a', 'b']);
    assert.equal('original_estimate' in plain || 'final_estimate' in plain || 'close_after_minutes' in plain || 'close_at' in plain, false);
    assert.equal(body({ original: '45' }).original_estimate, 45);
    assert.equal(body({ original: '45', originalLocked: true }).original_estimate, undefined);
    assert.equal(body({ original: '' }).original_estimate, null);
    assert.equal(body({ final: '20' }).final_estimate, 20);
    assert.equal(body({ closeAfter: '15' }).close_after_minutes, 15);
    assert.equal(body({ cancelClose: true }).close_at, null);
    assert.equal(body({ closeAfter: '15', cancelClose: true }).close_after_minutes, 15);
    assert.equal('outlier' in plain, false);                                  // an untouched flag is not sent
    assert.equal(body({ outlier: true, outlierInitial: false }).outlier, true);
    assert.equal(body({ outlier: false, outlierInitial: true }).outlier, false);
    assert.equal('outlier' in body({ outlier: true, outlierInitial: true }), false);
    p.close();
  });
});
