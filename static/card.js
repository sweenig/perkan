// Card page: one card as a full page at /card/<id>. Reads the card, its history and the columns, sprints
// and projects through the same API as the board, and saves edits with PUT /api/card/<id>.
(function () {
  const root = document.getElementById('cardPage');
  if (!root) return;
  const cardId = root.dataset.cardId;
  const isNew = root.dataset.new === 'true';     // /card/new: a blank form that creates a card instead of saving one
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

  // Changes made on this page are recorded as coming from the UI (PerkanCard sends the same header as the board).
  const send = PerkanCard.send;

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
    document.title = (isNew ? 'New card' : card.title) + ' - Personal Kanban';
    root.innerHTML = '';
    // Two columns across the full width: the card on the left two thirds, its notes scrolling on the right third.
    const layout = el('div', 'card-page-layout');
    const left = el('div', 'card-page-left');
    const right = el('div', 'card-page-right');          // two asides stacked: notes, then history
    const notesAside = el('aside', 'card-page-notes');
    const historyAside = el('aside', 'card-page-history');
    right.append(notesAside, historyAside);
    layout.append(left);
    if (!isNew) layout.append(right);      // a card that does not exist yet has no notes or history
    root.appendChild(layout);
    panes = { columns, notesAside, historyAside };

    const top = el('div', 'card-page-top');
    const title = el('input', 'card-page-title');
    title.type = 'text';
    title.value = card.title || '';
    title.setAttribute('aria-label', 'Title');
    top.appendChild(title);
    if (isNew) {
      title.placeholder = 'Card title';
    } else {
      const copy = el('button', '', '🔗 Copy link');
      copy.type = 'button';
      copy.addEventListener('click', () => PerkanCard.copyLink(copy, location.href));
      top.appendChild(copy);
    }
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
    if (isNew) {
      // Left alone, the server decides: a card created past the first column joins the active sprint.
      const auto = el('option', '', 'Automatic (active sprint once past To Do)');
      auto.value = '';
      sprintSel.appendChild(auto);
    }
    const backlog = el('option', '', 'Backlog (no sprint)');
    backlog.value = 'backlog';
    sprintSel.appendChild(backlog);
    sprints.forEach((s) => {
      const o = el('option', '', s.name + (s.state ? ' (' + s.state + ')' : ''));
      o.value = s.id;
      sprintSel.appendChild(o);
    });
    sprintSel.value = isNew ? '' : (card.sprint || 'backlog');
    side.appendChild(field('Sprint', sprintSel, 'cpSprint'));

    // New cards only: back-dates the start of work already under way, so it applies to a column that counts as work.
    const agoIn = el('input');
    agoIn.type = 'number';
    agoIn.min = '0';
    agoIn.step = '1';
    agoIn.placeholder = '0 = now';
    const agoField = field('Started minutes ago', agoIn, 'cpStartedAgo');
    agoField.title = 'Back-dates the start so time already worked counts';
    const syncAgo = () => {
      const col = columns.find((c) => c.id === colSel.value);
      agoField.style.display = isNew && col && col.counts_as_work ? '' : 'none';
    };
    colSel.addEventListener('change', syncAgo);
    syncAgo();
    side.appendChild(agoField);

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
    const finHint = PerkanCard.finalEstimateHint(card);
    if (finHint) finField.appendChild(el('small', 'card-page-hint', finHint));
    side.append(origField, finField);

    // Scheduled close: shown while pending; type minutes to schedule one, or cancel the pending one.
    const closeIn = minutesInput(null);
    closeIn.min = '1';
    const closeField = field('Close after (minutes)', closeIn, 'cpCloseAfter');
    let cancelClose = false;
    if (card.close_at) {
      const when = el('small', 'card-page-hint', PerkanCard.closeHint(card, (iso) => new Date(iso).toLocaleString()));
      when.id = 'cpCloseAt';
      const cancel = el('button', 'card-page-link', 'Cancel');
      cancel.type = 'button';
      cancel.id = 'cpCloseCancel';
      cancel.addEventListener('click', () => { cancelClose = true; when.textContent = PerkanCard.CLOSE_CANCELLED; cancel.remove(); });
      when.append(' ', cancel);
      closeField.appendChild(when);
    }
    side.appendChild(closeField);

    const meetingLabel = el('label', 'card-page-meeting');
    const meeting = el('input');
    meeting.type = 'checkbox';
    meeting.checked = !!card.meeting;
    meetingLabel.append(meeting, document.createTextNode('Is a meeting on the calendar'));
    side.appendChild(meetingLabel);

    const outlierLabel = el('label', 'card-page-meeting card-page-outlier');
    const outlier = el('input');
    outlier.type = 'checkbox';
    outlier.id = 'cpOutlier';
    outlier.checked = !!card.outlier;
    outlierLabel.title = "The minutes worked on this card are known to be wrong: estimate statistics skip it";
    outlierLabel.append(outlier, document.createTextNode('Outlier: skip its minutes worked in estimates'));
    side.appendChild(outlierLabel);

    grid.append(main, side);
    left.appendChild(grid);

    const actions = el('div', 'card-page-actions');
    const save = el('button', 'card-page-save', 'Save');
    save.type = 'button';
    const msg = el('span', 'card-page-msg');
    msg.setAttribute('role', 'status');
    const mergeBtn = el('button', 'card-page-merge', 'Merge into…');
    mergeBtn.type = 'button';
    const splitBtn = el('button', 'card-page-split', 'Split');
    splitBtn.type = 'button';
    splitBtn.title = 'Split this task into two';
    const dupBtn = el('button', 'card-page-duplicate', 'Duplicate');
    dupBtn.type = 'button';
    const delBtn = el('button', 'card-page-delete delete-btn', 'Delete');
    delBtn.type = 'button';
    if (isNew) {
      save.textContent = 'Create';
      const cancel = el('button', 'card-page-cancel', 'Cancel');
      cancel.type = 'button';
      cancel.addEventListener('click', () => { window.history.length > 1 ? window.history.back() : (location.href = '/'); });
      actions.append(save, msg, cancel);
    } else {
      actions.append(save, msg, splitBtn, dupBtn, mergeBtn, delBtn);
    }
    left.appendChild(actions);
    if (!isNew) left.appendChild(PerkanMerge.buildMergePanel(mergeBtn, {
      cardId, getColumn: () => card.column,
      onMerged: (target) => { location.href = '/card/' + encodeURIComponent(target); },
    }));

    // The form's values in the shape PerkanCard expects (the same call the board's edit dialog makes).
    const formValues = (newTitle, links) => ({
      title: newTitle, description: desc.value, project: project.value.trim(), assignee: assignee.value.trim(),
      tags: tags.value, meeting: meeting.checked, outlier: outlier.checked, outlierInitial: !!card.outlier, links,
      original: orig.value, originalInitial: card.original_estimate == null ? '' : card.original_estimate,
      originalLocked: !!card.original_locked,
      final: fin.value, finalInitial: card.final_estimate == null ? '' : card.final_estimate,
      closeAfter: closeIn.value, cancelClose,
    });
    const readLinks = () => [...linksBox.querySelectorAll('.card-page-links-row')]
      .map((r) => { const i = r.querySelectorAll('input'); return { text: i[0].value.trim(), url: i[1].value.trim() }; })
      .filter((l) => l.url);
    splitBtn.addEventListener('click', () => PerkanCard.openSplit(card, {
      columnId: card.column, projects, onDone: () => load(),
    }));
    dupBtn.addEventListener('click', async () => {
      const copy = await PerkanCard.duplicate(formValues(title.value.trim(), readLinks()), card.column);
      if (copy) location.href = '/card/' + encodeURIComponent(copy.id);
    });
    delBtn.addEventListener('click', async () => {
      if (await PerkanCard.remove(cardId)) location.href = '/';
    });

    // Create: POST /api/card with the same fields the edit form saves, then open the new card's page.
    async function create(newTitle) {
      const v = formValues(newTitle, readLinks());
      const body = {
        title: newTitle, description: v.description, project: v.project, assignee: v.assignee,
        tags: PerkanCard.parseTags(v.tags), links: v.links, column: colSel.value,
      };
      if (v.meeting) body.meeting = true;
      if (v.outlier) body.outlier = true;
      if (String(v.original).trim() !== '') body.original_estimate = Number(v.original);
      if (String(v.final).trim() !== '') body.final_estimate = Number(v.final);
      if (sprintSel.value !== '') body.sprint = sprintSel.value;
      if (String(v.closeAfter).trim() !== '') body.close_after_minutes = Number(v.closeAfter);
      if (agoIn.value.trim() !== '' && agoField.style.display !== 'none') body.started_ago_minutes = Number(agoIn.value);
      save.disabled = true;
      msg.className = 'card-page-msg';
      msg.textContent = 'Creating…';
      try {
        const res = await send('POST', '/api/card', body);
        if (!res.ok) throw new Error(await PerkanCard.errorText(res));
        const created = await res.json();
        location.href = '/card/' + encodeURIComponent(created.id);
      } catch (err) {
        msg.className = 'card-page-msg error';
        msg.textContent = 'Could not create: ' + err.message;
        save.disabled = false;
      }
    }

    save.addEventListener('click', async () => {
      const newTitle = title.value.trim();
      if (!newTitle) { msg.textContent = 'A title is required.'; msg.className = 'card-page-msg error'; return; }
      if (isNew) { await create(newTitle); return; }
      const body = PerkanCard.saveBody(formValues(newTitle, readLinks()));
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

    if (!isNew) {
      buildNotesAside(notesAside);
      fillSide(history);
    }
    if (isNew) title.focus();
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

  // 268 -> "4 h 28 m", 0 -> "< 1 min", 1500 -> "1 d 1 h"
  function fmtDuration(min) {
    if (min < 1) return '< 1 min';
    const d = Math.floor(min / 1440), h = Math.floor((min % 1440) / 60), m = min % 60;
    if (d) return h ? d + ' d ' + h + ' h' : d + ' d';
    if (h) return m ? h + ' h ' + m + ' m' : h + ' h';
    return m + ' m';
  }

  // "Time in each column": wall-clock time per column from the card's history (not active effort).
  function renderTimes(box, t) {
    if (!t) return;
    const wrap = el('div', 'card-page-times');
    wrap.id = 'cpTimes';
    if (!t.known) {
      wrap.appendChild(el('small', 'card-page-hint', 'Time in each column is unknown: no recorded column history.'));
      box.appendChild(wrap);
      return;
    }
    wrap.appendChild(el('h3', '', 'Time in each column (wall-clock, up to now)'));
    const ul = el('ul');
    t.columns.forEach((c) => {
      const li = el('li');
      li.append(el('span', '', c.title + (c.counts_as_work ? ' (work)' : '')),
        document.createTextNode(' ' + fmtDuration(c.minutes) + (c.stays > 1 ? ' (' + c.stays + ' stays)' : '')));
      ul.appendChild(li);
    });
    wrap.appendChild(ul);
    if (t.columns.some((c) => c.counts_as_work)) wrap.appendChild(el('div', '', 'Time spent on work: ' + fmtDuration(t.work_minutes)));
    box.appendChild(wrap);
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
      renderTimes(box, h.time_in_columns);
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

  // /card/new?column=<id>&project=<name>: a blank card, in the column and project the board's + asked for.
  async function loadNew() {
    const q = new URLSearchParams(location.search);
    const [cols, sprints, projects] = await Promise.all([
      getJson('/api/columns').then((d) => d.columns).catch(() => []),
      getJson('/api/sprints?include_closed=true').then((d) => d.sprints).catch(() => []),
      getJson('/api/projects').then((d) => d.projects).catch(() => []),
    ]);
    const wanted = q.get('column');
    const column = cols.some((c) => c.id === wanted) ? wanted : (cols[0] && cols[0].id);
    render({ column, project: q.get('project') || '' }, cols, sprints, projects, null);
  }

  async function load() {
    if (isNew) { await loadNew(); return; }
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
