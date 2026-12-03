// AI-assisted tools generated or optimized code for the Perkan header flyout menu; human developers reviewed, tested, and validated it for security and reproducibility.
// The header flyouts (page navigation on the left, filters and Settings on the right): open on hover, or on click/Enter for touch and keyboard; closes on Escape or a click outside.
// Loaded before the page scripts, which use setMenuToggle/syncTruncateMenu to set their switch items.
(function () {
  const menus = Array.from(document.querySelectorAll('.menu'));
  if (!menus.length) return;
  const btnOf = (menu) => menu.querySelector('.menu-btn');
  const setOpen = (menu, open) => {
    menu.classList.toggle('open', open);
    btnOf(menu).setAttribute('aria-expanded', open ? 'true' : 'false');
  };
  menus.forEach((menu) => {
    btnOf(menu).addEventListener('click', () => {
      menus.forEach((other) => { if (other !== menu) setOpen(other, false); });
      setOpen(menu, !menu.classList.contains('open'));
    });
  });
  document.addEventListener('click', (e) => { menus.forEach((m) => { if (!m.contains(e.target)) setOpen(m, false); }); });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') menus.forEach((m) => { setOpen(m, false); btnOf(m).blur(); });
  });
})();

// A menu switch keeps its label; the track slides right when on (the thing is shown) and left when off (hidden).
function setMenuToggle(btn, on) {
  if (!btn) return;
  const label = btn.getAttribute('aria-label') || '';
  btn.classList.toggle('on', on);
  btn.setAttribute('aria-checked', on ? 'true' : 'false');
  btn.title = label + (on ? ': on' : ': off');
}

// "Description" is on while cards are shown in full, so off while they are truncated.
function syncTruncateMenu(truncated) {
  setMenuToggle(document.getElementById('truncateBtn'), !truncated);
}
