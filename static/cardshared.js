// AI-assisted tools generated or optimized code for the card logic shared by the board's edit dialog and the card page; human developers reviewed, tested, and validated it for security and reproducibility.
// What the edit dialog (app.js) and the card page (card.js) both do with a card lives here, so a new field or rule
// is written once: the PUT body from the form values, the hints under the estimate and close fields, copy link,
// delete, duplicate and the Split dialog. The two pages still build their own forms.
const PerkanCard = (function () {
  const HEADERS = { 'Content-Type': 'application/json', 'X-Perkan-Source': 'ui' };

  function send(method, url, body) {
    return fetch(url, { method, headers: HEADERS, body: body === undefined ? undefined : JSON.stringify(body) });
  }

  async function errorText(res, fallback) {
    try { const body = await res.json(); if (body && body.error) return body.error; } catch (e) { /* keep the fallback */ }
    return fallback || res.statusText;
  }

  function parseTags(value) {
    return String(value || '').split(',').map((t) => t.trim()).filter(Boolean);
  }

  // Minutes from a number field: empty is null (clears the estimate).
  function minutesOf(text) {
    return String(text).trim() === '' ? null : Number(text);
  }

  // The PUT body for a card form. `v` holds the raw form values; only what changed is sent for the estimates
  // and the close, so an untouched field never overwrites a newer value (or hits the locked original).
  //   v: {title, description, project, assignee, tags (text), meeting, outlier, outlierInitial, links,
  //       original, originalInitial, originalLocked, final, finalInitial,
  //       closeAfter (text), cancelClose}
  function saveBody(v) {
    const body = {
      title: v.title, description: v.description, project: v.project, assignee: v.assignee,
      meeting: !!v.meeting, links: v.links, tags: parseTags(v.tags),
    };
    if (!!v.outlier !== !!v.outlierInitial) body.outlier = !!v.outlier;   // only a changed flag is sent, so a stale form never overwrites it
    if (!v.originalLocked && String(v.original) !== String(v.originalInitial)) body.original_estimate = minutesOf(v.original);
    if (String(v.final) !== String(v.finalInitial)) body.final_estimate = minutesOf(v.final);
    if (String(v.closeAfter).trim() !== '') body.close_after_minutes = Number(v.closeAfter);
    else if (v.cancelClose) body.close_at = null;
    return body;
  }

  // Text under the final-estimate field.
  function finalEstimateHint(card) {
    if (card.final_estimate != null) return 'Set by ' + (card.estimate_source || 'human') + '.';
    return card.original_estimate != null ? 'Not set: the original estimate is the working figure.' : '';
  }

  function closeHint(card, format) {
    return card.close_at ? 'Closes automatically at ' + format(card.close_at) + '.' : '';
  }
  const CLOSE_CANCELLED = 'The scheduled close is cancelled on Save.';

  function copyLink(button, url) {
    const done = () => {
      const old = button.textContent;
      button.textContent = '✔ Copied';
      setTimeout(() => { button.textContent = old; }, 1500);
    };
    const fallback = () => {
      const t = document.createElement('textarea');
      t.value = url;
      t.style.position = 'fixed';
      t.style.opacity = '0';
      document.body.appendChild(t);
      t.select();
      let ok = false;
      try { ok = document.execCommand('copy'); } catch (e) { /* shown below */ }
      t.remove();
      if (ok) done(); else window.prompt('Copy this link', url);   // clipboard needs https or localhost
    };
    if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(url).then(done, fallback);
    else fallback();
  }

  // Delete after a confirm; true when the card is gone.
  async function remove(cardId) {
    if (!confirm('Delete this task?')) return false;
    const res = await send('DELETE', '/api/card/' + encodeURIComponent(cardId));
    if (!res.ok && res.status !== 404) { alert('Error deleting card: ' + await errorText(res, 'Failed to delete card')); return false; }
    return true;
  }

  // A new card in the same column with the form's current values. Returns the new card, or null after an alert.
  async function duplicate(v, columnId) {
    if (!v.title) { alert('title required'); return null; }
    if (!columnId) { alert('Could not find column for duplicate'); return null; }
    try {
      const res = await send('POST', '/api/card', {
        title: v.title, description: v.description, links: v.links, project: v.project, assignee: v.assignee,
        tags: parseTags(v.tags), column: columnId,
      });
      if (!res.ok) throw new Error(await errorText(res, 'Failed to create card'));
      const card = await res.json();
      if (!card || !card.id) throw new Error('No ID returned for new card');
      return card;
    } catch (err) {
      alert('Error duplicating card: ' + err.message);
      return null;
    }
  }

  // ------------------------------------------------------------ Split dialog

  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  };

  function linkRow(link, box) {
    const row = el('div', 'link-row');
    const text = el('input', 'link-text');
    text.placeholder = 'Display text';
    text.value = (link && link.text) || '';
    const url = el('input', 'link-url');
    url.placeholder = 'https://example.com';
    url.value = (link && link.url) || '';
    const visit = el('a', 'link-visit', 'Visit');
    visit.target = '_blank';
    visit.rel = 'noopener noreferrer';
    const sync = () => {
      const href = url.value.trim();
      if (/^https?:\/\//i.test(href)) { visit.href = href; visit.classList.remove('disabled'); }
      else { visit.removeAttribute('href'); visit.classList.add('disabled'); }
    };
    url.addEventListener('input', sync);
    sync();
    const rm = el('button', 'link-remove', '✕');
    rm.type = 'button';
    rm.addEventListener('click', () => { row.remove(); if (!box.querySelector('.link-row')) box.appendChild(linkRow({}, box)); });
    row.append(text, url, visit, rm);
    return row;
  }

  function splitPane(heading, card, projects, listId) {
    const pane = el('div', 'split-pane');
    pane.appendChild(el('h3', '', heading));
    const form = el('div', 'card-form');
    const title = el('input'); title.placeholder = 'Card title'; title.value = card.title || '';
    const project = el('input', 'modal-input'); project.placeholder = 'Select or type a project'; project.autocomplete = 'off';
    project.setAttribute('list', listId); project.value = card.project || '';
    const dl = el('datalist'); dl.id = listId;
    projects.forEach((p) => { const o = el('option'); o.value = p.name; dl.appendChild(o); });
    const assignee = el('input', 'modal-input'); assignee.placeholder = 'Assignee (optional)'; assignee.value = card.assignee || '';
    const desc = el('textarea'); desc.placeholder = 'Description (optional)'; desc.value = card.description || '';
    const box = el('div', 'link-rows');
    (Array.isArray(card.links) && card.links.length ? card.links : [{}]).forEach((l) => box.appendChild(linkRow(l, box)));
    const add = el('button', '', '+ Link'); add.type = 'button';
    add.addEventListener('click', () => box.appendChild(linkRow({}, box)));
    const section = el('div', 'links-section');
    const header = el('div', 'links-header'); header.append(el('span', '', 'Links'), add);
    section.append(header, box);
    form.append(el('label', '', 'Title:'), title, el('label', '', 'Project:'), project, dl,
      el('label', '', 'Assignee:'), assignee, el('label', '', 'Description:'), desc, section);
    pane.appendChild(form);
    const values = () => ({
      title: title.value.trim(), description: desc.value.trim(), assignee: assignee.value.trim(), project: project.value,
      links: [...box.querySelectorAll('.link-row')].map((r) => {
        const t = r.querySelector('.link-text').value.trim(); const u = r.querySelector('.link-url').value.trim();
        return u ? { text: t || u, url: u } : null;
      }).filter(Boolean),
    });
    return { pane, title, values };
  }

  let splitModal = null;
  function closeSplit() {
    if (splitModal) { splitModal.remove(); splitModal = null; }
  }

  // Split a card in two: the original is updated and a copy joins it in the same column, each pane edited
  // independently. opts: {columnId, projects: [{name}], onDone()}.
  function openSplit(card, opts) {
    closeSplit();
    const projects = opts.projects || [];
    const left = splitPane('Original Task', card, projects, 'splitProjectsOriginal');
    const right = splitPane('New Task', card, projects, 'splitProjectsNew');
    const modal = el('div', 'modal');
    modal.id = 'splitTaskModal';
    const content = el('div', 'split-modal-content');
    content.style.borderColor = '#b78ef5';
    content.style.borderWidth = '2px';
    content.appendChild(el('h2', '', 'Split Task'));
    const grid = el('div', 'split-container');
    grid.append(left.pane, right.pane);
    const actions = el('div', 'modal-actions');
    const save = el('button', '', 'Save Both'); save.id = 'splitTaskSaveBtn';
    const cancel = el('button', '', 'Cancel'); cancel.id = 'splitTaskCancelBtn';
    actions.append(save, cancel);
    content.append(grid, actions);
    const backdrop = el('div', 'modal-backdrop');
    modal.append(backdrop, content);
    document.body.appendChild(modal);
    splitModal = modal;
    backdrop.addEventListener('click', closeSplit);
    cancel.addEventListener('click', closeSplit);
    save.addEventListener('click', async () => {
      const a = left.values(); const b = right.values();
      if (!a.title) return alert('Original task title required');
      if (!b.title) return alert('New task title required');
      if (!opts.columnId) return alert('Could not find column for new card');
      save.disabled = true;
      try {
        const upd = await send('PUT', '/api/card/' + encodeURIComponent(card.id), a);
        if (!upd.ok) throw new Error('Failed to update original card: ' + await errorText(upd, upd.statusText));
        const made = await send('POST', '/api/card', Object.assign({}, b, { column: opts.columnId }));
        if (!made.ok) throw new Error('Failed to create new card: ' + await errorText(made, made.statusText));
        closeSplit();
        if (opts.onDone) opts.onDone(await made.json());
      } catch (err) {
        save.disabled = false;
        alert('Error splitting task: ' + err.message);
      }
    });
    right.title.focus();
    return modal;
  }

  return { send, errorText, parseTags, minutesOf, saveBody, finalEstimateHint, closeHint, CLOSE_CANCELLED,
           copyLink, remove, duplicate, openSplit, closeSplit, linkRow };
})();
