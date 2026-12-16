// AI-assisted tools generated or optimized code for behaviour tests of the Perkan sprints page; human developers reviewed, tested, and validated it for security and reproducibility.
const test = require('node:test');
const assert = require('node:assert/strict');
const { openPage, sampleData } = require('./harness');

const open = (url = '/sprints', data = sampleData()) => openPage('sprints', url, data);
const titles = (page) => [...page.document.querySelectorAll('.sp-card-title')].map((e) => e.textContent.replace(/^📅 /, ''));   // the meeting badge is not part of the title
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

// ---- header switches
const sw = (page, id) => page.document.getElementById(id);
const labelOf = (page, id) => sw(page, id).querySelector('.mi-text').textContent;
const withMeeting = () => {
  const d = sampleData();
  d.cards.push({ id: 'm1', title: 'Standup', column: 'todo', project: 'Alpha', sprint: 's1', meeting: true });
  return d;
};

test('switches: labels are fixed and the state shows in aria-checked and the on class, not in the row fill', async () => {
  const page = await open('/sprints', withMeeting());
  assert.deepEqual(['showClosedBtn', 'showDoneBtn', 'showMeetingsBtn', 'showRegularBtn'].map((id) => labelOf(page, id)),
    ['Closed sprints', 'Done cards', 'Meeting cards', 'Non-Meeting cards']);
  assert.equal(sw(page, 'showMeetingsBtn').getAttribute('aria-checked'), 'true');
  assert.equal(sw(page, 'showClosedBtn').getAttribute('aria-checked'), 'false');
  assert.ok(sw(page, 'showMeetingsBtn').classList.contains('on'));
  assert.ok(!sw(page, 'showMeetingsBtn').classList.contains('active'), 'no purple row fill');
  assert.ok(sw(page, 'showMeetingsBtn').querySelector('.mi-track'));
  page.close();
});

test('switches: Meeting cards off hides meeting cards and on shows them again; the label stays', async () => {
  const page = await open('/sprints', withMeeting());
  assert.ok(titles(page).includes('Standup'));
  sw(page, 'showMeetingsBtn').click();
  assert.ok(!titles(page).includes('Standup'), 'off = hidden');
  assert.ok(titles(page).includes('Alpha card'), 'other cards stay');
  assert.equal(sw(page, 'showMeetingsBtn').getAttribute('aria-checked'), 'false');
  assert.equal(labelOf(page, 'showMeetingsBtn'), 'Meeting cards');
  assert.equal(page.window.localStorage.getItem('sprintsShowMeetings'), 'false');
  sw(page, 'showMeetingsBtn').click();
  assert.ok(titles(page).includes('Standup'), 'on = shown');
  page.close();
});

test('switches: Non-Meeting cards off hides the regular cards', async () => {
  const page = await open('/sprints', withMeeting());
  sw(page, 'showRegularBtn').click();
  assert.deepEqual(titles(page), ['Standup']);
  page.close();
});

test('switches: a saved off choice is applied on load', async () => {
  const page = await openPage('sprints', '/sprints', withMeeting(), { localStorage: { sprintsShowMeetings: 'false' } });
  assert.equal(sw(page, 'showMeetingsBtn').getAttribute('aria-checked'), 'false');
  assert.ok(!titles(page).includes('Standup'));
  page.close();
});

test('a meeting card shows the calendar badge before its title, like the board; a regular card does not', async () => {
  const data = sampleData();
  data.cards[0].meeting = true;
  const page = await open('/sprints', data);
  const cards = [...page.document.querySelectorAll('.sp-card-title')];
  assert.equal(cards[0].querySelector('.card-meeting').textContent, '📅');
  assert.ok(cards[0].textContent.trim().endsWith('Alpha card'));
  assert.equal(cards[1].querySelector('.card-meeting'), null);
  page.close();
});

test('an outlier card shows the warning badge in its sprint row; other cards do not', async () => {
  const data = sampleData();
  data.cards[0].outlier = true;
  const page = await open('/sprints', data);
  const rows = [...page.document.querySelectorAll('.sp-card')].filter((li) => ['Alpha card', 'Beta card'].includes(li.querySelector('.sp-card-title').textContent.replace(/^[^A-Za-z]+/, '')));
  assert.equal(rows.length, 2);
  const byTitle = Object.fromEntries(rows.map((li) => [li.querySelector('.sp-card-title').textContent.replace(/^[^A-Za-z]+/, ''), li]));
  assert.equal(byTitle['Alpha card'].querySelector('.sp-card-title .card-outlier').getAttribute('aria-label'), 'Outlier');
  assert.equal(byTitle['Beta card'].querySelector('.card-outlier'), null);
  page.close();
});

test('a card with links shows a link count in its sprint row; hovering it previews the links, and a card without links shows none', async () => {
  const data = sampleData();
  data.cards[0].links = [{ text: 'Ticket', url: 'https://example.test/t' }, { text: 'Doc', url: 'https://example.test/d' }];
  const page = await open('/sprints', data);
  const rowOf = (title) => [...page.document.querySelectorAll('.sp-card')].find((li) => li.querySelector('.sp-card-title').textContent.endsWith(title));
  const badge = rowOf(data.cards[0].title).querySelector('.sp-links');
  assert.equal(badge.textContent, '🔗 2');
  assert.equal(badge.title, '2 links');
  assert.equal(rowOf(data.cards[1].title).querySelector('.sp-links'), null);
  badge.dispatchEvent(new page.window.MouseEvent('mouseenter'));
  const popup = page.document.getElementById('cardLinkPreview');
  assert.ok(!popup.classList.contains('hidden'));
  assert.deepEqual([...popup.querySelectorAll('a')].map((a) => a.textContent), ['Ticket', 'Doc']);
  page.close();
});
