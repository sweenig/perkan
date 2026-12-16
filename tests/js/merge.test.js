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

test('board: the actions dialog has "Merge into…", and its search is limited to the card\'s column', async () => {
  const page = await openPage('board', '/', sampleData());
  const modal = page.document.getElementById('cardActionsModal');
  const btn = page.document.getElementById('cardActionMerge');
  assert.ok(btn, 'the dialog has a merge button');
  await page.run("openCardActions(latestBoard.columns[0].cards[0])");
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
  const rows = [...panel.querySelectorAll('.card-page-merge-result')];
  assert.equal(rows.length, 1);
  assert.equal(panel.querySelector('button.card-page-save').disabled, true, 'Merge waits for a pick');
  rows[0].click();
  assert.equal(panel.querySelector('button.card-page-save').disabled, false, 'clicking a result enables Merge');
  assert.ok(panel.querySelector('.card-page-merge-result.selected'));
  page.close();
});

test('board: opening the actions of another card rebuilds the panel for it', async () => {
  const page = await openPage('board', '/', sampleData());
  await page.run("openCardActions(latestBoard.columns[0].cards[0])");
  page.document.getElementById('cardActionMerge').click();
  await page.run("openCardActions(latestBoard.columns[0].cards[1])");
  assert.equal(page.document.querySelectorAll('#cardActionsModal .card-page-merge-panel').length, 0);
  page.close();
});

test('a new card page has no merge button', async () => {
  const page = await openPage('cardnew', '/card/new', sampleData());
  assert.equal(page.document.querySelector('.card-page-merge'), null);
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

test('merge search: five results show first, "Show more results" reveals the rest', async () => {
  const data = sampleData();
  const base = data.cards[0];
  // twelve more cards in the first card's column; /api/cards answers with all of them
  data.cards = data.cards.concat(Array.from({ length: 12 }, (_, i) => ({ ...base, id: 'x' + i + '-0000000', title: 'Match ' + i })));
  const page = await openPage('board', '/', data);
  await page.run("openCardActions(latestBoard.columns[0].cards[0])");
  page.document.getElementById('cardActionMerge').click();
  const panel = page.document.querySelector('#cardActionsModal .card-page-merge-panel');
  await type(page, panel.querySelector('input[type=search]'), 'match');
  assert.equal(panel.querySelectorAll('.card-page-merge-result').length, 5);
  const more = panel.querySelector('.card-page-merge-more');
  assert.match(more.textContent, /8 more/);
  more.click();
  assert.equal(panel.querySelectorAll('.card-page-merge-result').length, 10);
  panel.querySelector('.card-page-merge-more').click();
  assert.equal(panel.querySelectorAll('.card-page-merge-result').length, 13);   // the 12 plus the sample's other card; the source is left out
  assert.equal(panel.querySelector('.card-page-merge-more'), null);
  page.close();
});
