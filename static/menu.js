// AI-assisted tools generated or optimized code for the Perkan header flyout menu; human developers reviewed, tested, and validated it for security and reproducibility.
// The header flyout: opens on hover, or on click/Enter for touch and keyboard; closes on Escape or a click outside.
// Loaded before the page scripts, which use setMenuToggle/syncTruncateMenu to set their switch items.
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

// A menu switch keeps its label; the track slides right when on (the thing is shown) and left when off (hidden).
function setMenuToggle(btn, on) {
  if (!btn) return;
  const label = btn.getAttribute('aria-label') || '';
  btn.classList.toggle('on', on);
  btn.setAttribute('aria-checked', on ? 'true' : 'false');
  btn.title = label + (on ? ': on' : ': off');
}

// "Full Description" is on while cards are shown in full, so off while they are truncated.
function syncTruncateMenu(truncated) {
  setMenuToggle(document.getElementById('truncateBtn'), !truncated);
}
