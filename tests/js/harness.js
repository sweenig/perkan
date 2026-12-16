// AI-assisted tools generated or optimized code for behaviour tests of the Perkan page scripts; human developers reviewed, tested, and validated it for security and reproducibility.
// Loads a real template with the real static scripts into jsdom, with fetch stubbed, so tests drive the page.
const fs = require('fs');
const path = require('path');
const assert = require('node:assert/strict');
const { after } = require('node:test');
const { JSDOM, VirtualConsole } = require('jsdom');

const ROOT = path.join(__dirname, '..', '..');
const read = (p) => fs.readFileSync(path.join(ROOT, p), 'utf8');

// The page as Flask renders it (tests/js/render_pages.py writes PERKAN_PAGES/<name>.html), with each
// <script src="/static/x.js"> replaced by the file's text so the scripts share one global scope the way they
// do in the browser (top-level const/let stay reachable from window.eval).
function pageHtml(name, skip = []) {
  const dir = process.env.PERKAN_PAGES;
  if (!dir) throw new Error('PERKAN_PAGES is not set: run tests/js/render_pages.py first (see CLAUDE.local.md)');
  return fs.readFileSync(path.join(dir, name + '.html'), 'utf8')
    .replace(/<script src="\/static\/([^"]+)"><\/script>/g, (_, f) => skip.includes(f) ? '' : '<script>' + read('static/' + f).replace(/<\/script/gi, '<\\/script') + '</script>');
}

// data: {sprints, today, columns, cards, projects}; a test may replace fields later (page.data.cards = ...).
// Every page opened is closed when the test file ends, pass or fail, so a failing test cannot leave the page's
// timers running and hang the run.
const openPages = [];
after(() => openPages.forEach((p) => p.close()));

async function openPage(name, url, data, opts = {}) {
  const page = { data, requests: [], urls: [], errors: [] };
  const virtualConsole = new VirtualConsole();
  virtualConsole.on('jsdomError', (e) => page.errors.push(e.detail || e.message));   // uncaught errors in the page's scripts
  virtualConsole.on('error', (...a) => page.errors.push(a.join(' ')));
  const answer = (u) => {
    const p = new URL(u, 'http://perkan.test');
    page.requests.push(p.pathname);
    page.urls.push(p.pathname + p.search);   // with the query string, for tests that check what was asked
    if (p.pathname === '/api/sprints') return { sprints: page.data.sprints, today: page.data.today };
    if (p.pathname === '/api/columns') return { columns: page.data.columns };
    if (p.pathname === '/api/cards') return { cards: page.data.cards };
    if (p.pathname === '/api/projects') return { projects: page.data.projects };
    if (p.pathname === '/api/sprint/active/burnup/summary') return page.data.summary || { sprint: null, points: [], bands: [], total_minutes: 0, total_days: 0 };   // the header thumbnail
    if (p.pathname === '/api/board') return boardOf(page.data);     // the board and list pages
    if (opts.routes && opts.routes[p.pathname]) return opts.routes[p.pathname](p, page.data);   // a page's own endpoints
    throw new Error('unexpected request ' + u);
  };
  const dom = new JSDOM(pageHtml(name, opts.skipScripts), {
    url: 'http://perkan.test' + url,
    runScripts: 'dangerously',
    pretendToBeVisual: true,
    virtualConsole,
    beforeParse(w) {
      Object.entries(opts.localStorage || {}).forEach(([k, v]) => w.localStorage.setItem(k, v));   // choices saved by an earlier visit
      w.fetch = async (u) => { const body = JSON.parse(JSON.stringify(answer(u))); return { ok: true, status: 200, json: async () => body }; };
      if (opts.window) opts.window(w);                         // stand-ins for browser features jsdom lacks (a chart library)
      w.scrollTo = (x, y) => { page.scrolledTo = [x, y]; };   // not implemented by jsdom
    },
  });
  page.dom = dom;
  page.window = dom.window;
  page.document = dom.window.document;
  page.run = (code) => dom.window.eval(code);          // read page globals: page.run('state.project')
  page.settle = () => new Promise((r) => setTimeout(r, 20));
  page.close = () => dom.window.close();                // stops the page's setInterval timers
  openPages.push(page);
  await page.settle();                                  // the page's own load() finishes
  assert.deepEqual(page.errors, [], 'the page threw while loading');
  return page;
}

// /api/board's shape from the sample data: columns carry their cards; active_sprint is the active sprint's id.
function boardOf(d) {
  const active = d.sprints.find((s) => s.state === 'active');
  return { columns: d.columns.map((c) => ({ ...c, cards: d.cards.filter((k) => k.column === c.id) })),
           projects: d.projects, active_sprint: active ? active.id : null };
}

const sampleData = () => ({
  today: '2026-12-02',
  sprints: [{ id: 's1', name: 'Active one', state: 'active', start_date: '2026-11-30', end_date: '2026-12-04' }],
  columns: [{ id: 'todo', title: 'To Do', color: '#1f77b4', hidden: false, is_done: false },
            { id: 'done', title: 'Done', color: '#2ca02c', hidden: false, is_done: true }],
  projects: [{ name: 'Alpha', color: '#ff0000' }, { name: 'Beta', color: '#00aa00' }],
  cards: [{ id: 'c1', title: 'Alpha card', column: 'todo', project: 'Alpha', sprint: 's1' },
          { id: 'c2', title: 'Beta card', column: 'todo', project: 'Beta', sprint: 's1' }],
});

module.exports = { openPage, sampleData };
