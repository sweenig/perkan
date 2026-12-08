// Card page: one card as a full page at /card/<id>. Reads the card, its history and the columns, sprints
// and projects through the same API as the board, and saves edits with PUT /api/card/<id>.
(function () {
  const root = document.getElementById('cardPage');
  if (!root) return;
  const cardId = root.dataset.cardId;
  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  };
  const when = (iso) => {
    if (!iso) return '—';
    const d = new Date(iso);
    return isNaN(d) ? String(iso) : d.toLocaleString();
  };
  const day = (iso) => {
    if (!iso) return '—';
    const d = new Date(iso);
    return isNaN(d) ? String(iso) : d.toLocaleDateString();
  };

  // Changes made on this page are recorded as coming from the UI, like the board's own (app.js adds the same header).
  function send(method, url, body) {
    return fetch(url, {
      method, headers: { 'Content-Type': 'application/json', 'X-Perkan-Source': 'ui' },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  }

  async function getJson(url) {
    const res = await fetch(url);
    if (!res.ok) throw Object.assign(new Error(res.statusText), { status: res.status });
    return res.json();
  }

  function showMissing() {
    document.title = 'Card not found - Personal Kanban';
    root.innerHTML = '';
    const box = el('div', 'card-page-missing');
    box.appendChild(el('h1', '', 'Card not found'));
    const p = el('p', '', 'There is no card with this id. It may have been deleted. ');
    const a = el('a', '', 'Back to the board');
    a.href = '/';
    p.appendChild(a);
    box.appendChild(p);
    root.appendChild(box);
  }

  function copyLink(button) {
    const url = location.href;
    const done = () => {
      const old = button.textContent;
      button.textContent = '✔ Copied';
      setTimeout(() => { button.textContent = old; }, 1500);
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(url).then(done, () => fallbackCopy(url, done));
    } else {
      fallbackCopy(url, done);
    }
  }
  function fallbackCopy(text, done) {
    const t = el('textarea');
    t.value = text;
    t.style.position = 'fixed';
    t.style.opacity = '0';
    document.body.appendChild(t);
    t.select();
    try { document.execCommand('copy'); done(); } catch (e) { /* the URL is in the address bar */ }
    t.remove();
  }

  function linkRow(link, box) {
    const row = el('div', 'card-page-links-row');
    const text = el('input');
    text.type = 'text';
    text.placeholder = 'Text';
    text.value = link.text || '';
    const url = el('input');
    url.type = 'url';
    url.placeholder = 'https://…';
    url.value = link.url || '';
    const rm = el('button', '', '✕');
    rm.type = 'button';
    rm.title = 'Remove link';
    rm.addEventListener('click', () => row.remove());
    // Follow the link: an anchor that tracks the URL field, clickable only for http(s) so a javascript: or
    // data: URL typed into the field is never made followable.
    const open = el('a', 'card-page-link-open', '↗');
    open.target = '_blank';
    open.rel = 'noopener noreferrer';
    const syncOpen = () => {
      const href = url.value.trim();
      if (/^https?:\/\//i.test(href)) {
        open.href = href;
        open.title = 'Open ' + href + ' in a new tab';
        open.classList.remove('disabled');
      } else {
        open.removeAttribute('href');
        open.title = href ? 'Only http(s) links can be opened' : 'No link to open';
        open.classList.add('disabled');
      }
    };
    url.addEventListener('input', syncOpen);
    syncOpen();
    row.append(text, url, open, rm);
    box.appendChild(row);
  }

  function field(labelText, control, id) {
    const wrap = el('div');
    const label = el('label', '', labelText);
    if (id) { label.htmlFor = id; control.id = id; }
    wrap.append(label, control);
    return wrap;
  }

  function render(card, columns, sprints, projects, history) {
    document.title = card.title + ' - Personal Kanban';
    root.innerHTML = '';
    // Two columns across the full width: the card on the left two thirds, its notes scrolling on the right third.
    const layout = el('div', 'card-page-layout');
    const left = el('div', 'card-page-left');
    const right = el('div', 'card-page-right');          // two asides stacked: notes, then history
    const notesAside = el('aside', 'card-page-notes');
    const historyAside = el('aside', 'card-page-history');
    right.append(notesAside, historyAside);
    layout.append(left, right);
    root.appendChild(layout);
    panes = { columns, notesAside, historyAside };

    const top = el('div', 'card-page-top');
    const title = el('input', 'card-page-title');
    title.type = 'text';
    title.value = card.title || '';
    title.setAttribute('aria-label', 'Title');
    const copy = el('button', '', '🔗 Copy link');
    copy.type = 'button';
    copy.addEventListener('click', () => copyLink(copy));
    top.append(title, copy);
    left.appendChild(top);

    const grid = el('div', 'card-page-grid');
    const main = el('div');
    const desc = el('textarea');
    desc.value = card.description || '';
    main.appendChild(field('Description', desc, 'cpDesc'));
    const linksBox = el('div');
    (card.links || []).forEach((l) => linkRow(l, linksBox));
    const addLink = el('button', '', '＋ Add link');
    addLink.type = 'button';
    addLink.addEventListener('click', () => linkRow({}, linksBox));
    const linksWrap = el('div');
    linksWrap.appendChild(el('label', '', 'Links'));
    linksWrap.append(linksBox, addLink);
    main.appendChild(linksWrap);

    const side = el('div');
    const colSel = el('select');
    columns.forEach((c) => {
      const o = el('option', '', c.title + (c.hidden ? ' (hidden)' : ''));
      o.value = c.id;
      colSel.appendChild(o);
    });
    colSel.value = card.column;
    side.appendChild(field('Column', colSel, 'cpColumn'));

    const sprintSel = el('select');
    const backlog = el('option', '', 'Backlog (no sprint)');
    backlog.value = 'backlog';
    sprintSel.appendChild(backlog);
    sprints.forEach((s) => {
      const o = el('option', '', s.name + (s.state ? ' (' + s.state + ')' : ''));
      o.value = s.id;
      sprintSel.appendChild(o);
    });
    sprintSel.value = card.sprint || 'backlog';
    side.appendChild(field('Sprint', sprintSel, 'cpSprint'));

    const project = el('input');
    project.type = 'text';
    project.setAttribute('list', 'cpProjects');
    project.value = card.project || '';
    const dl = el('datalist');
    dl.id = 'cpProjects';
    projects.forEach((p) => { const o = el('option'); o.value = p.name; dl.appendChild(o); });
    side.append(field('Project', project, 'cpProject'), dl);

    const assignee = el('input');
    assignee.type = 'text';
    assignee.value = card.assignee || '';
    side.appendChild(field('Assignee', assignee, 'cpAssignee'));

    const tags = el('input');
    tags.type = 'text';
    tags.placeholder = 'Comma-separated, e.g. bug, estimate-pilot';
    tags.value = (card.tags || []).join(', ');
    side.appendChild(field('Tags', tags, 'cpTags'));

    const minutesInput = (value) => {
      const i = el('input');
      i.type = 'number';
      i.min = '0';
      i.step = '1';
      i.value = value == null ? '' : String(value);
      return i;
    };
    const orig = minutesInput(card.original_estimate);
    const origField = field('Original estimate (minutes)', orig, 'cpOriginalEstimate');
    if (card.original_locked) {
      orig.disabled = true;
      origField.appendChild(el('small', 'card-page-hint', 'Locked: the card has been in an active sprint.'));
    }
    const fin = minutesInput(card.final_estimate);
    const finField = field('Final estimate (minutes)', fin, 'cpFinalEstimate');
    const finHint = card.final_estimate != null
      ? 'Set by ' + (card.estimate_source || 'human') + '.'
      : (card.original_estimate != null ? 'Not set: the original estimate is the working figure.' : '');
    if (finHint) finField.appendChild(el('small', 'card-page-hint', finHint));
    side.append(origField, finField);

    const meetingLabel = el('label', 'card-page-meeting');
    const meeting = el('input');
    meeting.type = 'checkbox';
    meeting.checked = !!card.meeting;
    meetingLabel.append(meeting, document.createTextNode('Is a meeting on the calendar'));
    side.appendChild(meetingLabel);

    grid.append(main, side);
    left.appendChild(grid);

    const actions = el('div', 'card-page-actions');
    const save = el('button', 'card-page-save', 'Save');
    save.type = 'button';
    const msg = el('span', 'card-page-msg');
    msg.setAttribute('role', 'status');
    const mergeBtn = el('button', 'card-page-merge', 'Merge into…');
    mergeBtn.type = 'button';
    actions.append(save, msg, mergeBtn);
    left.appendChild(actions);
    left.appendChild(buildMergePanel(mergeBtn));

    save.addEventListener('click', async () => {
      const newTitle = title.value.trim();
      if (!newTitle) { msg.textContent = 'A title is required.'; msg.className = 'card-page-msg error'; return; }
      const links = [...linksBox.querySelectorAll('.card-page-links-row')]
        .map((r) => { const i = r.querySelectorAll('input'); return { text: i[0].value.trim(), url: i[1].value.trim() }; })
        .filter((l) => l.url);
      const body = {
        title: newTitle, description: desc.value, project: project.value.trim(),
        assignee: assignee.value.trim(), meeting: meeting.checked, links,
        tags: tags.value.split(',').map((t) => t.trim()).filter(Boolean),
      };
      const minutes = (input) => (input.value.trim() === '' ? null : Number(input.value));
      if (!card.original_locked) body.original_estimate = minutes(orig);
      if (minutes(fin) !== (card.final_estimate == null ? null : card.final_estimate)) body.final_estimate = minutes(fin);
      if (colSel.value !== card.column) body.column = colSel.value;
      if (sprintSel.value !== (card.sprint || 'backlog')) body.sprint = sprintSel.value;
      save.disabled = true;
      msg.className = 'card-page-msg';
      msg.textContent = 'Saving…';
      try {
        const res = await send('PUT', '/api/card/' + encodeURIComponent(cardId), body);
        if (res.status === 404) { showMissing(); return; }
        if (!res.ok) {
          let why = res.statusText;
          try { why = (await res.json()).error || why; } catch (e) { /* keep the status text */ }
          throw new Error(why);
        }
        await load();
        const m = root.querySelector('.card-page-msg');
        if (m) m.textContent = 'Saved.';
      } catch (err) {
        msg.className = 'card-page-msg error';
        msg.textContent = 'Could not save: ' + err.message;
        save.disabled = false;
      }
    });

    buildNotesAside(notesAside);
    fillSide(history);
  }

  // "Merge into…": pick the card that survives, read what would move, confirm, and the card is merged away.
  // The server does the merge in one transaction; this page only asks for a preview first and then confirms.
  function buildMergePanel(button) {
    const panel = el('div', 'card-page-merge-panel');
    panel.hidden = true;
    const search = el('input');
    search.type = 'search';
    search.placeholder = 'Find the card to merge this one into…';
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
        if (!q) return;
        try {
          const data = await getJson('/api/cards?include_hidden=true&limit=30&query=' + encodeURIComponent(q));
          (data.cards || []).filter((c) => c.id !== cardId).forEach((c) => {
            const o = el('option', '', c.title + ' (' + c.id.slice(0, 8) + ')');
            o.value = c.id;
            pick.appendChild(o);
          });
          go.disabled = !pick.children.length;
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
        const res = await send('POST', '/api/merge-cards', { source: cardId, target, confirm: confirmed });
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
        location.href = '/card/' + encodeURIComponent(target);
      } catch (err) {
        msg.className = 'card-page-msg error';
        msg.textContent = 'Could not merge: ' + err.message;
        go.disabled = false;
      }
    });
    return panel;
  }

  // The notes pane is a heading, the add-note form (built once, so a draft survives a refresh) and the list.
  // After a note is added, edited or deleted only the lists are redrawn, so unsaved changes in the card form stay.
  let panes = null;
  function buildNotesAside(aside) {
    panes.notesHead = el('h2', '', 'Notes');
    const form = el('div', 'card-page-note-add');
    const area = el('textarea');
    area.placeholder = 'Add a note…';
    area.rows = 2;
    area.setAttribute('aria-label', 'New note');
    const add = el('button', 'card-page-save', 'Add note');
    add.type = 'button';
    const msg = el('span', 'card-page-msg');
    const submit = async () => {
      const text = area.value.trim();
      if (!text) { msg.className = 'card-page-msg error'; msg.textContent = 'Write something first.'; return; }
      add.disabled = true;
      msg.className = 'card-page-msg';
      msg.textContent = '';
      try {
        const res = await send('POST', '/api/card/' + encodeURIComponent(cardId) + '/notes', { text });
        if (!res.ok) {
          let why = res.statusText;
          try { why = (await res.json()).error || why; } catch (e) { /* keep the status text */ }
          throw new Error(why);
        }
        area.value = '';
        await refreshSide();
        panes.notesList.lastElementChild && panes.notesList.lastElementChild.scrollIntoView({ block: 'nearest' });
      } catch (err) {
        msg.className = 'card-page-msg error';
        msg.textContent = 'Could not add the note: ' + err.message;
      } finally {
        add.disabled = false;
      }
    };
    add.addEventListener('click', submit);
    area.addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); submit(); } });
    form.append(area, add, msg);
    panes.notesList = el('ul', 'card-page-notes-list');
    aside.append(panes.notesHead, form, panes.notesList);
  }

  function fillSide(h) {
    const notes = (h && h.notes) || [];
    panes.notesHead.textContent = 'Notes' + (notes.length ? ' (' + notes.length + ')' : '');
    panes.notesList.innerHTML = '';
    notes.forEach((n) => panes.notesList.appendChild(noteItem(n)));
    if (!notes.length) panes.notesList.appendChild(el('li', 'card-page-notes-empty', 'No notes yet.'));
    panes.historyAside.innerHTML = '';
    renderHistory(panes.historyAside, panes.columns, h);
  }

  async function refreshSide() {
    let h = null;
    try { h = await getJson('/api/card/' + encodeURIComponent(cardId) + '/history'); }
    catch (err) { if (err.status === 404) { showMissing(); return; } }
    if (panes) fillSide(h);
  }

  // One note with edit and delete controls. Editing swaps the text for a textarea; both actions go through
  // PUT/DELETE /api/card/<id>/notes/<note id> and then reload the page data.
  function noteItem(n) {
    const li = el('li');
    const meta = el('div', 'card-page-note-meta');
    meta.append(el('span', 'tl-at', when(n.at)), el('span', 'tl-src', n.source || ''));
    if (n.edited_at) meta.appendChild(el('span', 'card-page-note-edited', 'edited ' + when(n.edited_at)));
    const tools = el('span', 'card-page-note-tools');
    const edit = el('button', '', '✏️');
    edit.type = 'button';
    edit.title = 'Edit this note';
    edit.setAttribute('aria-label', 'Edit this note');
    const del = el('button', '', '🗑️');
    del.type = 'button';
    del.title = 'Delete this note';
    del.setAttribute('aria-label', 'Delete this note');
    tools.append(edit, del);
    meta.appendChild(tools);
    const body = el('div', 'card-page-note', n.text);
    li.append(meta, body);
    const url = '/api/card/' + encodeURIComponent(cardId) + '/notes/' + n.id;
    const fail = async (res) => {
      let why = res.statusText;
      try { why = (await res.json()).error || why; } catch (e) { /* keep the status text */ }
      alert('Could not change the note: ' + why);
    };
    edit.addEventListener('click', () => {
      const area = el('textarea', 'card-page-note-edit');
      area.value = n.text;
      const row = el('div', 'card-page-note-edit-actions');
      const ok = el('button', 'card-page-save', 'Save');
      ok.type = 'button';
      const cancel = el('button', '', 'Cancel');
      cancel.type = 'button';
      row.append(ok, cancel);
      body.replaceWith(area);
      li.appendChild(row);
      area.focus();
      cancel.addEventListener('click', () => { area.replaceWith(body); row.remove(); });
      ok.addEventListener('click', async () => {
        const text = area.value.trim();
        if (!text) { alert('A note cannot be empty. Use delete to remove it.'); return; }
        ok.disabled = true;
        const res = await send('PUT', url, { text });
        if (!res.ok) { ok.disabled = false; await fail(res); return; }
        await refreshSide();
      });
    });
    del.addEventListener('click', async () => {
      if (!confirm('Delete this note? It is removed completely.')) return;
      const res = await send('DELETE', url);
      if (!res.ok) { await fail(res); return; }
      await refreshSide();
    });
    return li;
  }

  // Estimates beside the minutes worked, with the error (worked / estimate) once the card has worked time.
  function renderEstimates(box, e) {
    if (!e) return;
    const mins = (v) => (v == null ? '—' : v + ' min');
    const err = (v) => (v == null ? '' : ' (' + v + '× the estimate)');
    const line = el('div', 'card-page-estimates');
    line.id = 'cpEstimates';
    line.append(
      el('span', '', 'Original estimate: ' + mins(e.original_estimate) + err(e.original_error)),
      el('span', '', 'Final estimate: ' + mins(e.final_estimate) + err(e.final_error)),
      el('span', '', 'Worked: ' + (e.work_minutes == null ? 'unknown' : e.work_minutes + ' min')));
    box.appendChild(line);
  }

  function renderHistory(container, columns, h) {
    const names = {};
    columns.forEach((c) => { names[c.id] = c.title; });
    const nm = (id) => (id ? (names[id] || id) : '—');
    const box = container;
    box.appendChild(el('h2', '', 'History'));
    if (h) {
      const dates = el('div', 'card-page-dates');
      dates.append(
        el('span', '', 'Created: ' + day(h.created_at)),
        el('span', '', 'Started: ' + day(h.started_at)),
        el('span', '', 'Completed: ' + day(h.completed_at)));
      if (h.column_since) dates.appendChild(el('span', '', 'In ' + nm(h.column) + ' since ' + day(h.column_since)));
      box.appendChild(dates);
      renderEstimates(box, h.estimates);
      const ul = el('ul');
      // Moves of cards merged into this one are listed in time order with this card's own, marked with their origin.
      const rows = (h.history || []).map((e) => ({ at: e.at, own: e }))
        .concat((h.merged_activity || []).map((m) => ({ at: m.at, merged: m })));
      rows.sort((a, b) => String(a.at).localeCompare(String(b.at)));
      rows.forEach((r) => {
        const li = el('li');
        if (r.own) {
          const e = r.own;
          li.append(el('span', 'tl-at', when(e.at)),
            document.createTextNode((e.from ? nm(e.from) + ' → ' : 'Created in ') + nm(e.to)),
            el('span', 'tl-src', e.source || ''));
        } else {
          const m = r.merged;
          const what = m.kind === 'sprint' ? 'sprint ' + (m.from || '—') + ' → ' + (m.to || '—')
            : (m.from ? nm(m.from) + ' → ' : 'Created in ') + nm(m.to);
          li.className = 'tl-merged';
          li.append(el('span', 'tl-at', when(m.at)), document.createTextNode(what),
            el('span', 'tl-src', 'merged from ' + m.merged_from.title));
        }
        ul.appendChild(li);
      });
      if (!ul.children.length) ul.appendChild(el('li', '', 'No column changes recorded yet.'));
      box.appendChild(ul);
    }
  }

  async function load() {
    let card;
    try {
      card = await getJson('/api/card/' + encodeURIComponent(cardId));
    } catch (err) {
      if (err.status === 404) { showMissing(); return; }
      root.textContent = 'Could not load the card: ' + err.message;
      return;
    }
    const [cols, sprints, projects, history] = await Promise.all([
      getJson('/api/columns?include_hidden=true').then((d) => d.columns).catch(() => []),
      getJson('/api/sprints?include_closed=true').then((d) => d.sprints).catch(() => []),
      getJson('/api/projects').then((d) => d.projects).catch(() => []),
      getJson('/api/card/' + encodeURIComponent(cardId) + '/history').catch(() => null),
    ]);
    render(card, cols, sprints, projects, history);
  }

  if (root.dataset.found === 'false') showMissing(); else load();
})();
