// AI-assisted tools generated or optimized code for the Perkan "Merge into…" panel shared by the card page and the board; human developers reviewed, tested, and validated it for security and reproducibility.
// "Merge into…": pick the card that survives, read what would move, confirm, and the card is merged away.
// The server does the merge in one transaction (and only for two cards in the same column), so the target search
// lists only cards in the source card's column. onMerged(targetId) runs after a confirmed merge.
(function () {
  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  };
  const send = (body) => fetch('/api/merge-cards', {
    method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Perkan-Source': 'ui' }, body: JSON.stringify(body),
  });

  // getColumn() is read at search time, so a column change on the page is respected.
  function buildMergePanel(button, opts) {
    const { cardId, getColumn, onMerged } = opts;
    const panel = el('div', 'card-page-merge-panel');
    panel.hidden = true;
    const search = el('input');
    search.type = 'search';
    search.placeholder = 'Find a card in the same column to merge this one into…';
    search.setAttribute('aria-label', 'Target card search');
    const pick = el('select');
    pick.setAttribute('aria-label', 'Target card');
    const go = el('button', 'card-page-save', 'Merge');
    go.type = 'button';
    go.disabled = true;
    const msg = el('span', 'card-page-msg');
    panel.append(search, pick, go, msg);
    button.addEventListener('click', () => { panel.hidden = !panel.hidden; if (!panel.hidden) search.focus(); });

    let timer = null;
    search.addEventListener('input', () => {
      clearTimeout(timer);
      timer = setTimeout(async () => {
        const q = search.value.trim();
        pick.innerHTML = '';
        go.disabled = true;
        msg.className = 'card-page-msg';
        msg.textContent = '';
        if (!q) return;
        try {
          const url = '/api/cards?include_hidden=true&limit=30&column=' + encodeURIComponent(getColumn())
            + '&query=' + encodeURIComponent(q);
          const res = await fetch(url);
          if (!res.ok) throw new Error(res.statusText);
          const data = await res.json();
          (data.cards || []).filter((c) => c.id !== cardId).forEach((c) => {
            const o = el('option', '', c.title + ' (' + c.id.slice(0, 8) + ')');
            o.value = c.id;
            pick.appendChild(o);
          });
          go.disabled = !pick.children.length;
          if (!pick.children.length) msg.textContent = 'No other card in this column matches.';
        } catch (err) { msg.className = 'card-page-msg error'; msg.textContent = 'Search failed: ' + err.message; }
      }, 250);
    });

    go.addEventListener('click', async () => {
      const target = pick.value;
      if (!target) return;
      go.disabled = true;
      msg.className = 'card-page-msg';
      msg.textContent = 'Checking…';
      const call = async (confirmed) => {
        const res = await send({ source: cardId, target, confirm: confirmed });
        const body = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(body.error || res.statusText);
        return body;
      };
      try {
        const p = (await call(false)).preview;
        const a = p.adds;
        const ok = confirm('Merge "' + p.source.title + '" into "' + p.target.title + '"?\n\n'
          + 'Copied to the target: ' + a.notes + ' note(s), ' + a.links + ' new link(s), ' + a.tags + ' new tag(s), '
          + a.activity + ' activity entr' + (a.activity === 1 ? 'y' : 'ies') + (a.description ? ', the description' : '') + '.\n'
          + 'This card is then DELETED and cannot be brought back.');
        if (!ok) { msg.textContent = 'Not merged.'; go.disabled = false; return; }
        msg.textContent = 'Merging…';
        await call(true);
        onMerged(target);
      } catch (err) {
        msg.className = 'card-page-msg error';
        msg.textContent = 'Could not merge: ' + err.message;
        go.disabled = false;
      }
    });
    return panel;
  }

  window.PerkanMerge = { buildMergePanel };
})();
