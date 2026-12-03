// AI-assisted tools generated or optimized code for behaviour tests of the Perkan page navigation button; human developers reviewed, tested, and validated it for security and reproducibility.
const test = require('node:test');
const assert = require('node:assert/strict');
const { openPage, sampleData } = require('./harness');

const open = (name, url) => openPage(name, url, sampleData());
const $ = (page, sel) => page.document.querySelector(sel);

// Other pages' labels are checked in tests/test_api.py.
test('nav button: collapsed it shows the current page, the flyout lists all five with the current one highlighted', async () => {
  for (const [name, url, label] of [['sprints', '/sprints', 'Sprints']]) {
    const page = await open(name, url);
    assert.equal($(page, '#navBtn .nav-current').textContent, label);
    const items = [...page.document.querySelectorAll('#navFlyout a')];
    assert.deepEqual(items.map((a) => a.querySelector('.mi-text').textContent), ['Board', 'List', 'Sprints', 'Burn-up', 'Projects']);
    assert.deepEqual(items.filter((a) => a.classList.contains('active')).map((a) => a.querySelector('.mi-text').textContent), [label]);
    assert.equal($(page, '#navFlyout a.active').getAttribute('aria-current'), 'page');
    page.close();
  }
});

test('nav button: click opens, Escape and an outside click close, and the two menus do not stay open together', async () => {
  const page = await open('sprints', '/sprints');
  const nav = $(page, '#navMenu'), main = $(page, '#mainMenu');
  $(page, '#navBtn').click();
  assert.ok(nav.classList.contains('open'));
  assert.equal($(page, '#navBtn').getAttribute('aria-expanded'), 'true');
  $(page, '#menuBtn').click();
  assert.ok(main.classList.contains('open'));
  assert.ok(!nav.classList.contains('open'));
  $(page, '#navBtn').click();
  page.document.dispatchEvent(new page.window.KeyboardEvent('keydown', { key: 'Escape' }));
  assert.ok(!nav.classList.contains('open') && !main.classList.contains('open'));
  $(page, '#navBtn').click();
  page.document.body.click();
  assert.ok(!nav.classList.contains('open'));
  assert.equal($(page, '#navBtn').getAttribute('aria-expanded'), 'false');
  page.close();
});
