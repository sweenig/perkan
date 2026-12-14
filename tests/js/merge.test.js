// AI-assisted tools generated or optimized code for behaviour tests of the Perkan "Merge into…" panel; human developers reviewed, tested, and validated it for security and reproducibility.
const test = require('node:test');
const assert = require('node:assert/strict');
const { openPage, sampleData } = require('./harness');

const searchUrls = (page) => page.urls.filter((u) => u.startsWith('/api/cards') && u.includes('query='));
const type = (page, input, text) => {
  input.value = text;
  input.dispatchEvent(new page.window.Event('input', { bubbles: true }));
  return new Promise((r) => setTimeout(r, 400));   // the search waits 250 ms after typing
};

test('board: the edit-card menu has "Merge into…", and its search is limited to the card\'s column', async () => {
  const page = await openPage('board', '/', sampleData());
  const modal = page.document.getElementById('cardEditModal');
  const btn = page.document.getElementById('editCardMergeBtn');
  assert.ok(btn, 'the menu has a merge button');
  await page.run("openCardEditModal(latestBoard.columns[0].cards[0])");
  assert.equal(btn.style.display, 'inline-block');
  assert.equal(modal.dataset.column, 'todo');
  assert.equal(modal.querySelector('.card-page-merge-panel'), null, 'the panel is built on first use');
  btn.click();
  const panel = modal.querySelector('.card-page-merge-panel');
  assert.ok(panel && !panel.hidden, 'clicking opens the panel');
  await type(page, panel.querySelector('input[type=search]'), 'card');
  const urls = searchUrls(page);
  assert.equal(urls.length, 1);
  assert.match(urls[0], /[?&]column=todo(&|$)/);
  // the source card itself is never offered
  assert.deepEqual([...panel.querySelectorAll('option')].map((o) => o.value), ['c2']);
  page.close();
});

test('board: opening another card rebuilds the panel for it', async () => {
  const page = await openPage('board', '/', sampleData());
  await page.run("openCardEditModal(latestBoard.columns[0].cards[0])");
  page.document.getElementById('editCardMergeBtn').click();
  await page.run("openCardEditModal(latestBoard.columns[0].cards[1])");
  assert.equal(page.document.querySelectorAll('#cardEditModal .card-page-merge-panel').length, 0);
  page.close();
});

test('board: a new card has no merge button', async () => {
  const page = await openPage('board', '/', sampleData());
  await page.run("openCardEditModal({ title: '' }, true)");
  assert.equal(page.document.getElementById('editCardMergeBtn').style.display, 'none');
  page.close();
});

test('card page: the merge search is limited to the card\'s column', async () => {
  const page = await openPage('card', '/card/c1', sampleData(), {
    routes: {
      '/api/card/c1': () => ({ id: 'c1', title: 'A card', description: '', column: 'todo', project: 'Alpha', tags: [], links: [] }),
      '/api/card/c1/history': () => ({ id: 'c1', column: 'todo', created_at: '2026-12-01T10:00:00Z', started_at: null, completed_at: null,
                                       column_since: null, history: [], notes: [], time_in_columns: {},
                                       estimates: { original_estimate: null, final_estimate: null, estimate: null, work_minutes: 0, original_error: null, final_error: null } }),
    },
  });
  page.document.querySelector('.card-page-merge').click();
  await type(page, page.document.querySelector('.card-page-merge-panel input[type=search]'), 'card');
  assert.match(searchUrls(page)[0], /[?&]column=todo(&|$)/);
  page.close();
});
