// AI-assisted tools generated or optimized code for the Perkan header flyout menu; human developers reviewed, tested, and validated it for security and reproducibility.
// The header flyout: opens on hover, or on click/Enter for touch and keyboard; closes on Escape or a click outside.
// Loaded before the page scripts, which use setMenuToggle/syncTruncateMenu to label their toggle items.
(function () {
  const menu = document.getElementById('mainMenu');
  const btn = document.getElementById('menuBtn');
  if (!menu || !btn) return;
  const setOpen = (open) => {
    menu.classList.toggle('open', open);
    btn.setAttribute('aria-expanded', open ? 'true' : 'false');
  };
  btn.addEventListener('click', () => setOpen(!menu.classList.contains('open')));
  document.addEventListener('click', (e) => { if (!menu.contains(e.target)) setOpen(false); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') { setOpen(false); btn.blur(); } });
})();

// A menu toggle shows what a click does ("Hide meeting cards"); its purple fill and aria-pressed show it is currently on.
function setMenuToggle(btn, on, noun, labels) {
  if (!btn) return;
  const label = labels ? (on ? labels.on : labels.off) : (on ? 'Hide ' : 'Show ') + noun;
  const state = labels ? label : (on ? 'Showing ' : 'Hiding ') + noun + '. Click to ' + (on ? 'hide' : 'show') + ' them.';
  const text = btn.querySelector('.mi-text');
  if (text) text.textContent = label;
  btn.classList.toggle('active', on);
  btn.setAttribute('aria-pressed', on ? 'true' : 'false');
  btn.title = state;
  btn.setAttribute('aria-label', label);
}

// Truncating is on (purple) while cards are cut short; the click then shows them in full.
function syncTruncateMenu(on) {
  const btn = document.getElementById('truncateBtn');
  if (!btn) return;
  const label = on ? 'Show full cards' : 'Truncate cards';
  const text = btn.querySelector('.mi-text');
  if (text) text.textContent = label;
  btn.classList.toggle('active', on);
  btn.setAttribute('aria-pressed', on ? 'true' : 'false');
  btn.title = on ? 'Cards are truncated. Click to show them in full.' : 'Cards are shown in full. Click to truncate them.';
  btn.setAttribute('aria-label', label);
}
