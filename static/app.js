// Tag every change made from the browser so card history can tell the UI from API/MCP callers.
(function(){
  const nativeFetch = window.fetch.bind(window);
  window.fetch = (url, opts) => {
    if (typeof url === 'string' && url.startsWith('/api/') && opts && opts.method && opts.method !== 'GET') {
      opts = Object.assign({}, opts, {headers: Object.assign({'X-Perkan-Source': 'ui'}, opts.headers || {})});
    }
    return nativeFetch(url, opts);
  };
})();
// Day of an ISO timestamp for display. Backfilled dates are midnight UTC, so show them as written;
// real timestamps show in the viewer's local time.
function fmtDay(iso){
  if(!iso) return '';
  if(iso.endsWith('T00:00:00Z')) return iso.slice(0, 10);
  return new Date(iso).toLocaleDateString('sv-SE');
}
// Compact duration of N minutes: 5m, 3h, 12d.
function fmtMinutes(mins){
  if(mins < 60) return mins + 'm';
  if(mins < 60 * 24) return Math.floor(mins / 60) + 'h';
  return Math.floor(mins / (60 * 24)) + 'd';
}
function fmtDateTime(iso){
  if(!iso) return '';
  if(iso.endsWith('T00:00:00Z')) return iso.slice(0, 10);
  return new Date(iso).toLocaleString('sv-SE').slice(0, 16);
}
let latestBoard = null;
// The project filter lives in the address bar as ?project=<name> on the board, list and sprints pages (this file
// loads on all three), so a reload keeps it and a copied URL opens already filtered.
function readProjectParam(){
  return new URLSearchParams(location.search).get('project') || null;
}
function writeProjectParam(name){
  const params = new URLSearchParams(location.search);
  if(name) params.set('project', name); else params.delete('project');
  const query = params.toString();
  try{ history.replaceState(null, '', location.pathname + (query ? '?' + query : '') + location.hash); }catch(e){ /* keep the filter in memory */ }
}
let activeProjectFilter = readProjectParam();
let cardTruncationEnabled = localStorage.getItem('cardTruncationEnabled') !== 'false';
// Cards the user flipped to the opposite of the global truncation mode. Kept in memory only: a reload or
// the header Truncate button puts every card back on the global mode.
const flippedCards = new Set();
function cardIsTruncated(id){ return cardTruncationEnabled !== flippedCards.has(id); }

// "Expand vertical" arrows pointing away from a centre line; collapse is the same with the arrows reversed.
function expandIconSvg(expand){
  const arrows = expand
    ? 'M8 6V2M5.5 4.5L8 2l2.5 2.5M8 10v4M5.5 11.5L8 14l2.5-2.5'
    : 'M8 2v4M5.5 3.5L8 6l2.5-2.5M8 14v-4M5.5 12.5L8 10l2.5 2.5';
  return `<svg class="expand-icon" viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 8h10"/><path d="${arrows}"/></svg>`;
}
function cardToggleLabel(truncated){ return truncated ? 'Expand this card' : 'Collapse this card'; }
let sprintOnlyEnabled = localStorage.getItem('sprintOnlyEnabled') === 'true';
// Card-type filter: two independent toggles, both on by default. Meeting cards (📅) and regular cards (☑)
// each show or hide; both off shows no cards. Older saved single-button modes migrate:
// 'only' -> regular off, 'hide' -> meetings off, and the oldest "Meetings only" = true -> regular off.
let showMeetings = true, showRegular = true;
(()=>{
  const m = localStorage.getItem('showMeetings'), r = localStorage.getItem('showRegular');
  if(m !== null || r !== null){ showMeetings = m !== 'false'; showRegular = r !== 'false'; return; }
  const old = localStorage.getItem('meetingsMode');
  if(old === 'only' || (old === null && localStorage.getItem('meetingsOnlyEnabled') === 'true')) showRegular = false;
  else if(old === 'hide') showMeetings = false;
})();
const meetingExcluded = card => !!(card && card.meeting) ? !showMeetings : !showRegular;
let draggedCardId = null;
let draggedCardColumnId = null;
async function failMessage(res, fallback){
  try { const body = await res.json(); if(body && body.error) return body.error; } catch(e) {}
  return fallback;
}
async function fetchBoard() {
  const res = await fetch('/api/board?include_hidden=true');
  latestBoard = await res.json();
  return latestBoard;
}

function hexToRgba(hex, alpha){
  // accepts #rrggbb or #rgb
  if(!hex) return '';
  hex = hex.replace('#','');
  if(hex.length === 3){
    hex = hex.split('').map(c=>c+c).join('');
  }
  const r = parseInt(hex.slice(0,2),16);
  const g = parseInt(hex.slice(2,4),16);
  const b = parseInt(hex.slice(4,6),16);
  return `rgba(${r},${g},${b},${alpha})`;
}

function sanitizeProjectColor(value){
  if(typeof value !== 'string'){
    return '#5b2e8a';
  }
  const trimmed = value.trim();
  if(/^#[0-9a-fA-F]{3}$/.test(trimmed) || /^#[0-9a-fA-F]{6}$/.test(trimmed)){
    return trimmed;
  }
  return '#5b2e8a';
}

function collectProjectCounts(board){
  const counts = new Map();
  if(!board || !Array.isArray(board.columns)){
    return counts;
  }
  board.columns.forEach(col => {
    if(col && col.hidden){
      return;
    }
    if(!Array.isArray(col.cards)) return;
    col.cards.forEach(card => {
      // with "Current sprint" on, only offer (and count) projects that have a card in the active sprint
      if(sprintOnlyEnabled && !(board.active_sprint && card && card.sprint === board.active_sprint)) return;
      if(meetingExcluded(card)) return;
      const projectName = card && card.project ? card.project.trim() : '';
      if(!projectName) return;
      counts.set(projectName, (counts.get(projectName) || 0) + 1);
    });
  });
  return counts;
}

// keep descriptions as plain escaped text — markdown/link parsing is intentionally disabled

let dropZonesVisible = false;

function makeDropZone(beforeOrder, afterOrder, colId, isSameCol){
  const zone = document.createElement('div');
  zone.className = 'drop-zone' + (isSameCol ? ' drop-zone-reorder' : '') + ' visible';
  if(isSameCol) zone.textContent = 'Drop here';
  if(beforeOrder !== null && !isNaN(beforeOrder)) zone.dataset.beforeOrder = beforeOrder;
  if(afterOrder !== null && !isNaN(afterOrder)) zone.dataset.afterOrder = afterOrder;
  zone.dataset.colId = colId;
  zone.addEventListener('dragover', e => { e.preventDefault(); zone.classList.add('dragover'); });
  zone.addEventListener('dragleave', () => zone.classList.remove('dragover'));
  zone.addEventListener('drop', async (e) => {
    e.preventDefault();
    e.stopPropagation();
    zone.classList.remove('dragover');
    hideDropZones();
    const id = e.dataTransfer.getData('text/plain') || e.dataTransfer.getData('text') || draggedCardId;
    if(!id) return;
    if(isSameCol){
      const before = zone.dataset.beforeOrder !== undefined ? parseFloat(zone.dataset.beforeOrder) : null;
      const after = zone.dataset.afterOrder !== undefined ? parseFloat(zone.dataset.afterOrder) : null;
      let newOrder;
      if(before === null && after === null) newOrder = 1000000;
      else if(before === null) newOrder = parseFloat(zone.dataset.afterOrder) - 1000000;
      else if(after === null) newOrder = parseFloat(zone.dataset.beforeOrder) + 1000000;
      else newOrder = (parseFloat(zone.dataset.beforeOrder) + parseFloat(zone.dataset.afterOrder)) / 2;
      const res = await fetch('/api/card/' + id, {
        method: 'PUT',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({order: newOrder})
      });
      if(!res.ok){ alert('Unable to reorder card. Please try again.'); render(); return; }
    } else {
      const res = await fetch('/api/card/' + id, {
        method: 'PUT',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({column: colId})
      });
      if(!res.ok){ alert(await failMessage(res, 'Unable to move card. Please try again.')); render(); return; }
    }
    draggedCardId = null;
    draggedCardColumnId = null;
    render();
  });
  return zone;
}

function showDropZones(){
  if(dropZonesVisible) return;
  dropZonesVisible = true;
  document.querySelectorAll('.card-list').forEach(list => {
    const colEl = list.closest('[data-column]');
    const colId = colEl ? colEl.dataset.column : null;
    if(colId && colId === draggedCardColumnId){
      if(list.querySelector('.drop-zone')) return;
      // origin column: zones at top, between all cards (including placeholder), and at bottom
      const cards = Array.from(list.querySelectorAll('.card'));
      if(cards.length === 0){
        list.prepend(makeDropZone(null, null, colId, true));
      } else {
        list.prepend(makeDropZone(null, parseFloat(cards[0].dataset.order), colId, true));
        for(let i = 0; i < cards.length - 1; i++){
          const z = makeDropZone(
            parseFloat(cards[i].dataset.order),
            parseFloat(cards[i+1].dataset.order),
            colId, true
          );
          cards[i].insertAdjacentElement('afterend', z);
        }
        list.appendChild(makeDropZone(parseFloat(cards[cards.length-1].dataset.order), null, colId, true));
      }
    } else if(colEl && !colEl.querySelector('.drop-zone-overlay')){
      // foreign column: semi-transparent overlay covering the whole column
      const zone = document.createElement('div');
      zone.className = 'drop-zone drop-zone-overlay visible';
      zone.textContent = 'Move here';
      zone.addEventListener('dragover', e => { e.preventDefault(); zone.classList.add('dragover'); });
      zone.addEventListener('dragleave', () => zone.classList.remove('dragover'));
      zone.addEventListener('drop', async (e) => {
        e.preventDefault();
        e.stopPropagation();
        zone.classList.remove('dragover');
        hideDropZones();
        const id = e.dataTransfer.getData('text/plain') || e.dataTransfer.getData('text') || draggedCardId;
        if(!id) return;
        const res = await fetch('/api/card/' + id, {
          method: 'PUT',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({column: colId})
        });
        if(!res.ok){ alert(await failMessage(res, 'Unable to move card. Please try again.')); render(); return; }
        draggedCardId = null;
        draggedCardColumnId = null;
        render();
      });
      colEl.appendChild(zone);
    }
  });
}

function hideDropZones(){
  if(!dropZonesVisible) return;
  dropZonesVisible = false;
  document.querySelectorAll('.drop-zone').forEach(zone => zone.remove());
}

const linkPreview = document.createElement('div');
linkPreview.id = 'cardLinkPreview';
linkPreview.className = 'card-link-popup hidden';
document.body.appendChild(linkPreview);

let linkPreviewHideTimer = null;

function cancelLinkPreviewHide(){
  if(linkPreviewHideTimer){
    clearTimeout(linkPreviewHideTimer);
    linkPreviewHideTimer = null;
  }
}

function hideLinkPreviewImmediate(){
  cancelLinkPreviewHide();
  if(!linkPreview.classList.contains('hidden')){
    linkPreview.classList.add('hidden');
  }
}

function scheduleLinkPreviewHide(){
  cancelLinkPreviewHide();
  linkPreviewHideTimer = setTimeout(()=>{
    linkPreview.classList.add('hidden');
  }, 120);
}

function showLinkPreview(links, anchorEl){
  if(!Array.isArray(links) || !links.length){
    hideLinkPreviewImmediate();
    return;
  }
  cancelLinkPreviewHide();
  const items = links.map(link => {
    const safeText = escapeHtml((link && (link.text || link.url)) || 'Link');
    const safeUrl = escapeHtml((link && link.url) || '#');
    return `<li><a href="${safeUrl}" target="_blank" rel="noopener noreferrer">${safeText}</a></li>`;
  }).join('');
  linkPreview.innerHTML = `<ul>${items}</ul>`;
  const rect = anchorEl.getBoundingClientRect();
  linkPreview.style.top = `${window.scrollY + rect.bottom + 6}px`;
  linkPreview.style.left = `${window.scrollX + rect.left}px`;
  linkPreview.classList.remove('hidden');
}

linkPreview.addEventListener('mouseenter', cancelLinkPreviewHide);
linkPreview.addEventListener('mouseleave', scheduleLinkPreviewHide);

const projectPreview = document.createElement('div');
projectPreview.id = 'projectPreview';
projectPreview.className = 'project-info-popup hidden';
document.body.appendChild(projectPreview);

let projectPreviewHideTimer = null;

function cancelProjectPreviewHide(){
  if(projectPreviewHideTimer){
    clearTimeout(projectPreviewHideTimer);
    projectPreviewHideTimer = null;
  }
}

function hideProjectPreviewImmediate(){
  cancelProjectPreviewHide();
  if(!projectPreview.classList.contains('hidden')){
    projectPreview.classList.add('hidden');
  }
}

function scheduleProjectPreviewHide(){
  cancelProjectPreviewHide();
  projectPreviewHideTimer = setTimeout(()=>{
    projectPreview.classList.add('hidden');
  }, 120);
}

function showProjectPreview(projectDetails, anchorEl){
  if(!projectDetails){
    hideProjectPreviewImmediate();
    return;
  }
  cancelProjectPreviewHide();
  const rawName = projectDetails.name || '';
  const projectName = escapeHtml(rawName || 'Untitled project');
  const projectColor = escapeHtml(projectDetails.color || '#5b2e8a');
  projectPreview.dataset.project = rawName;
  projectPreview.innerHTML = `
    <div class="project-preview-top">
      <span class="project-preview-dot" style="background:${projectColor};"></span>
      <div class="project-preview-text">
        <div class="project-preview-name">${projectName}</div>
        <div class="project-preview-color">${projectColor}</div>
      </div>
      <button type="button" class="project-preview-edit" title="Edit project">✏️</button>
    </div>
  `;
  const rect = anchorEl.getBoundingClientRect();
  projectPreview.style.top = `${window.scrollY + rect.bottom + 6}px`;
  projectPreview.style.left = `${window.scrollX + rect.left}px`;
  projectPreview.classList.remove('hidden');
}

projectPreview.addEventListener('mouseenter', cancelProjectPreviewHide);
projectPreview.addEventListener('mouseleave', scheduleProjectPreviewHide);
projectPreview.addEventListener('click', (e) => {
  if(e.target.closest('.project-preview-edit')){
    const projectName = projectPreview.dataset.project || '';
    hideProjectPreviewImmediate();
    window.location.href = '/settings?tab=projects&project=' + encodeURIComponent(projectName);
  }
});

// Tag chips for a card: shared by the board, the list and the sprints page (they all load app.js).
function tagChipsHtml(tags) {
  if (!Array.isArray(tags) || !tags.length) return '';
  return '<div class="card-tags">' + tags.map(t => `<span class="tag-chip" title="Tag: ${escapeHtml(t)}">${escapeHtml(t)}</span>`).join('') + '</div>';
}

// The tags box holds a comma-separated list; the server lower-cases, trims and drops repeats.
function createCardElement(card, projectMap, working) {
  const linkCount = Array.isArray(card.links) ? card.links.length : 0;
  const projectName = card.project || '';
  const assignee = card.assignee || '';
  const projectDetails = projectMap && projectMap.get(projectName);
  const projectColor = projectDetails && projectDetails.color ? projectDetails.color : null;
  const el = document.createElement('div');
  const truncated = cardIsTruncated(card.id);
  el.className = 'card' + (truncated ? ' card-truncated' : '') + (flippedCards.has(card.id) ? ' card-flipped' : '');
  el.draggable = true;
  el.dataset.id = card.id;
  el.dataset.order = card.order !== undefined ? card.order : 0;
  el.innerHTML = `
    <div class="card-head">
      ${card.meeting ? `<div class="card-meeting" title="This card is a meeting on the calendar" aria-label="Meeting">📅</div>` : ''}
      ${card.outlier ? `<div class="card-outlier" title="Outlier: its minutes worked are skipped in estimates" aria-label="Outlier">⚠</div>` : ''}
      <div class="card-title">${escapeHtml(card.title)}</div>
    </div>
    <div class="card-desc">${escapeHtmlWithBr(card.description || '')}</div>
    ${tagChipsHtml(card.tags)}
    <div class="card-footer">
      <div class="card-footer-left">
        ${linkCount > 0 ? `<div class="card-links" title="${linkCount} link${linkCount!==1?'s':''}">🔗 ${linkCount}</div>` : ''}
        ${card.work_minutes !== undefined ? `<div class="card-age" title="Total time worked (time in columns that count as work). In this column since ${fmtDateTime(card.column_since)}">⏱ ${fmtMinutes(card.work_minutes)}</div>` : ''}
        ${card.close_at ? `<div class="card-closes" title="Closes automatically at ${fmtDateTime(card.close_at)}">⏲ closes ${fmtDateTime(card.close_at)}</div>` : ''}
        ${card.added_after_start ? `<div class="card-added" title="Added to its sprint after the sprint started${card.added_to_sprint_at ? ' (' + fmtDateTime(card.added_to_sprint_at) + ')' : ''}">＋ added mid-sprint</div>` : ''}
      </div>
      <div class="card-footer-center">
        ${projectName || assignee ? `
          <div class="card-footer-center-meta">
            ${projectName ? `<div class="card-project" title="Project: ${escapeHtml(projectName)}">${escapeHtml(projectName)}</div>` : ''}
            ${assignee ? `<div class="card-assignee" title="Assignee: ${escapeHtml(assignee)}">👤 ${escapeHtml(assignee)}</div>` : ''}
          </div>
        ` : ''}
      </div>
      <div class="card-footer-right">
        ${working ? `<button type="button" class="card-backdate" title="I started earlier: move this card's start back by some minutes" aria-label="Back-date the start of this card">⏪</button>` : ''}
        <a class="card-open edit" href="/card/${encodeURIComponent(card.id)}" draggable="false" title="Edit card: opens its page" aria-label="Edit this card on its page">✏️</a>
        <button type="button" class="card-actions" title="Card actions: duplicate, split, merge, delete" aria-label="Card actions">⋯</button>
        <button type="button" class="card-toggle" title="${cardToggleLabel(truncated)}" aria-label="${cardToggleLabel(truncated)}">${expandIconSvg(truncated)}</button>
      </div>
    </div>
  `;

  const cardColor = projectColor || card.color || '#5b2e8a';
  el.style.borderColor = readableOnDark(cardColor, 3);
  el.style.borderWidth = '2px';
  el.style.backgroundColor = hexToRgba(cardColor, 0.06);
  if(projectColor){
    el.style.setProperty('--project-pill-border', readableOnDark(projectColor, 3));
    el.style.setProperty('--project-pill-text', readableOnDark(projectColor));
    el.style.setProperty('--project-pill-bg', hexToRgba(projectColor, 0.12));
  } else {
    el.style.removeProperty('--project-pill-border');
    el.style.removeProperty('--project-pill-text');
    el.style.removeProperty('--project-pill-bg');
  }

  el.addEventListener('dragstart', (e) => {
    draggedCardId = card.id;
    const colEl = el.closest('[data-column]');
    draggedCardColumnId = colEl ? colEl.dataset.column : null;
    e.dataTransfer.setData('text/plain', card.id);
    e.dataTransfer.setData('text', card.id);
    e.dataTransfer.effectAllowed = 'move';
    setTimeout(() => {
      el.classList.add('dragging');
      el.addEventListener('dragover', (e2) => { e2.preventDefault(); el.classList.add('dragover-placeholder'); });
      el.addEventListener('dragleave', () => el.classList.remove('dragover-placeholder'));
      el.addEventListener('drop', (e2) => {
        e2.preventDefault();
        e2.stopPropagation();
        el.classList.remove('dragover-placeholder');
        hideDropZones();
        draggedCardId = null;
        draggedCardColumnId = null;
        render();
      });
      showDropZones();
    }, 0);
  });
  el.addEventListener('dragend', () => {
    el.classList.remove('dragging');
    el.classList.remove('dragover-placeholder');
    draggedCardId = null;
    draggedCardColumnId = null;
    hideDropZones();
  });

  const backdateBtn = el.querySelector('.card-backdate');
  if(backdateBtn){
    backdateBtn.addEventListener('click', async (ev) => {
      ev.stopPropagation();
      const answer = window.prompt('I started earlier. How many minutes before the recorded start should "' + card.title + '" start?', '');
      if(answer === null || answer.trim() === '') return;
      const minutes = Number(answer);
      if(!isFinite(minutes) || minutes <= 0){ alert('Enter a number of minutes greater than 0.'); return; }
      const res = await fetch('/api/card/' + encodeURIComponent(card.id) + '/backdate', {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({minutes})});
      if(!res.ok){ alert(await failMessage(res, 'Unable to back-date the card.')); return; }
      render();
    });
  }

  el.querySelector('.card-toggle').addEventListener('click', (ev) => {
    ev.stopPropagation();
    if(flippedCards.has(card.id)) flippedCards.delete(card.id); else flippedCards.add(card.id);
    const nowTruncated = cardIsTruncated(card.id);
    el.classList.toggle('card-truncated', nowTruncated);
    el.classList.toggle('card-flipped', flippedCards.has(card.id));
    const toggle = ev.currentTarget;
    toggle.innerHTML = expandIconSvg(nowTruncated);
    toggle.title = cardToggleLabel(nowTruncated);
    toggle.setAttribute('aria-label', cardToggleLabel(nowTruncated));
  });

  el.querySelector('.card-open').addEventListener('click', (ev) => { ev.stopPropagation(); });
  el.querySelector('.card-actions').addEventListener('click', async (ev) => {
    ev.stopPropagation();
    await openCardActions(card);
  });

  const projectBadge = el.querySelector('.card-project');
  if(projectBadge && projectName){
    projectBadge.addEventListener('mouseenter', () => {
      const previewDetails = projectDetails || {name: projectName, color: projectColor || card.color || '#5b2e8a'};
      showProjectPreview(previewDetails, projectBadge);
    });
    projectBadge.addEventListener('mouseleave', () => {
      scheduleProjectPreviewHide();
    });
  }

  const linkBadge = el.querySelector('.card-links');
  if(linkBadge){
    linkBadge.addEventListener('mouseenter', () => {
      showLinkPreview(card.links, linkBadge);
    });
    linkBadge.addEventListener('mouseleave', () => {
      scheduleLinkPreviewHide();
    });
  }
  return el;
}

function escapeHtml(s){
  return s.replace(/[&<>"']/g, function(m){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;','\'':'&#39;'}[m];});
}

function escapeHtmlWithBr(s){
  const escaped = escapeHtml(s);
  return escaped.replace(/\n/g, '<br />');
}

function renderProjectFilters(board, projectMap){
  const container = document.getElementById('projectFilters');
  if(!container){
    return;
  }
  const projectCounts = collectProjectCounts(board);
  if(activeProjectFilter && !projectCounts.has(activeProjectFilter)){
    activeProjectFilter = null;
    writeProjectParam(null);
  }
  container.innerHTML = '';
  if(projectCounts.size === 0){
    const placeholder = document.createElement('div');
    placeholder.className = 'project-filters-empty';
    placeholder.textContent = 'Tag tasks with a project to enable filtering.';
    container.appendChild(placeholder);
    return;
  }

  const seen = new Set();
  const orderedNames = [];
  if(Array.isArray(board.projects)){
    board.projects.forEach(proj => {
      const name = proj && proj.name ? proj.name.trim() : '';
      if(name && projectCounts.has(name) && !seen.has(name)){
        orderedNames.push(name);
        seen.add(name);
      }
    });
  }
  projectCounts.forEach((_, name) => {
    if(!seen.has(name)){
      orderedNames.push(name);
      seen.add(name);
    }
  });

  orderedNames.forEach(name => {
    const count = projectCounts.get(name) || 0;
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'project-filter-pill' + (activeProjectFilter === name ? ' active' : '');
    button.dataset.project = name;
    button.setAttribute('aria-pressed', activeProjectFilter === name ? 'true' : 'false');

    const projectDetails = projectMap ? projectMap.get(name) : null;
    const baseColor = projectDetails && projectDetails.color ? projectDetails.color : '#5b2e8a';
    const safeColor = sanitizeProjectColor(baseColor);

    const dot = document.createElement('span');
    dot.className = 'project-filter-pill-dot';
    dot.style.backgroundColor = readableOnDark(safeColor, 3);

    const label = document.createElement('span');
    label.className = 'project-filter-pill-label';
    label.textContent = `${name} (${count})`;

    button.appendChild(dot);
    button.appendChild(label);

    button.addEventListener('click', () => {
      activeProjectFilter = activeProjectFilter === name ? null : name;
      writeProjectParam(activeProjectFilter);
      render({useLatest: true});
    });

    container.appendChild(button);
  });
}

async function render(options = {}){
  if(!document.getElementById('board')) return;   // the sprints and list pages reuse this file's dialogs, not the board
  const useLatest = !!options.useLatest;
  const board = useLatest && latestBoard ? latestBoard : await fetchBoard();
  const boardEl = document.getElementById('board');
  const projectMap = new Map();
  if(Array.isArray(board.projects)){
    board.projects.forEach(proj => {
      if(proj && proj.name){
        projectMap.set(proj.name, proj);
      }
    });
  }

  renderProjectFilters(board, projectMap);

  hideDropZones();
  hideLinkPreviewImmediate();
  hideProjectPreviewImmediate();
  boardEl.innerHTML = '';
  let lastSlot = null;    // the last element placed straight on the board: a column, or a stack of columns
  let lastGroup = 0;      // stack group of the last visible column (0 = not stacked); only equal groups share a slot
  let lastStacked = false; // whether the last visible column is stacked (so the next stacked one joins it)
  let stackEl = null;     // the stack wrapper when lastSlot already holds a stack
  for(const col of board.columns){
    if(col.hidden){
      continue;
    }
    const cardsInColumn = Array.isArray(col.cards) ? col.cards : [];
    const filtering = !!activeProjectFilter || sprintOnlyEnabled || !showMeetings || !showRegular;
    const visibleCards = !filtering
      ? cardsInColumn
      : cardsInColumn.filter(card => {
          if(sprintOnlyEnabled && !(board.active_sprint && card && card.sprint === board.active_sprint)){
            return false;
          }
          if(meetingExcluded(card)) return false;
          if(activeProjectFilter){
            const projectName = card && card.project ? card.project.trim() : '';
            return projectName === activeProjectFilter;
          }
          return true;
        });
    const colEl = document.createElement('div');
    colEl.className = 'column';
    colEl.dataset.column = col.id;

    // apply color styling
    const outline = col.color || '#e0e0e0';
    colEl.style.borderColor = readableOnDark(outline, 3);
    colEl.style.borderWidth = '2px';
    colEl.style.backgroundColor = hexToRgba(outline, 0.06);

    const header = document.createElement('div');
    header.className = 'col-header';
    const visibleCount = visibleCards.length;
    const totalCount = cardsInColumn.length;
    const countLabel = filtering ? `${visibleCount}/${totalCount || 0}` : `${visibleCount}`;
    header.textContent = `${col.title} (${countLabel})`;
    colEl.appendChild(header);

    const list = document.createElement('div');
    list.className = 'card-list';
    list.addEventListener('dragover', (e)=>{e.preventDefault();});
    list.addEventListener('drop', async (e)=>{
      e.preventDefault();
      hideDropZones();
      // same-column reorders are handled by the individual drop zones
      if(col.id === draggedCardColumnId) return;
      const id = e.dataTransfer.getData('text/plain') || e.dataTransfer.getData('text') || draggedCardId;
      if(!id){
        return;
      }
      const res = await fetch('/api/card/' + id, {
        method: 'PUT',
        headers: {'Content-Type':'application/json'},
        body: JSON.stringify({column: col.id})
      });
      if(!res.ok){
        alert(await failMessage(res, 'Unable to move card. Please try again.'));
        return;
      }
      draggedCardId = null;
      draggedCardColumnId = null;
      render();
    });

    const sortedCards = [...visibleCards].sort((a, b) => (a.order ?? 0) - (b.order ?? 0));
    for(const card of sortedCards){
      list.appendChild(createCardElement(card, projectMap, !!col.counts_as_work));
    }

    colEl.appendChild(list);

    // per-column add button (bottom-right)
    const addBtn = document.createElement('button');
    addBtn.className = 'col-add';
    addBtn.title = 'Add card';
    addBtn.textContent = '+';
    addBtn.addEventListener('click', ()=>{
      location.href = '/card/new?column=' + encodeURIComponent(col.id) + (readProjectParam() ? '&project=' + encodeURIComponent(readProjectParam()) : '');
    });
    colEl.appendChild(addBtn);

    if(col.stacked && lastSlot && lastStacked && (col.stack_group || 1) === lastGroup){
      // stacked columns that sit next to each other share one horizontal slot (hidden columns are skipped)
      if(!stackEl){
        stackEl = document.createElement('div');
        stackEl.className = 'column-stack';
        boardEl.replaceChild(stackEl, lastSlot);
        stackEl.appendChild(lastSlot);
        lastSlot = stackEl;
      }
      stackEl.appendChild(colEl);
    } else {
      boardEl.appendChild(colEl);
      lastSlot = colEl;
      stackEl = null;
    }
    lastStacked = !!col.stacked;
    lastGroup = col.stack_group || 1;
  }

}

// Global add removed: use per-column + buttons to add cards.

const sprintOnlyBtn = document.getElementById('sprintOnlyBtn');
if(sprintOnlyBtn && document.getElementById('board')){
  const syncSprintOnlyBtn = ()=>{
    setMenuToggle(sprintOnlyBtn, !sprintOnlyEnabled);   // on = all sprints, off = the current sprint only
  };
  syncSprintOnlyBtn();
  sprintOnlyBtn.addEventListener('click', ()=>{
    sprintOnlyEnabled = !sprintOnlyEnabled;
    localStorage.setItem('sprintOnlyEnabled', sprintOnlyEnabled);
    syncSprintOnlyBtn();
    render({useLatest: true});
  });
}

// Two toggle buttons: each shows or hides one card type.
if(document.getElementById('board')){
  [
    {id: 'showMeetingsBtn', key: 'showMeetings', get: ()=>showMeetings, set: v=>{ showMeetings = v; }},
    {id: 'showRegularBtn', key: 'showRegular', get: ()=>showRegular, set: v=>{ showRegular = v; }}
  ].forEach(t => {
    const btn = document.getElementById(t.id);
    if(!btn) return;
    const sync = ()=> setMenuToggle(btn, t.get());
    sync();
    btn.addEventListener('click', ()=>{
      t.set(!t.get());
      try{ localStorage.setItem(t.key, String(t.get())); }catch(e){}
      sync();
      render({useLatest: true});
    });
  });
}

// The header switch "Description": on while cards are shown in full, off while they are truncated.
function setTruncateBtnLabel(){
  const btn = document.getElementById('truncateBtn');
  const icon = btn && btn.querySelector('.mi-icon');
  if(icon) icon.innerHTML = expandIconSvg(true);
  syncTruncateMenu(cardTruncationEnabled);
}

const truncateBtn = document.getElementById('truncateBtn');
if(truncateBtn){
  // Only attach listener if we're on the board view (boardEl exists)
  const boardEl = document.getElementById('board');
  if (boardEl) {
    truncateBtn.addEventListener('click', ()=>{
      cardTruncationEnabled = !cardTruncationEnabled;
      flippedCards.clear();                      // the global mode wins again for every card
      localStorage.setItem('cardTruncationEnabled', cardTruncationEnabled);
      setTruncateBtnLabel();
      render({useLatest: true});
    });
  }
}

// Card actions dialog: what can be done with a card (open it, copy its link, duplicate, split, merge, delete).
// Editing a card's fields happens on its page (/card/<id>); a new card starts from /card/new.
const cardActionsModal = document.createElement('div');
cardActionsModal.id = 'cardActionsModal';
cardActionsModal.className = 'modal hidden';
cardActionsModal.innerHTML = `
  <div class="modal-backdrop"></div>
  <div class="modal-content">
    <h2>Card actions</h2>
    <p id="cardActionsTitle" class="card-actions-title"></p>
    <div class="modal-actions card-actions-list">
      <a id="cardActionOpen" class="view-link" href="#" title="Open this card as its own page, where its fields are edited">↗ Open page</a>
      <button id="cardActionCopyLink" type="button" title="Copy the direct link to this card">🔗 Copy link</button>
      <button id="cardActionDuplicate" type="button">Duplicate</button>
      <button id="cardActionSplit" type="button" title="Split this task into two">Split</button>
      <button id="cardActionMerge" type="button" title="Merge this task into another card in the same column">Merge into…</button>
      <button id="cardActionDelete" type="button" class="delete-btn">Delete</button>
      <button id="cardActionClose" type="button">Close</button>
    </div>
  </div>
`;
document.body.appendChild(cardActionsModal);

let actionsCard = null;
function actionsColumn(){ return cardActionsModal.dataset.column || ''; }
let mergePanel = null;
function resetMergePanel(){
  if(mergePanel){ mergePanel.remove(); mergePanel = null; }
}

async function openCardActions(card){
  if(!latestBoard) await fetchBoard();
  actionsCard = card;
  cardActionsModal.dataset.cardId = card.id;
  const col = (latestBoard.columns || []).find(c => (c.cards || []).some(x => x.id === card.id));
  cardActionsModal.dataset.column = card.column || (col ? col.id : '');
  resetMergePanel();
  document.getElementById('cardActionsTitle').textContent = card.title || 'Card actions';
  document.getElementById('cardActionOpen').href = '/card/' + encodeURIComponent(card.id);
  cardActionsModal.classList.remove('hidden');
}
function closeCardActions(){
  cardActionsModal.classList.add('hidden');
  document.dispatchEvent(new Event('cardEditClosed'));   // pages without a board (sprints) reload on this
}

document.addEventListener('click', (e)=>{
  if(e.target.classList.contains('modal-backdrop') && cardActionsModal.contains(e.target)) closeCardActions();
});
document.getElementById('cardActionClose').addEventListener('click', ()=>{ closeCardActions(); });
document.getElementById('cardActionCopyLink').addEventListener('click', (ev)=>{
  PerkanCard.copyLink(ev.currentTarget, location.origin + '/card/' + encodeURIComponent(cardActionsModal.dataset.cardId));
});
document.getElementById('cardActionDelete').addEventListener('click', async ()=>{
  if(!await PerkanCard.remove(cardActionsModal.dataset.cardId)) return;
  closeCardActions();
  if(document.getElementById('board')) render();
});
document.getElementById('cardActionDuplicate').addEventListener('click', async ()=>{
  const card = actionsCard;
  const copy = await PerkanCard.duplicate({
    title: card.title, description: card.description || '', links: card.links || [], project: card.project || '',
    assignee: card.assignee || '', tags: (card.tags || []).join(', '),
  }, actionsColumn());
  if(copy) location.href = '/card/' + encodeURIComponent(copy.id);   // the copy opens on its page, ready to edit
});
// "Merge into…" uses the same panel as the card page; its target search is limited to the card's column.
// The panel is built for the open card (and rebuilt whenever another is opened), under the action buttons.
document.getElementById('cardActionMerge').addEventListener('click', ()=>{
  if(!mergePanel){
    const btn = document.createElement('button');   // the panel wants a toggle; the dialog's own button is the real one
    mergePanel = PerkanMerge.buildMergePanel(btn, {
      cardId: cardActionsModal.dataset.cardId,
      getColumn: actionsColumn,
      onMerged: () => { closeCardActions(); if(document.getElementById('board')) render(); },
    });
    cardActionsModal.querySelector('.modal-actions').after(mergePanel);
    mergePanel.hidden = false;
    mergePanel.querySelector('input').focus();
    return;
  }
  mergePanel.hidden = !mergePanel.hidden;
  if(!mergePanel.hidden) mergePanel.querySelector('input').focus();
});
// Split opens the shared dialog (also used by the card page) over the board.
document.getElementById('cardActionSplit').addEventListener('click', async ()=>{
  const card = actionsCard;
  const board = await fetchBoard();
  const fresh = board.columns.flatMap(c => c.cards || []).find(c => c.id === card.id);
  if(!fresh) return alert('Could not find card');
  const col = board.columns.find(c => (c.cards || []).some(x => x.id === card.id));
  closeCardActions();
  PerkanCard.openSplit(fresh, {columnId: col ? col.id : null, projects: board.projects || [], onDone: () => { if(document.getElementById('board')) render(); }});
});

// keyboard: ESC closes modals
document.addEventListener('keydown', (e)=>{
  if(e.key === 'Escape'){
    if(!cardActionsModal.classList.contains('hidden')) closeCardActions();
    PerkanCard.closeSplit();
  }
});

// Apply initial truncation state to button
setTruncateBtnLabel();

// Initial render (only on board view page)
const boardEl = document.getElementById('board');
if(boardEl){
  render();
}

// Auto repaint: every 15s re-fetch the board and repaint if something changed
// elsewhere (MCP tools, another tab). Skips while the tab is hidden, while a
// card is being dragged, or while any modal/dropdown is open, and keeps scroll.
const AUTO_REPAINT_INTERVAL_MS = 15000;
let autoRepaintInFlight = false;

function autoRepaintBusy(){
  if(document.visibilityState !== 'visible') return true;
  if(draggedCardId || (typeof listDraggedCardId !== 'undefined' && listDraggedCardId)) return true;
  if(document.querySelector('.modal:not(.hidden), .split-modal:not(.hidden), .project-picker-dropdown:not(.hidden)')) return true;
  const ae = document.activeElement;
  if(ae && ['INPUT','TEXTAREA','SELECT'].includes(ae.tagName)) return true;
  return false;
}

function captureScrollState(){
  const state = {win: [window.scrollX, window.scrollY], cols: {}, board: null, list: null};
  const boardEl = document.getElementById('board');
  if(boardEl) state.board = boardEl.scrollLeft;
  const listEl = document.getElementById('listView');
  if(listEl) state.list = listEl.scrollTop;
  document.querySelectorAll('.column').forEach(c => {
    const l = c.querySelector('.card-list');
    if(l) state.cols[c.dataset.column] = l.scrollTop;
  });
  return state;
}

function restoreScrollState(state){
  const boardEl = document.getElementById('board');
  if(boardEl && state.board !== null) boardEl.scrollLeft = state.board;
  const listEl = document.getElementById('listView');
  if(listEl && state.list !== null) listEl.scrollTop = state.list;
  document.querySelectorAll('.column').forEach(c => {
    const l = c.querySelector('.card-list');
    if(l && state.cols[c.dataset.column] !== undefined) l.scrollTop = state.cols[c.dataset.column];
  });
  window.scrollTo(state.win[0], state.win[1]);
}

async function autoRepaint(){
  if(autoRepaintInFlight || autoRepaintBusy()) return;
  const isList = !!document.getElementById('listView');
  if(!isList && !document.getElementById('board')) return;
  autoRepaintInFlight = true;
  try{
    const prev = JSON.stringify(isList ? listLatestBoard : latestBoard);
    const next = isList ? await listFetchBoard() : await fetchBoard();
    // state may have changed while the fetch was in flight
    if(autoRepaintBusy() || JSON.stringify(next) === prev) return;
    const scroll = captureScrollState();
    if(isList) await listRender({useLatest: true}); else await render({useLatest: true});
    restoreScrollState(scroll);
  }catch(err){
    console.warn('Auto repaint failed', err);
  }finally{
    autoRepaintInFlight = false;
  }
}

setInterval(autoRepaint, AUTO_REPAINT_INTERVAL_MS);
document.addEventListener('visibilitychange', () => {
  if(document.visibilityState === 'visible') autoRepaint();
});
