"""SQLite storage for PerKan.

Every request opens its own connection. Writers use BEGIN IMMEDIATE, so a
read-modify-write is atomic across threads *and* gunicorn worker processes
(WAL mode lets readers keep going while a writer holds the lock).

Card ordering: every card has one globally unique `ord` value. A column shows
its cards sorted by `ord`; the list view sorts all cards by it. Moving a card
to another column never touches `ord`, so cards keep their relative position
across columns. Reordering changes only the moved card's value, and only as
far as needed to land between its new neighbours.
"""
import json
import logging
import os
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

DATA_DIR = os.environ.get('PERKAN_DATA_DIR') or os.path.join(os.path.dirname(__file__), 'data')
DB_FILE = os.path.join(DATA_DIR, 'perkan.db')
LEGACY_JSON = os.path.join(DATA_DIR, 'kanban.json')

SCHEMA_VERSION = 22
ORDER_STEP = 1_000_000.0
MIN_GAP = 1e-3   # below this, neighbouring order values are renumbered to make room

SCHEMA = """
CREATE TABLE IF NOT EXISTS columns (
    id       TEXT PRIMARY KEY,
    title    TEXT NOT NULL,
    color    TEXT NOT NULL,
    hidden   INTEGER NOT NULL DEFAULT 0,
    position INTEGER NOT NULL,
    is_done  INTEGER NOT NULL DEFAULT 0,
    is_current_done INTEGER NOT NULL DEFAULT 0,
    stacked INTEGER NOT NULL DEFAULT 0,
    stack_group INTEGER NOT NULL DEFAULT 1,
    counts_as_work INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS projects (
    name      TEXT PRIMARY KEY,
    color     TEXT NOT NULL,
    repo_path TEXT NOT NULL DEFAULT '',
    repo_url  TEXT NOT NULL DEFAULT '',
    notes     TEXT NOT NULL DEFAULT '',
    links     TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS sprints (
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    goal       TEXT NOT NULL DEFAULT '',
    start_date TEXT,
    end_date   TEXT NOT NULL,
    state      TEXT NOT NULL DEFAULT 'planned',
    started_at TEXT,
    closed_at  TEXT,
    committed  INTEGER,
    completed  INTEGER,
    carried    INTEGER,
    added      INTEGER
);
CREATE TABLE IF NOT EXISTS cards (
    id          TEXT PRIMARY KEY,
    column_id   TEXT NOT NULL REFERENCES columns(id) ON DELETE CASCADE,
    title       TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    project     TEXT,
    assignee    TEXT,
    color       TEXT NOT NULL,
    ord         REAL NOT NULL,
    created_at  TEXT,
    sprint_id   TEXT REFERENCES sprints(id) ON DELETE SET NULL,
    meeting     INTEGER NOT NULL DEFAULT 0,
    outlier     INTEGER NOT NULL DEFAULT 0,
    original_estimate INTEGER,
    final_estimate    INTEGER,
    estimate_source   TEXT,
    original_locked   INTEGER NOT NULL DEFAULT 0,
    close_at          TEXT
);
CREATE INDEX IF NOT EXISTS idx_cards_column_ord ON cards(column_id, ord);
CREATE INDEX IF NOT EXISTS idx_cards_ord ON cards(ord);
CREATE TABLE IF NOT EXISTS card_links (
    card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    idx     INTEGER NOT NULL,
    text    TEXT NOT NULL,
    url     TEXT NOT NULL,
    PRIMARY KEY (card_id, idx)
);
CREATE TABLE IF NOT EXISTS card_tags (
    card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    idx     INTEGER NOT NULL,
    tag     TEXT NOT NULL,
    PRIMARY KEY (card_id, idx),
    UNIQUE (card_id, tag)
);
CREATE INDEX IF NOT EXISTS idx_card_tags_tag ON card_tags(tag);
CREATE TABLE IF NOT EXISTS card_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    card_id     TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    from_column TEXT,
    to_column   TEXT NOT NULL,
    at          TEXT NOT NULL,
    source      TEXT NOT NULL DEFAULT 'api'
);
CREATE INDEX IF NOT EXISTS idx_card_history_card ON card_history(card_id, id);
CREATE TABLE IF NOT EXISTS card_sprint_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    card_id     TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    from_sprint TEXT,
    to_sprint   TEXT,
    at          TEXT NOT NULL,
    source      TEXT NOT NULL DEFAULT 'api'
);
CREATE INDEX IF NOT EXISTS idx_card_sprint_history_card ON card_sprint_history(card_id, id);
CREATE TABLE IF NOT EXISTS card_merged_activity (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    card_id           TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    kind              TEXT NOT NULL,
    from_value        TEXT,
    to_value          TEXT,
    at                TEXT NOT NULL,
    source            TEXT NOT NULL DEFAULT 'api',
    merged_from_id    TEXT NOT NULL,
    merged_from_title TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_card_merged_activity_card ON card_merged_activity(card_id, at);
CREATE TABLE IF NOT EXISTS card_notes (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    at      TEXT NOT NULL,
    text    TEXT NOT NULL,
    source  TEXT NOT NULL DEFAULT 'api',
    edited_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_card_notes_card ON card_notes(card_id, id);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS holidays (
    date  TEXT PRIMARY KEY,
    label TEXT NOT NULL DEFAULT ''
);
"""


def _connect():
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_FILE, timeout=30, isolation_level=None)  # we manage transactions
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA busy_timeout = 30000')
    conn.execute('PRAGMA foreign_keys = ON')
    conn.execute('PRAGMA journal_mode = WAL')
    conn.execute('PRAGMA synchronous = NORMAL')
    conn.create_function('pylower', 1, lambda s: (s or '').lower(), deterministic=True)
    return conn


@contextmanager
def read():
    conn = _connect()
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def write():
    """Exclusive transaction: commits on normal exit, rolls back on exception."""
    conn = _connect()
    try:
        conn.execute('BEGIN IMMEDIATE')
        try:
            yield conn
        except BaseException:
            conn.execute('ROLLBACK')
            raise
        else:
            conn.execute('COMMIT')
    finally:
        conn.close()


# ---------------------------------------------------------------- reading

def _links_for(conn, card_ids):
    links = {}
    ids = list(card_ids)
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        marks = ','.join('?' * len(chunk))
        for row in conn.execute(
                f'SELECT card_id, text, url FROM card_links WHERE card_id IN ({marks}) ORDER BY card_id, idx', chunk):
            links.setdefault(row['card_id'], []).append({'text': row['text'], 'url': row['url']})
    return links


def _tags_for(conn, card_ids):
    tags = {}
    for i in range(0, len(card_ids), 500):
        chunk = card_ids[i:i + 500]
        marks = ','.join('?' * len(chunk))
        for row in conn.execute(
                f'SELECT card_id, tag FROM card_tags WHERE card_id IN ({marks}) ORDER BY card_id, idx', chunk):
            tags.setdefault(row['card_id'], []).append(row['tag'])
    return tags


def card_from_row(row, links, dates=None, tags=None):
    card = {'id': row['id'], 'title': row['title'], 'description': row['description'], 'links': links,
            'tags': list(tags or [])}
    if row['project']:
        card['project'] = row['project']
    if row['assignee']:
        card['assignee'] = row['assignee']
    card['color'] = row['color']
    card['order'] = float(row['ord'])
    if row['sprint_id']:
        card['sprint'] = row['sprint_id']
    if row['meeting']:
        card['meeting'] = True
    if row['outlier']:
        card['outlier'] = True
    if row['original_estimate'] is not None:
        card['original_estimate'] = row['original_estimate']
    if row['final_estimate'] is not None:
        card['final_estimate'] = row['final_estimate']
        card['estimate_source'] = row['estimate_source'] or 'human'
    working = row['final_estimate'] if row['final_estimate'] is not None else row['original_estimate']
    if working is not None:
        card['estimate'] = working   # the working figure: the final estimate, else the original
    if row['original_locked']:
        card['original_locked'] = True
    if row['close_at']:
        card['close_at'] = row['close_at']
    created = row['created_at']
    started, completed, since = (dates or {}).get(row['id'], (None, None, None))
    created = created or (dates or {}).get((row['id'], 'created'))
    if created:
        card['created_at'] = created
    if started:
        card['started_at'] = started
    if completed:
        card['completed_at'] = completed
    if since:
        card['column_since'] = since
    return card


def load_board(conn, include_hidden=False, include_closed=False):
    """Return the board in the API's JSON shape. Hidden columns (and their cards) are
    left out unless include_hidden is set. Done cards that belong to a closed sprint are also
    left out unless include_closed is set."""
    columns = []
    by_id = {}
    sql = 'SELECT * FROM columns' + ('' if include_hidden else ' WHERE hidden = 0') + ' ORDER BY position'
    for row in conn.execute(sql):
        col = {'id': row['id'], 'title': row['title'], 'color': row['color'],
               'hidden': bool(row['hidden']), 'is_done': bool(row['is_done']),
               'is_current_done': bool(row['is_current_done']),
               'stacked': bool(row['stacked']), 'stack_group': row['stack_group'],
               'counts_as_work': bool(row['counts_as_work']), 'cards': []}
        columns.append(col)
        by_id[col['id']] = col

    closed = set() if include_closed else {r['id'] for r in conn.execute("SELECT id FROM sprints WHERE state = 'closed'")}
    rows = [r for r in conn.execute('SELECT * FROM cards ORDER BY ord, id') if r['column_id'] in by_id
            and not (r['sprint_id'] in closed and by_id[r['column_id']]['is_done'])]
    ids = [r['id'] for r in rows]
    links = _links_for(conn, ids)
    tags = _tags_for(conn, ids)
    dates = card_dates(conn, ids)
    adds = mid_sprint_additions(conn)
    for row in rows:
        card = card_from_row(row, links.get(row['id'], []), dates, tags.get(row['id']))
        if row['id'] in adds:
            card['added_after_start'] = True
            card['added_to_sprint_at'] = adds[row['id']]
        # total time worked, computed here so the board JSON changes as it grows and auto-refresh repaints it
        worked = card_time_in_columns(conn, row['id'])
        if worked['known']:
            card['work_minutes'] = worked['work_minutes']
        by_id[row['column_id']]['cards'].append(card)

    return {'columns': columns, 'projects': list_projects(conn), 'active_sprint': active_sprint(conn)}


def list_columns(conn, include_hidden=False):
    sql = 'SELECT * FROM columns' + ('' if include_hidden else ' WHERE hidden = 0') + ' ORDER BY position'
    return [{'id': r['id'], 'title': r['title'], 'color': r['color'], 'hidden': bool(r['hidden']),
             'is_done': bool(r['is_done']), 'is_current_done': bool(r['is_current_done']),
             'stacked': bool(r['stacked']), 'stack_group': r['stack_group'],
             'counts_as_work': bool(r['counts_as_work'])}
            for r in conn.execute(sql)]


def current_done_column(conn):
    """The column marked as the current done column (hidden or not), or None."""
    row = conn.execute('SELECT id, title FROM columns WHERE is_current_done = 1').fetchone()
    return {'id': row['id'], 'title': row['title']} if row else None


def set_current_done(conn, col_id):
    """Mark col_id as the one current done column (clearing it elsewhere); it is also a done column."""
    conn.execute('UPDATE columns SET is_current_done = 0 WHERE is_current_done = 1')
    conn.execute('UPDATE columns SET is_current_done = 1, is_done = 1 WHERE id = ?', (col_id,))


def resolve_column(conn, ref):
    """Column id for `ref`. "done" and "current_done" mean the current done column whenever one is
    marked (even if some other column's id happens to be "done"); otherwise `ref` must be a column id.
    Returns None when nothing matches."""
    if ref in ('done', 'current_done'):
        cur = current_done_column(conn)
        if cur:
            return cur['id']
    if ref and conn.execute('SELECT 1 FROM columns WHERE id = ?', (ref,)).fetchone():
        return ref
    return None


def list_cards(conn, column=None, project=None, assignee=None, query=None,
               limit=None, offset=0, include_hidden=False, sprint=None, include_closed=False, meeting=None, tag=None, outlier=None):
    """Cards in global `ord` order, each tagged with its column id. Returns (cards, total).

    Cards in hidden columns are skipped unless include_hidden is set or `column`
    names the (hidden) column explicitly. Done cards of a closed sprint are skipped unless
    include_closed is set or `sprint` is given. `sprint` is a sprint id, "active" or "backlog".
    `meeting` True keeps only meeting cards, False only the others; `outlier` does the same for cards flagged as
    outliers. `tag` keeps cards carrying that tag
    (case-insensitive).
    """
    where, params = [], []
    if column:
        where.append('cards.column_id = ?')
        params.append(column)
    elif not include_hidden:
        where.append('columns.hidden = 0')
    if meeting is not None:
        where.append('cards.meeting = ?')
        params.append(1 if meeting else 0)
    if outlier is not None:
        where.append('cards.outlier = ?')
        params.append(1 if outlier else 0)
    if tag:
        where.append('EXISTS (SELECT 1 FROM card_tags WHERE card_tags.card_id = cards.id AND card_tags.tag = ?)')
        params.append(tag.strip().lower())
    if project:
        where.append('cards.project = ?')
        params.append(project)
    if assignee:
        where.append('cards.assignee = ?')
        params.append(assignee)
    if sprint:
        sid = resolve_sprint(conn, sprint)
        if sid is None:
            where.append('cards.sprint_id IS NULL' if sprint in ('backlog', 'none') else '0')
        else:
            where.append('cards.sprint_id = ?')
            params.append(sid)
    elif not include_closed:
        where.append("NOT (columns.is_done = 1 AND cards.sprint_id IN (SELECT id FROM sprints WHERE state = 'closed'))")
    if query:
        where.append("instr(pylower(cards.title || ' ' || cards.description), ?) > 0")
        params.append(query.lower())
    clause = (' WHERE ' + ' AND '.join(where)) if where else ''
    base = 'FROM cards JOIN columns ON columns.id = cards.column_id' + clause

    total = conn.execute('SELECT COUNT(*) ' + base, params).fetchone()[0]
    sql = 'SELECT cards.*, columns.id AS col_id ' + base + ' ORDER BY cards.ord, cards.id LIMIT ? OFFSET ?'
    rows = conn.execute(sql, params + [-1 if limit is None else limit, offset or 0]).fetchall()
    ids = [r['id'] for r in rows]
    links = _links_for(conn, ids)
    tags = _tags_for(conn, ids)
    dates = card_dates(conn, ids)
    cards = [dict(card_from_row(r, links.get(r['id'], []), dates, tags.get(r['id'])), column=r['col_id']) for r in rows]
    return _flag_additions(conn, cards), total


def mid_sprint_additions(conn, card_ids=None, by_sprint=False):
    """{card id: time it was added} for cards now in a sprint that they entered after it started.

    A card counts when its latest move into its current sprint happened after that sprint's started_at
    (cards carried over or planned before the start do not). Backlog and planned-sprint cards never count.
    With by_sprint (and no card_ids) returns {sprint id: number of such cards} instead.
    """
    sql = ('SELECT cards.id AS id, cards.sprint_id AS sid, MAX(h.at) AS at FROM cards '
           'JOIN sprints ON sprints.id = cards.sprint_id AND sprints.started_at IS NOT NULL '
           'JOIN card_sprint_history h ON h.card_id = cards.id AND h.to_sprint = cards.sprint_id '
           'GROUP BY cards.id, sprints.started_at HAVING MAX(h.at) > sprints.started_at')
    rows = conn.execute(sql).fetchall()
    if card_ids is None and by_sprint:
        counts = {}
        for r in rows:
            counts[r['sid']] = counts.get(r['sid'], 0) + 1
        return counts
    out = {r['id']: r['at'] for r in rows}
    if card_ids is not None:
        keep = set(card_ids)
        out = {k: v for k, v in out.items() if k in keep}
    return out


def _flag_additions(conn, cards):
    adds = mid_sprint_additions(conn, [c['id'] for c in cards]) if any(c.get('sprint') for c in cards) else {}
    for c in cards:
        if c['id'] in adds:
            c['added_after_start'] = True
            c['added_to_sprint_at'] = adds[c['id']]
    return cards


def get_card(conn, card_id):
    row = conn.execute('SELECT * FROM cards WHERE id = ?', (card_id,)).fetchone()
    if row is None:
        return None, None
    card = card_from_row(row, _links_for(conn, [card_id]).get(card_id, []), card_dates(conn, [card_id]),
                         _tags_for(conn, [card_id]).get(card_id))
    return _flag_additions(conn, [card])[0], row['column_id']


def similar_cards(conn, card_id, limit=8):
    """The finished cards most like a card, with their minutes worked, by plain text matching (see similar.py).
    Returns None for an unknown card. Candidates are cards in a done column (closed sprints included) with work
    minutes above 0, never the card itself; outlier-flagged ones are skipped and counted; when the card is itself
    done, cards finished after it was created are left out."""
    import similar
    target, _col = get_card(conn, card_id)
    if target is None:
        return None
    done = {r['id'] for r in conn.execute('SELECT id FROM columns WHERE is_done = 1')}
    cards, _total = list_cards(conn, include_hidden=True, include_closed=True)
    target_done = any(c['id'] == card_id and c['column'] in done for c in cards)
    pool, skipped, later = [], 0, 0
    for c in cards:
        if c['id'] == card_id or c['column'] not in done:
            continue
        if c.get('outlier'):
            skipped += 1
            continue
        worked = card_time_in_columns(conn, c['id'])
        if not worked['known'] or worked['work_minutes'] <= 0:
            continue
        if target_done and target.get('created_at') and (c.get('completed_at') or '') > target['created_at']:
            later += 1
            continue
        pool.append(dict(c, work_minutes=worked['work_minutes']))
    ranked = similar.rank(target, pool)[:limit]
    title = lambda t: t if len(t) <= 80 else t[:79] + '\u2026'
    return {'id': card_id, 'neighbours': [
                {'id': c['id'], 'title': title(c.get('title') or ''), 'project': c.get('project', ''),
                 'work_minutes': c['work_minutes'], 'similarity': round(sim, 2)} for sim, c in ranked],
            'candidates': len(pool), 'skipped_outliers': skipped, 'skipped_finished_later': later}


# ---------------------------------------------------------------- writing cards

def insert_card(conn, column_id, card):
    conn.execute(
        'INSERT INTO cards (id, column_id, title, description, project, assignee, color, ord, created_at, sprint_id, meeting, outlier, '
        'original_estimate, final_estimate, estimate_source, original_locked, close_at) '
        'VALUES (?,?,?,?,?,?,?,?,?, (SELECT id FROM sprints WHERE id = ?), ?, ?, ?,?,?,?,?)',   # unknown sprint ids become backlog
        (card['id'], column_id, card['title'], card.get('description', ''),
         card.get('project'), card.get('assignee'), card['color'], float(card['order']),
         card.get('created_at'), card.get('sprint'), 1 if card.get('meeting') else 0, 1 if card.get('outlier') else 0,
         card.get('original_estimate'), card.get('final_estimate'),
         (card.get('estimate_source') or 'human') if card.get('final_estimate') is not None else None,
         1 if card.get('original_locked') else 0, card.get('close_at')))
    set_links(conn, card['id'], card.get('links') or [])
    set_tags(conn, card['id'], card.get('tags') or [])


def update_card_row(conn, card, column_id=None):
    conn.execute(
        'UPDATE cards SET title=?, description=?, project=?, assignee=?, color=?, ord=?, meeting=?, outlier=?, '
        'original_estimate=?, final_estimate=?, estimate_source=?, close_at=?, column_id=COALESCE(?, column_id) WHERE id=?',
        (card['title'], card.get('description', ''), card.get('project'), card.get('assignee'),
         card['color'], float(card['order']), 1 if card.get('meeting') else 0, 1 if card.get('outlier') else 0,
         card.get('original_estimate'), card.get('final_estimate'),
         (card.get('estimate_source') or 'human') if card.get('final_estimate') is not None else None,
         card.get('close_at'), column_id, card['id']))
    set_links(conn, card['id'], card.get('links') or [])
    set_tags(conn, card['id'], card.get('tags') or [])


def set_tags(conn, card_id, tags):
    """Replace the card's tags (already cleaned: lower-case, no duplicates), keeping their order."""
    conn.execute('DELETE FROM card_tags WHERE card_id = ?', (card_id,))
    conn.executemany('INSERT INTO card_tags (card_id, idx, tag) VALUES (?,?,?)',
                     [(card_id, i, t) for i, t in enumerate(tags)])


def add_card_link(conn, card_id, url, text):
    """Add one link at the end, or update the text of the link with the same url. Only that link changes."""
    row = conn.execute('SELECT idx FROM card_links WHERE card_id = ? AND url = ?', (card_id, url)).fetchone()
    if row:
        conn.execute('UPDATE card_links SET text = ? WHERE card_id = ? AND url = ?', (text, card_id, url))
        return False
    nxt = conn.execute('SELECT COALESCE(MAX(idx), -1) + 1 FROM card_links WHERE card_id = ?', (card_id,)).fetchone()[0]
    conn.execute('INSERT INTO card_links (card_id, idx, text, url) VALUES (?,?,?,?)', (card_id, nxt, text, url))
    return True


def remove_card_link(conn, card_id, url):
    """Remove the link with this url. Returns False when the card has no such link."""
    return conn.execute('DELETE FROM card_links WHERE card_id = ? AND url = ?', (card_id, url)).rowcount > 0


def set_links(conn, card_id, links):
    conn.execute('DELETE FROM card_links WHERE card_id = ?', (card_id,))
    conn.executemany('INSERT INTO card_links (card_id, idx, text, url) VALUES (?,?,?,?)',
                     [(card_id, i, l['text'], l['url']) for i, l in enumerate(links)])


# ---------------------------------------------------------------- progress notes

def add_card_note(conn, card_id, text, source='api'):
    """Append a timestamped note; the card's description is not touched. Returns the new note."""
    at = now_iso()
    cur = conn.execute('INSERT INTO card_notes (card_id, at, text, source) VALUES (?,?,?,?)', (card_id, at, text, source))
    return {'id': cur.lastrowid, 'at': at, 'text': text, 'source': source}


def _note_dict(row):
    note = dict(row)
    if not note.get('edited_at'):
        note.pop('edited_at', None)      # only an edited note carries edited_at
    return note


def card_notes(conn, card_id):
    return [_note_dict(r) for r in conn.execute(
        'SELECT id, at, text, source, edited_at FROM card_notes WHERE card_id = ? ORDER BY at, id', (card_id,))]


def update_card_note(conn, card_id, note_id, text):
    """Replace a note's text. The id, time and source stay; edited_at records the edit. None if there is no such note."""
    edited_at = now_iso()
    cur = conn.execute('UPDATE card_notes SET text = ?, edited_at = ? WHERE id = ? AND card_id = ?',
                       (text, edited_at, note_id, card_id))
    if not cur.rowcount:
        return None
    return _note_dict(conn.execute('SELECT id, at, text, source, edited_at FROM card_notes WHERE id = ?',
                                   (note_id,)).fetchone())


def delete_card_note(conn, card_id, note_id):
    """Remove a note entirely (no audit entry is kept). False if there is no such note on this card."""
    return conn.execute('DELETE FROM card_notes WHERE id = ? AND card_id = ?', (note_id, card_id)).rowcount > 0


# ---------------------------------------------------------------- merging cards

class MergeError(ValueError):
    """A merge request that cannot be honoured (bad input, unknown card); status is the HTTP status."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


MAX_TAGS = 20


def merged_activity(conn, card_id):
    """Column and sprint moves copied onto this card from cards merged into it, oldest first by their own
    timestamps: [{kind 'column'|'sprint', from, to, at, source, merged_from: {id, title}}]."""
    return [{'kind': r['kind'], 'from': r['from_value'], 'to': r['to_value'], 'at': r['at'], 'source': r['source'],
             'merged_from': {'id': r['merged_from_id'], 'title': r['merged_from_title']}}
            for r in conn.execute('SELECT * FROM card_merged_activity WHERE card_id = ? ORDER BY at, id', (card_id,))]


def _merge_plan(conn, source_id, target_id):
    """Check the request and work out what merging would do, changing nothing."""
    if not isinstance(source_id, str) or not source_id.strip() or not isinstance(target_id, str) or not target_id.strip():
        raise MergeError('source and target card ids are required')
    if source_id == target_id:
        raise MergeError('source and target are the same card; pick two different cards')
    source, source_col = get_card(conn, source_id)
    if source is None:
        raise MergeError(f'source card not found: {source_id}', 404)
    target, target_col = get_card(conn, target_id)
    if target is None:
        raise MergeError(f'target card not found: {target_id}', 404)
    if source_col != target_col:
        # No sensible answer to "which column does the merged card go in", so the user must move one first.
        raise MergeError(f'cards can only be merged when they are in the same column; the source is in '
                         f'{source_col!r} and the target in {target_col!r}. Move one of them first.', 409)

    description = target.get('description') or ''
    if (source.get('description') or '').strip():
        sep = f"---\nMerged from: {source['title']} ({source['id']})\n\n"
        description = (description.rstrip() + '\n\n' if description.strip() else '') + sep + source['description']

    links = list(target.get('links') or [])
    seen = {l['url'] for l in links}
    for l in source.get('links') or []:
        if l['url'] not in seen:
            seen.add(l['url'])
            links.append({'text': l['text'], 'url': l['url']})

    tags = list(target.get('tags') or [])
    for t in source.get('tags') or []:
        if t not in tags:
            tags.append(t)
    tags_dropped = tags[MAX_TAGS:]
    tags = tags[:MAX_TAGS]

    estimate_note = None
    o, f = source.get('original_estimate'), source.get('final_estimate')
    if o is not None or f is not None:
        parts = []
        if o is not None:
            parts.append(f'original estimate {o} min')
        if f is not None:
            parts.append(f'final estimate {f} min' + (f" ({source.get('estimate_source')})" if source.get('estimate_source') else ''))
        estimate_note = (f"Estimates of merged card {source['title']} ({source['id']}), not applied to this card "
                         f"(its own estimates were kept): {', '.join(parts)}.")

    notes = card_notes(conn, source_id)
    column_moves = card_history(conn, source_id)
    sprint_moves = card_sprint_history(conn, source_id)
    carried = merged_activity(conn, source_id)
    return {'source': source, 'target': target, 'description': description, 'links': links, 'tags': tags,
            'tags_dropped': tags_dropped, 'estimate_note': estimate_note, 'notes': notes,
            'column_moves': column_moves, 'sprint_moves': sprint_moves, 'carried': carried}


def merge_preview(conn, source_id, target_id):
    """What merge_cards would do, without doing it."""
    plan = _merge_plan(conn, source_id, target_id)
    src, tgt = plan['source'], plan['target']
    return {'source': {'id': src['id'], 'title': src['title']}, 'target': {'id': tgt['id'], 'title': tgt['title']},
            'adds': {'description': bool((src.get('description') or '').strip()), 'notes': len(plan['notes']),
                     'links': len(plan['links']) - len(tgt.get('links') or []),
                     'tags': len(plan['tags']) - len(tgt.get('tags') or []),
                     'activity': len(plan['column_moves']) + len(plan['sprint_moves']) + len(plan['carried']),
                     'estimates_recorded_in_a_note': plan['estimate_note'] is not None},
            'tags_dropped': plan['tags_dropped']}


def merge_cards(conn, source_id, target_id):
    """Merge card `source_id` into card `target_id` and delete the source, inside the caller's transaction (all or
    nothing: any error, MergeError or not, rolls both cards back when the caller's write() block exits by raising).

    The target keeps its own title, project, assignee, colour, column, sprint, meeting flag and estimates. It gains:
    the source's description appended under a "Merged from" separator; every source note with its original time
    and source (and an extra note that records the merge, plus one for the source's estimates when it had any);
    the source's links (an exact duplicate URL is dropped) and tags (at most 20 tags are kept); and the source's
    column and sprint moves, copied with their own timestamps to card_merged_activity. They are kept apart from
    the target's own history on purpose: the target's started/completed dates, time per column and sprint stats
    are worked out from its own moves in order, and another card's moves in that chain would change them."""
    plan = _merge_plan(conn, source_id, target_id)
    src, tgt = plan['source'], plan['target']

    conn.execute('UPDATE cards SET description = ? WHERE id = ?', (plan['description'], target_id))
    if plan['links'] != (tgt.get('links') or []):
        set_links(conn, target_id, plan['links'])
    if plan['tags'] != (tgt.get('tags') or []):
        set_tags(conn, target_id, plan['tags'])

    conn.executemany('INSERT INTO card_notes (card_id, at, text, source, edited_at) VALUES (?,?,?,?,?)',
                     [(target_id, n['at'], n['text'], n['source'], n.get('edited_at')) for n in plan['notes']])
    rows = []
    for h in plan['column_moves']:
        rows.append((target_id, 'column', h['from'], h['to'], h['at'], h['source'], src['id'], src['title']))
    for h in plan['sprint_moves']:
        rows.append((target_id, 'sprint', h['from'], h['to'], h['at'], h['source'], src['id'], src['title']))
    for m in plan['carried']:
        rows.append((target_id, m['kind'], m['from'], m['to'], m['at'], m['source'],
                     m['merged_from']['id'], m['merged_from']['title']))
    conn.executemany('INSERT INTO card_merged_activity (card_id, kind, from_value, to_value, at, source, '
                     'merged_from_id, merged_from_title) VALUES (?,?,?,?,?,?,?,?)', rows)

    when = now_iso()
    text = (f"Merged card {src['title']} ({src['id']}) into this card on {when}: its description, "
            f"{len(plan['notes'])} note(s), links, tags and {len(rows)} activity entr{'y' if len(rows) == 1 else 'ies'} were copied here; "
            f"the card was deleted.")
    add_card_note(conn, target_id, text, 'merge')
    if plan['estimate_note']:
        add_card_note(conn, target_id, plan['estimate_note'], 'merge')

    if conn.execute('DELETE FROM cards WHERE id = ?', (source_id,)).rowcount != 1:
        raise MergeError(f'source card could not be deleted: {source_id}', 500)
    return {'merged': True, 'source': {'id': src['id'], 'title': src['title']},
            'target': {'id': tgt['id'], 'title': tgt['title']}, 'notes_copied': len(plan['notes']),
            'activity_copied': len(rows), 'links_added': len(plan['links']) - len(tgt.get('links') or []),
            'tags_added': len(plan['tags']) - len(tgt.get('tags') or []), 'tags_dropped': plan['tags_dropped']}


# ---------------------------------------------------------------- column-change history

def now_iso():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def record_move(conn, card_id, from_column, to_column, source='api', at=None):
    """Append one history row: a card was created in `to_column` (from_column None) or moved there.
    Any move cancels the card's scheduled close (close_at); the caller sets it again when it asks for one."""
    if from_column is not None:
        conn.execute('UPDATE cards SET close_at = NULL WHERE id = ?', (card_id,))
    conn.execute('INSERT INTO card_history (card_id, from_column, to_column, at, source) VALUES (?,?,?,?,?)',
                 (card_id, from_column, to_column, at or now_iso(), source))


def close_due(conn, now=None):
    """Move every card whose close_at has passed into the current done column; returns how many closed.

    Call inside a write transaction. The history row is stamped at close_at (not now; never before the card's
    last history row), source 'scheduled', and close_at is cleared. Because the due cards are selected inside the
    exclusive transaction, workers racing on the same card produce one row. A card that is already done, or that
    cannot leave the first column (not in the active sprint), just loses its close_at; the latter gets a note.
    """
    now = now or now_iso()
    done = current_done_column(conn)
    closed = 0
    first = conn.execute('SELECT id FROM columns ORDER BY position LIMIT 1').fetchone()
    for row in conn.execute('SELECT id, column_id, sprint_id, close_at FROM cards WHERE close_at IS NOT NULL '
                            'AND close_at <= ? ORDER BY close_at, id', (now,)).fetchall():
        cid = row['id']
        is_done = conn.execute('SELECT is_done FROM columns WHERE id = ?', (row['column_id'],)).fetchone()
        if done is None or (is_done and is_done['is_done']):
            conn.execute('UPDATE cards SET close_at = NULL WHERE id = ?', (cid,))
            continue
        if first and row['column_id'] == first['id'] and (not row['sprint_id'] or row['sprint_id'] != active_sprint(conn)):
            conn.execute('UPDATE cards SET close_at = NULL WHERE id = ?', (cid,))
            add_card_note(conn, cid, 'The scheduled close at %s was dropped: the card is still in the first column '
                                     'and not in the active sprint.' % row['close_at'], 'scheduled')
            continue
        last = conn.execute('SELECT at FROM card_history WHERE card_id = ? ORDER BY id DESC LIMIT 1', (cid,)).fetchone()
        at = max(row['close_at'], last['at']) if last else row['close_at']
        conn.execute('UPDATE cards SET column_id = ? WHERE id = ?', (done['id'], cid))
        record_move(conn, cid, row['column_id'], done['id'], 'scheduled', at=at)
        closed += 1
    return closed


def has_due_close(conn, now=None):
    return conn.execute('SELECT 1 FROM cards WHERE close_at IS NOT NULL AND close_at <= ? LIMIT 1',
                        (now or now_iso(),)).fetchone() is not None


def card_history(conn, card_id):
    return [{'from': r['from_column'], 'to': r['to_column'], 'at': r['at'], 'source': r['source']}
            for r in conn.execute('SELECT * FROM card_history WHERE card_id = ? ORDER BY id', (card_id,))]


def card_dates(conn, card_ids):
    """{card_id: (started_at, completed_at, column_since)} derived from history; any may be None.
    Also {(card_id, 'created'): ts} for cards whose creation is only known from history.

    started_at   first time the card was moved to another column (creation does not count).
    completed_at when the card last entered a done column from a non-done one; None while it
                 is outside every done column. Moving between done columns keeps it.
                 Moving a card back out clears it; entering Done again sets a fresh date.
    column_since when the card entered the column it is in now (its last history row).
    """
    ids = list(card_ids)
    if not ids:
        return {}
    done = {r['id'] for r in conn.execute('SELECT id FROM columns WHERE is_done = 1')}
    state = {}
    out = {}
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        marks = ','.join('?' * len(chunk))
        for r in conn.execute(
                f'SELECT card_id, from_column, to_column, at, source FROM card_history '
                f'WHERE card_id IN ({marks}) ORDER BY id', chunk):
            cid = r['card_id']
            started, completed, _since = state.get(cid, (None, None, None))
            if r['from_column'] is None and r['source'] not in ('backfill', 'migration'):
                out.setdefault((cid, 'created'), r['at'])
            if r['from_column'] is not None and started is None and r['source'] not in ('backfill', 'migration'):
                started = r['at']
            into_done = r['to_column'] in done
            was_done = r['from_column'] in done
            if into_done and not was_done:
                completed = r['at']
            elif not into_done:
                completed = None
            state[cid] = (started, completed, (r['to_column'], r['at']))
    current = {}
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        marks = ','.join('?' * len(chunk))
        for r in conn.execute(f'SELECT id, column_id FROM cards WHERE id IN ({marks})', chunk):
            current[r['id']] = r['column_id']
    for cid, (started, completed, last) in state.items():
        since = last[1] if last and last[0] == current.get(cid) else None
        out[cid] = (started, completed, since)
    return out


def _parse(ts):
    return datetime.strptime(ts, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)


def _days(a, b):
    return round((_parse(b) - _parse(a)).total_seconds() / 86400, 2)


def _summary(values):
    values = sorted(values)
    if not values:
        return {'n': 0}
    mid = len(values) // 2
    median = values[mid] if len(values) % 2 else round((values[mid - 1] + values[mid]) / 2, 2)
    return {'n': len(values), 'avg': round(sum(values) / len(values), 2), 'median': median,
            'min': values[0], 'max': values[-1]}


def estimate_error(estimate, worked):
    """Worked minutes divided by the estimate (1.0 = spot on, above 1 = it took longer), rounded to 2 places.
    None when there is no estimate (or it is 0), or the card has no worked time yet: never a made-up zero."""
    if not estimate or not worked:
        return None
    return round(worked / estimate, 2)


def estimate_totals(pairs):
    """Roll (estimate, worked) pairs up: {'cards', 'estimated_minutes', 'worked_minutes', 'ratio'}. Only pairs with
    an estimate and worked time count; unestimated cards are left out, not counted as zero. ratio is None when
    nothing counts."""
    used = [(e, w) for e, w in pairs if e and w]
    est, wrk = sum(e for e, _ in used), sum(w for _, w in used)
    return {'cards': len(used), 'estimated_minutes': est, 'worked_minutes': wrk, 'ratio': estimate_error(est, wrk)}


def card_estimates(card, work_minutes):
    """A card's estimates beside its worked minutes: original, final, the working figure, work_minutes (None when
    the card's time is unknown) and the error for the original and the final estimate."""
    out = {'original_estimate': card.get('original_estimate'), 'final_estimate': card.get('final_estimate'),
           'estimate': card.get('estimate'), 'work_minutes': work_minutes}
    out['original_error'] = estimate_error(out['original_estimate'], work_minutes)
    out['final_error'] = estimate_error(out['final_estimate'], work_minutes)
    return out


def card_stats(conn, project=None, created_since=None, completed_since=None, now=None, sprint=None, fields=None):
    """Durations in days for every card, plus summaries overall, per project and per column.

    backlog_days     created -> started        (how long it sat before being worked)
    work_days        started -> completed
    lead_days        created -> completed
    in_column_days   column_since -> now, for cards not in a done column
    A metric is absent when a timestamp it needs is unknown. Cards with no recorded dates at all
    (they predate history) are left out.
    created_since / completed_since are yyyy-mm-dd (or ISO) lower bounds on created_at / completed_at.
    sprint (an id, "active" or "backlog") limits the cards to one sprint. by_sprint summarises every sprint:
    committed / completed / carried (snapshotted when it closed, live counts while it is open) and the
    lead/work time summaries of its completed cards.
    fields (a list of card keys) trims each entry of 'cards' to those keys plus id, so a long list fits in a tool
    result; the summaries are computed from the full rows either way.
    """
    now = now or now_iso()
    cards, _total = list_cards(conn, project=project, include_hidden=True, include_closed=True, sprint=sprint)
    done = {r['id'] for r in conn.execute('SELECT id FROM columns WHERE is_done = 1')}
    titles = {r['id']: r['title'] for r in conn.execute('SELECT id, title FROM columns')}
    rows = []
    for c in cards:
        if created_since and not (c.get('created_at') and c['created_at'] >= created_since):
            continue
        if completed_since and not (c.get('completed_at') and c['completed_at'] >= completed_since):
            continue
        row = {'id': c['id'], 'title': c['title'], 'project': c.get('project'), 'column': c['column'],
               'is_done': c['column'] in done}
        if c.get('sprint'):
            row['sprint'] = c['sprint']
        if c.get('added_after_start'):
            row['added_after_start'] = True
        if c.get('outlier'):
            row['outlier'] = True
        for key in ('created_at', 'started_at', 'completed_at', 'column_since'):
            if c.get(key):
                row[key] = c[key]
        if row.get('created_at') and row.get('started_at'):
            row['backlog_days'] = _days(row['created_at'], row['started_at'])
        if row.get('started_at') and row.get('completed_at'):
            row['work_days'] = _days(row['started_at'], row['completed_at'])
        if row.get('created_at') and row.get('completed_at'):
            row['lead_days'] = _days(row['created_at'], row['completed_at'])
        if not row['is_done'] and row.get('column_since'):
            row['in_column_days'] = _days(row['column_since'], now)
        if not any(k in row for k in ('created_at', 'started_at', 'completed_at', 'column_since')):
            continue        # nothing was ever recorded for this card (it predates history)
        worked = card_time_in_columns(conn, c['id'])
        work_minutes = worked['work_minutes'] if worked['known'] else None
        if work_minutes is not None:
            row['work_minutes'] = work_minutes          # every card, estimated or not, same figure as the card page
        if c.get('original_estimate') is not None or c.get('final_estimate') is not None:
            row.update({k: v for k, v in card_estimates(c, work_minutes).items() if v is not None})
        rows.append(row)

    metrics = ('backlog_days', 'work_days', 'lead_days')

    def summarize(subset):
        return {m: _summary([r[m] for r in subset if m in r]) for m in metrics}

    by_project = {}
    for r in rows:
        by_project.setdefault(r['project'] or '(none)', []).append(r)
    by_column = {}
    for r in rows:
        if 'in_column_days' in r:
            by_column.setdefault(r['column'], []).append(r['in_column_days'])
    by_sprint = {}
    for r in rows:
        by_sprint.setdefault(r.get('sprint'), []).append(r)
    sprint_summaries = {}
    for sp in list_sprints(conn, include_closed=True):
        if sprint and sp['id'] not in by_sprint:
            continue
        sub = by_sprint.get(sp['id'], [])
        closed = sp['state'] == 'closed'
        entry = {'name': sp['name'], 'state': sp['state'], 'start_date': sp['start_date'], 'end_date': sp['end_date'],
                 'committed': sp['committed'] if closed else sp['cards'] - sp['added'],
                 'completed': sp['completed'] if closed else sp['done']}
        if sp['added'] is not None:
            entry['added'] = sp['added']
        if closed:
            entry['carried'] = sp['carried']
        entry.update(summarize(sub))
        sprint_summaries[sp['id']] = entry
    def estimates(subset):
        # cards flagged as outliers (their minutes worked are known to be wrong) stay out of the ratios
        kept = [r for r in subset if not r.get('outlier')]
        return {'original': estimate_totals([(r.get('original_estimate'), r.get('work_minutes')) for r in kept]),
                'final': estimate_totals([(r.get('final_estimate'), r.get('work_minutes')) for r in kept]),
                'excluded_outliers': sum(1 for r in subset if r.get('outlier') and r.get('work_minutes')
                                         and (r.get('original_estimate') or r.get('final_estimate')))}

    shown = rows
    if fields:
        keep = set(fields) | {'id'}
        shown = [{k: v for k, v in r.items() if k in keep} for r in rows]

    return {
        'as_of': now,
        'cards': shown,
        'by_sprint': sprint_summaries,
        'summary': dict(summarize(rows), cards=len(rows), completed=sum(1 for r in rows if 'completed_at' in r),
                        estimate_error=estimates(rows)),
        'by_project': {name: dict(summarize(sub), cards=len(sub), estimate_error=estimates(sub))
                       for name, sub in sorted(by_project.items())},
        'open_by_column': {cid: dict(_summary(v), title=titles.get(cid, cid)) for cid, v in by_column.items()},
    }


_DONE_RE = re.compile(r'\bDONE\s+(\d{4}-\d{2}-\d{2})', re.IGNORECASE)


def backfill_done_dates(conn):
    """Give cards that sit in a done column but have no history a completion date taken from
    a "DONE yyyy-mm-dd" line in their description (source 'backfill'). Returns how many."""
    rows = conn.execute(
        'SELECT cards.id, cards.column_id, cards.description FROM cards '
        'JOIN columns ON columns.id = cards.column_id WHERE columns.is_done = 1 '
        'AND NOT EXISTS (SELECT 1 FROM card_history WHERE card_history.card_id = cards.id)').fetchall()
    n = 0
    for r in rows:
        found = _DONE_RE.findall(r['description'] or '')
        if found:
            record_move(conn, r['id'], None, r['column_id'], source='backfill', at=found[-1] + 'T00:00:00Z')
            n += 1
    return n


# ---------------------------------------------------------------- ordering

def renumber_all(conn):
    """Respace every card's `ord` evenly, keeping the current global order."""
    ids = [r['id'] for r in conn.execute('SELECT id FROM cards ORDER BY ord, id')]
    conn.executemany('UPDATE cards SET ord = ? WHERE id = ?',
                     [((i + 1) * ORDER_STEP, cid) for i, cid in enumerate(ids)])


def end_order(conn):
    """An order value after every existing card."""
    top = conn.execute('SELECT MAX(ord) FROM cards').fetchone()[0]
    return (top if top is not None else 0.0) + ORDER_STEP


def _above(conn, value, exclude_id):
    row = conn.execute('SELECT MIN(ord) FROM cards WHERE ord > ? AND id IS NOT ?', (value, exclude_id)).fetchone()
    return row[0]


def _below(conn, value, exclude_id):
    row = conn.execute('SELECT MAX(ord) FROM cards WHERE ord < ? AND id IS NOT ?', (value, exclude_id)).fetchone()
    return row[0]


def order_for_position(conn, column_id, index, card_id=None):
    """Order value that puts a card at `index` among the *other* cards of `column_id`.

    The card's current value is kept whenever it already sits between the neighbours
    at that index (so a plain column move never disturbs relative order). Otherwise it
    moves the shortest distance: just past the nearest neighbour it has to cross.
    `card_id` is None for a card that doesn't exist yet.
    """
    for _attempt in (0, 1):
        sibs = [r['ord'] for r in conn.execute(
            'SELECT ord FROM cards WHERE column_id = ? AND id IS NOT ? ORDER BY ord, id', (column_id, card_id))]
        cur = None
        if card_id is not None:
            row = conn.execute('SELECT ord FROM cards WHERE id = ?', (card_id,)).fetchone()
            cur = row['ord'] if row else None
        index = max(0, min(int(index), len(sibs)))
        lo = sibs[index - 1] if index > 0 else None
        hi = sibs[index] if index < len(sibs) else None

        if lo is None and hi is None:                       # empty column: nothing to be ordered against
            return cur if cur is not None else end_order(conn)
        if cur is not None and (lo is None or cur > lo) and (hi is None or cur < hi):
            return cur                                      # already in the right slot

        if lo is not None and (cur is None or cur <= lo):   # must move up: land just above `lo`
            nxt = _above(conn, lo, card_id)
            upper = hi if nxt is None else (nxt if hi is None else min(hi, nxt))
            if upper is None:
                return lo + ORDER_STEP
            low, high = lo, upper
        else:                                               # must move down: land just below `hi`
            prv = _below(conn, hi, card_id)
            lower = lo if prv is None else (prv if lo is None else max(lo, prv))
            if lower is None:
                return hi - ORDER_STEP
            low, high = lower, hi

        if high - low >= MIN_GAP:
            return (low + high) / 2
        renumber_all(conn)                                  # no room left between floats; respace and retry
    return end_order(conn)


def order_for_explicit(conn, value, card_id=None):
    """Honour an explicitly requested order value, keeping values globally unique."""
    value = float(value)
    taken = conn.execute('SELECT 1 FROM cards WHERE ord = ? AND id IS NOT ?', (value, card_id)).fetchone()
    if not taken:
        return value
    nxt = _above(conn, value, card_id)                      # collision: slot in right after the holder
    if nxt is None:
        return value + ORDER_STEP
    if nxt - value >= MIN_GAP:
        return (value + nxt) / 2
    return end_order(conn)


# ---------------------------------------------------------------- columns / projects

def column_ids(conn):
    return [r['id'] for r in conn.execute('SELECT id FROM columns ORDER BY position')]


def place_columns(conn, ids):
    conn.executemany('UPDATE columns SET position = ? WHERE id = ?', [(i, cid) for i, cid in enumerate(ids)])


PROJECT_TEXT_FIELDS = ('repo_path', 'repo_url', 'notes')


def project_from_row(row):
    """A project as the API shows it: name and color always, the optional fields only when set."""
    proj = {'name': row['name'], 'color': row['color']}
    for key in PROJECT_TEXT_FIELDS:
        if row[key]:
            proj[key] = row[key]
    links = json.loads(row['links'] or '[]')
    if links:
        proj['links'] = links
    return proj


PROJECT_ORDER = 'ORDER BY name COLLATE NOCASE, name'   # projects have no order of their own: alphabetical


def list_projects(conn):
    return [project_from_row(r) for r in conn.execute('SELECT * FROM projects ' + PROJECT_ORDER)]


def get_project(conn, name):
    row = conn.execute('SELECT * FROM projects WHERE name = ?', (name,)).fetchone()
    return project_from_row(row) if row else None


def project_values(proj):
    """The optional project columns (repo_path, repo_url, notes, links as JSON) from a project dict."""
    return tuple(proj.get(k) or '' for k in PROJECT_TEXT_FIELDS) + (json.dumps(proj.get('links') or []),)


def project_names(conn):
    return [r['name'] for r in conn.execute('SELECT name FROM projects ' + PROJECT_ORDER)]


# ---------------------------------------------------------------- whole-board replace

def replace_board(conn, board):
    """Overwrite everything with an already-normalized board dict (globally unique orders)."""
    # history belongs to a card id: keep it for cards that survive the replace (merge imports)
    kept = [tuple(r) for r in conn.execute(
        'SELECT card_id, from_column, to_column, at, source FROM card_history ORDER BY id')]
    kept_sprint = [tuple(r) for r in conn.execute(
        'SELECT card_id, from_sprint, to_sprint, at, source FROM card_sprint_history ORDER BY id')]
    kept_notes = [tuple(r) for r in conn.execute('SELECT card_id, at, text, source, edited_at FROM card_notes ORDER BY id')]
    kept_merged = [tuple(r) for r in conn.execute(
        'SELECT card_id, kind, from_value, to_value, at, source, merged_from_id, merged_from_title '
        'FROM card_merged_activity ORDER BY id')]
    created = {r['id']: r['created_at'] for r in conn.execute('SELECT id, created_at FROM cards')}
    conn.execute('DELETE FROM card_notes')
    conn.execute('DELETE FROM card_links')
    conn.execute('DELETE FROM card_tags')
    conn.execute('DELETE FROM cards')
    if 'sprints' in board:      # an import without the key leaves the sprints alone
        conn.execute('DELETE FROM sprints')
        for sp in board['sprints']:
            conn.execute('INSERT INTO sprints (id, name, goal, start_date, end_date, state, started_at, closed_at, '
                         'committed, completed, carried, added) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                         (sp['id'], sp['name'], sp['goal'], sp['start_date'], sp['end_date'], sp['state'],
                          sp['started_at'], sp['closed_at'], sp['committed'], sp['completed'], sp['carried'], sp.get('added')))
    conn.execute('DELETE FROM columns')
    conn.execute('DELETE FROM projects')
    for i, col in enumerate(board.get('columns', [])):
        conn.execute('INSERT INTO columns (id, title, color, hidden, position, is_done, is_current_done, '
                     'stacked, stack_group, counts_as_work) VALUES (?,?,?,?,?,?,?,?,?,?)',
                     (col['id'], col['title'], col['color'], 1 if col.get('hidden') else 0, i,
                      1 if col.get('is_done') else 0, 1 if col.get('is_current_done') else 0,
                      1 if col.get('stacked') else 0, max(1, int(col.get('stack_group') or 1)),
                      1 if col.get('counts_as_work') else 0))
        for card in col.get('cards', []):
            if not card.get('created_at') and created.get(card['id']):
                card = dict(card, created_at=created[card['id']])
            insert_card(conn, col['id'], card)
    for proj in board.get('projects', []):
        conn.execute('INSERT INTO projects (name, color, repo_path, repo_url, notes, links) '
                     'VALUES (?,?,?,?,?,?)', (proj['name'], proj['color']) + project_values(proj))
    new_ids = {r['id'] for r in conn.execute('SELECT id FROM cards')}
    conn.executemany(
        'INSERT INTO card_history (card_id, from_column, to_column, at, source) VALUES (?,?,?,?,?)',
        [h for h in kept if h[0] in new_ids and conn.execute(
            'SELECT 1 FROM columns WHERE id = ?', (h[2],)).fetchone()])
    conn.executemany(
        'INSERT INTO card_sprint_history (card_id, from_sprint, to_sprint, at, source) VALUES (?,?,?,?,?)',
        [h for h in kept_sprint if h[0] in new_ids])
    conn.executemany('INSERT INTO card_notes (card_id, at, text, source, edited_at) VALUES (?,?,?,?,?)',
                     [n for n in kept_notes if n[0] in new_ids])
    conn.executemany('INSERT INTO card_merged_activity (card_id, kind, from_value, to_value, at, source, '
                     'merged_from_id, merged_from_title) VALUES (?,?,?,?,?,?,?,?)',
                     [m for m in kept_merged if m[0] in new_ids])
    backfill_done_dates(conn)


# ---------------------------------------------------------------- sprints

DATE_RE = re.compile(r'\d{4}-\d{2}-\d{2}')


class SprintError(ValueError):
    """A sprint request that cannot be honoured (bad input, wrong state, unknown id)."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def today():
    """Today's date (yyyy-mm-dd) in PERKAN_TZ (default UTC): a sprint ends at the end of its end_date."""
    tz = os.environ.get('PERKAN_TZ')
    try:
        from zoneinfo import ZoneInfo
        now = datetime.now(ZoneInfo(tz)) if tz else datetime.now(timezone.utc)
    except Exception:
        now = datetime.now(timezone.utc)
    return now.strftime('%Y-%m-%d')


def _check_date(value, name):
    if not isinstance(value, str) or not DATE_RE.fullmatch(value):
        raise SprintError(f'{name} must be yyyy-mm-dd')
    try:
        return datetime.strptime(value, '%Y-%m-%d').date()
    except ValueError:
        raise SprintError(f'{name} is not a valid date')


def _sprint_dict(row, counts, today_str, added=0):
    d = {'id': row['id'], 'name': row['name'], 'goal': row['goal'], 'state': row['state'],
         'start_date': row['start_date'], 'end_date': row['end_date'],
         'started_at': row['started_at'], 'closed_at': row['closed_at'],
         'cards': counts[0], 'done': counts[1]}
    if row['state'] == 'closed':
        d.update(committed=row['committed'], completed=row['completed'], carried=row['carried'], added=row['added'])
    else:
        d['added'] = added
    if row['state'] == 'active' and row['end_date'] < today_str:
        d['overdue_days'] = (_check_date(today_str, 'today') - _check_date(row['end_date'], 'end_date')).days
    return d


def _sprint_counts(conn):
    counts = {}
    for r in conn.execute(
            'SELECT cards.sprint_id AS sid, COUNT(*) AS n, SUM(columns.is_done) AS d FROM cards '
            'JOIN columns ON columns.id = cards.column_id WHERE cards.sprint_id IS NOT NULL GROUP BY cards.sprint_id'):
        counts[r['sid']] = (r['n'], r['d'] or 0)
    return counts


def list_sprints(conn, include_closed=False):
    """Sprints in the order they are worked: active first, then planned by end date, then closed (newest first)."""
    counts = _sprint_counts(conn)
    t = today()
    rows = conn.execute('SELECT * FROM sprints').fetchall()
    rank = {'active': 0, 'planned': 1, 'closed': 2}
    rows = [r for r in rows if include_closed or r['state'] != 'closed']
    rows.sort(key=lambda r: (rank[r['state']], r['end_date'] if r['state'] != 'closed' else '', r['id']))
    closed = sorted([r for r in rows if r['state'] == 'closed'], key=lambda r: r['end_date'], reverse=True)
    rows = [r for r in rows if r['state'] != 'closed'] + closed
    added = mid_sprint_additions(conn, by_sprint=True)
    return [_sprint_dict(r, counts.get(r['id'], (0, 0)), t, added.get(r['id'], 0)) for r in rows]


def get_sprint(conn, sprint_id):
    row = conn.execute('SELECT * FROM sprints WHERE id = ?', (sprint_id,)).fetchone()
    if row is None:
        return None
    added = mid_sprint_additions(conn, by_sprint=True).get(sprint_id, 0)
    return _sprint_dict(row, _sprint_counts(conn).get(sprint_id, (0, 0)), today(), added)


# ---------------------------------------------------------------- burn-up

NO_HISTORY_SOURCES = ('backfill', 'migration')   # history rows that were invented, not observed


def _local_zone():
    tz = os.environ.get('PERKAN_TZ')
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(tz) if tz else timezone.utc
    except Exception:
        return timezone.utc


def _parse_ts(value):
    return datetime.strptime(value, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)


def _iso(dt):
    return dt.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _midnight(d, zone):
    """Start of local day `d` (a date) as a UTC datetime."""
    return datetime(d.year, d.month, d.day, tzinfo=zone).astimezone(timezone.utc)


# --- working calendar -------------------------------------------------------------------------------------
# App-wide: which weekdays and hours count as working time, plus a list of holidays (whole days off).
# It only decides what the burn-up shows; time spent is counted the same either way.

WEEKDAYS = ('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun')


def _default_week():
    return [{'day': d, 'on': i < 5, 'start': '00:00', 'end': '24:00'} for i, d in enumerate(WEEKDAYS)]


def _hhmm_minutes(value, what):
    """Minutes since midnight for 'HH:MM' ('24:00' is allowed as an end of day)."""
    m = re.fullmatch(r'(\d{1,2}):(\d{2})', value) if isinstance(value, str) else None
    if m is None or int(m.group(2)) > 59 or int(m.group(1)) > 24 or (int(m.group(1)) == 24 and int(m.group(2))):
        raise SprintError('%s must be a time like 08:30 (or 24:00 for the end of the day)' % what)
    return int(m.group(1)) * 60 + int(m.group(2))


def _clean_week(week):
    """Validate a 7-entry week (Monday first) and return it normalized."""
    if not isinstance(week, list) or len(week) != 7:
        raise SprintError('week must list the 7 days, Monday first')
    out = []
    for i, entry in enumerate(week):
        if not isinstance(entry, dict):
            raise SprintError('each day in week must be an object')
        start = entry.get('start', '00:00')
        end = entry.get('end', '24:00')
        a, b = _hhmm_minutes(start, '%s start' % WEEKDAYS[i]), _hhmm_minutes(end, '%s end' % WEEKDAYS[i])
        if a >= b:
            raise SprintError('%s: start must be before end' % WEEKDAYS[i])
        out.append({'day': WEEKDAYS[i], 'on': is_true(entry.get('on')), 'start': '%02d:%02d' % divmod(a, 60),
                    'end': '%02d:%02d' % divmod(b, 60)})
    return out


def is_true(value):
    """Booleans from JSON or from clients that send strings."""
    if isinstance(value, str):
        return value.strip().lower() in ('1', 'true', 'yes', 'on')
    return bool(value)


MINUTES_PER_DAY = 1440


def working_day_minutes(calendar):
    """Length of an average working day in minutes: the mean of (end - start) over the days switched on in the
    working week (Settings > Working time). 1440 when no day is on."""
    lengths = [_hhmm_minutes(d['end'], 'end') - _hhmm_minutes(d['start'], 'start') for d in calendar['week'] if d['on']]
    return round(sum(lengths) / len(lengths)) if lengths else MINUTES_PER_DAY


def sprint_burnup_summary(conn, now=None):
    """The active sprint's burn-up cut down for the header thumbnail: no per-card rows, just what the line needs.

    {'sprint': {id, name, start_date, end_date} or None, 'points': [[at, minutes], ...], 'bands': [{start, end}],
    'total_minutes', 'total_days', 'as_of'}. total_days is total_minutes divided by day_minutes: the Settings >
    Working time hours-per-day override if set, else the working week's average day (24 h until the week is set);
    concurrent cards add up. Rounded to two decimals. No active sprint, or one that has
    no start date yet, gives sprint None and empty lists, never an error."""
    sid = active_sprint(conn)
    empty = {'sprint': None, 'points': [], 'bands': [], 'total_minutes': 0, 'total_days': 0.0, 'day_minutes': MINUTES_PER_DAY, 'as_of': _iso(now or datetime.now(timezone.utc))}
    if sid is None:
        return empty
    cal = get_calendar(conn)
    day_minutes = round(cal['day_hours'] * 60) if cal['day_hours'] else working_day_minutes(cal)
    empty['day_minutes'] = day_minutes
    full = sprint_burnup(conn, sid, now=now, step='day')
    if not full['points']:
        return empty
    sp = full['sprint']
    return {'sprint': {k: sp[k] for k in ('id', 'name', 'start_date', 'end_date')},
            'points': [[p['at'], p['minutes']] for p in full['points']],
            'bands': [{'start': b['start'], 'end': b['end']} for b in full['bands']],
            'total_minutes': full['total_minutes'],
            'total_days': round(full['total_minutes'] / day_minutes, 2),
            'day_minutes': day_minutes,
            'as_of': full['as_of']}


def get_calendar(conn):
    """{'week': [{day, on, start, end} x7, Monday first], 'hide_non_working': bool, 'day_hours': hours or None}.
    Defaults to Mon-Fri, 00:00-24:00, nothing hidden, so nothing changes until the settings are used. day_hours
    is the override for the header thumbnail's days (None: use the working week's average day)."""
    out = {'week': _default_week(), 'hide_non_working': False, 'day_hours': None}
    row = conn.execute("SELECT value FROM settings WHERE key = 'working_calendar'").fetchone()
    if row:
        try:
            saved = json.loads(row['value'])
            out['week'] = _clean_week(saved['week'])
            out['hide_non_working'] = bool(saved.get('hide_non_working'))
            out['day_hours'] = _clean_day_hours(saved.get('day_hours'))
        except (ValueError, KeyError, TypeError):
            logger.warning('Ignoring unreadable working_calendar setting')
    return out


def _clean_day_hours(value):
    """Hours per workday for the thumbnail override: None (or '') clears it; otherwise a number above 0 and up to 24."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        hours = float(value)
    except (TypeError, ValueError):
        raise SprintError('day_hours must be a number of hours, or empty to use the working week')
    if isinstance(value, bool) or not 0 < hours <= 24:
        raise SprintError('day_hours must be above 0 and at most 24')
    return round(hours, 2)


_UNSET = object()


def set_calendar(conn, week=None, hide_non_working=None, day_hours=_UNSET):
    """Save the working week, the hide-by-default flag and/or the thumbnail's hours per day (whichever is given;
    day_hours None or '' clears the override); returns get_calendar."""
    cur = get_calendar(conn)
    if day_hours is not _UNSET:
        cur['day_hours'] = _clean_day_hours(day_hours)
    if week is not None:
        cur['week'] = _clean_week(week)
    if hide_non_working is not None:
        cur['hide_non_working'] = is_true(hide_non_working)
    conn.execute("INSERT INTO settings (key, value) VALUES ('working_calendar', ?) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (json.dumps(cur),))
    return cur


def list_holidays(conn):
    return [{'date': r['date'], 'label': r['label']} for r in conn.execute('SELECT date, label FROM holidays ORDER BY date')]


MAX_HOLIDAY_RANGE_DAYS = 366


def holiday_range(start, end=None):
    """The yyyy-mm-dd dates from start to end, both included; just start when end is empty."""
    try:
        a = datetime.strptime(start, '%Y-%m-%d').date()
        b = datetime.strptime(end, '%Y-%m-%d').date() if end else a
    except (ValueError, TypeError):
        raise SprintError('dates must look like yyyy-mm-dd')
    if b < a:
        raise SprintError('the end date is before the start date')
    if (b - a).days >= MAX_HOLIDAY_RANGE_DAYS:
        raise SprintError('a range can cover at most %d days' % MAX_HOLIDAY_RANGE_DAYS)
    return [(a + timedelta(days=i)).isoformat() for i in range((b - a).days + 1)]


def parse_holiday_text(text):
    """[(date, label)] from text with one entry per line: 'yyyy-mm-dd' or a range 'yyyy-mm-dd..yyyy-mm-dd'
    (both days included), optionally followed by a label that every day of a range shares.
    Blank lines and lines starting with # are skipped. Raises SprintError naming every bad line."""
    found, bad = [], []
    for n, line in enumerate((text or '').splitlines(), 1):
        line = line.strip().lstrip('\ufeff')
        if not line or line.startswith('#'):
            continue
        m = re.match(r'(\d{4}-\d{2}-\d{2})(?:\.\.(\d{4}-\d{2}-\d{2}))?(?:[\s,;]+(.*))?$', line)
        try:
            if m is None:
                raise ValueError
            days = holiday_range(m.group(1), m.group(2))
        except (ValueError, SprintError):
            bad.append('line %d (%s)' % (n, line[:40]))
            continue
        found.extend((d, (m.group(3) or '').strip().strip('"')) for d in days)
    if bad:
        raise SprintError('Not a yyyy-mm-dd date or range (yyyy-mm-dd..yyyy-mm-dd, end not before start): ' + ', '.join(bad[:5]) + (' and %d more' % (len(bad) - 5) if len(bad) > 5 else ''))
    return found


def add_holidays(conn, entries):
    """Add (date, label) pairs; a date already listed gets its label replaced. Returns how many were given."""
    for date, label in entries:
        conn.execute('INSERT INTO holidays (date, label) VALUES (?, ?) '
                     'ON CONFLICT(date) DO UPDATE SET label = excluded.label', (date, label))
    return len(entries)


def delete_holiday(conn, date):
    if conn.execute('DELETE FROM holidays WHERE date = ?', (date,)).rowcount == 0:
        raise SprintError('holiday not found', 404)


def _stays(hist, now):
    """[(column_id, start, end)] for one card from its history rows (dicts with to_column, at, source), oldest
    first: each stay runs from the move into the column to the next move, and the last one to `now`.
    Returns None when no row was actually observed (empty, or only backfill/migration rows): the time is unknown."""
    if not any(h['source'] not in NO_HISTORY_SOURCES for h in hist):
        return None
    return [(h['to_column'], _parse_ts(h['at']), _parse_ts(hist[i + 1]['at']) if i + 1 < len(hist) else now)
            for i, h in enumerate(hist)]


def card_time_in_columns(conn, card_id, now=None):
    """Wall-clock minutes a card has spent in each column it has been in, summing repeated stays; the column it
    is in now counts up to `now`. Not active effort. Returns {'known': False, 'reason': ...} when the history
    holds no observed move (pre-timeline cards), never zeros. Otherwise {'known': True, 'columns': [{id, title,
    minutes, stays, counts_as_work}], 'work_minutes': N} with the columns in board order and work_minutes the sum over
    columns marked Counts as work."""
    now = now or datetime.now(timezone.utc)
    hist = conn.execute('SELECT to_column, at, source FROM card_history WHERE card_id = ? ORDER BY id', (card_id,)).fetchall()
    stays = _stays(hist, now)
    if stays is None:
        return {'known': False, 'reason': 'no recorded column history'}
    seconds, count = {}, {}
    for col, start, end in stays:
        seconds[col] = seconds.get(col, 0.0) + max(0.0, (end - start).total_seconds())
        count[col] = count.get(col, 0) + 1
    info = {r['id']: (r['position'], bool(r['counts_as_work']), r['title'])
            for r in conn.execute('SELECT id, position, counts_as_work, title FROM columns')}
    order = sorted(seconds, key=lambda c: (info[c][0] if c in info else 10 ** 9, c))   # deleted columns last
    columns = [{'id': c, 'title': info[c][2] if c in info else c, 'minutes': round(seconds[c] / 60.0),
                'stays': count[c], 'counts_as_work': info[c][1] if c in info else False} for c in order]
    return {'known': True, 'columns': columns,
            'work_minutes': round(sum(seconds[c] for c in seconds if c in info and info[c][1]) / 60.0)}


def _overlap_minutes(segments, lo, hi):
    """Minutes of the (start, end) datetime segments that fall inside [lo, hi]."""
    total = 0.0
    for a, b in segments:
        start, end = max(a, lo), min(b, hi)
        if end > start:
            total += (end - start).total_seconds() / 60.0
    return total


def project_summary(conn, project, bucket='day', now=None, hide_empty=False):
    """Time spent on every card of `project`, for the burn-up page's project summary.

    Minutes are the same measure as a card's work_minutes (time in columns marked counts_as_work, from the
    card's observed history); cards cannot be told apart by sprint here, so all of a card's working time counts.
    `buckets` has one row per local day, ISO week (starting Monday) or month, {start, label, minutes}, with no
    gaps from the earliest to the latest day any work was done; `first`/`last` are those local days (None when
    there is no work). `cards` is every card of the project with `minutes` (None when its time is unknown, never
    0), its column, sprint (`sprint` name, `sprint_id`) and completed date; `sprints` lists the sprints those cards
    are in, active first, then planned, then closed newest first, so the page can group the table; `series` stacks the bars: one row per card of `top` (same order) plus
    "Other", each with `minutes` aligned to `buckets`, so the series add up to the bar heights (give or take
    rounding); `top` is the donut: the 25 cards with most minutes plus one
    "Other" row for the rest. `total_minutes` is the sum of the known card minutes, equal to the sum of the buckets.

    hide_empty (default False) leaves the days, weeks or months with no work off the axis; every minute stays in the
    bar it was worked in, so the bars still add up to total_minutes. `hidden_buckets` counts the ones left off.
    """
    if bucket not in ('day', 'week', 'month'):
        raise SprintError("bucket must be 'day', 'week' or 'month'")
    now = now or datetime.now(timezone.utc)
    zone = _local_zone()
    work_cols = {r['id'] for r in conn.execute('SELECT id FROM columns WHERE counts_as_work = 1')}
    col_titles = {r['id']: r['title'] for r in conn.execute('SELECT id, title FROM columns')}
    sprint_names = {r['id']: r['name'] for r in conn.execute('SELECT id, name FROM sprints')}
    rows = conn.execute('SELECT id, title, column_id, sprint_id, original_estimate, final_estimate, outlier FROM cards '
                        'WHERE project = ? ORDER BY ord', (project,)).fetchall()
    dates = card_dates(conn, [r['id'] for r in rows])
    per_day, card_days, cards = {}, {}, []
    for r in rows:
        hist = conn.execute('SELECT to_column, at, source FROM card_history WHERE card_id = ? ORDER BY id', (r['id'],)).fetchall()
        stays = _stays(hist, now)
        completed = (dates.get(r['id']) or (None, None, None))[1]
        card = {'id': r['id'], 'title': r['title'], 'column': col_titles.get(r['column_id'], r['column_id']),
                'sprint': sprint_names.get(r['sprint_id']), 'sprint_id': r['sprint_id'], 'completed_at': completed, 'minutes': None,
                'original_estimate': r['original_estimate'], 'final_estimate': r['final_estimate']}
        if r['outlier']:
            card['outlier'] = True
        cards.append(card)
        if stays is None:
            continue
        seconds = 0.0
        for col, a, b in stays:
            if col not in work_cols or b <= a:
                continue
            seconds += (b - a).total_seconds()
            day = a.astimezone(zone).date()
            while True:        # split the stay at local midnights
                edge = _midnight(day + timedelta(days=1), zone)
                end = min(b, edge)
                start = max(a, _midnight(day, zone))
                mins = (end - start).total_seconds() / 60.0
                per_day[day] = per_day.get(day, 0.0) + mins
                mine = card_days.setdefault(r['id'], {})
                mine[day] = mine.get(day, 0.0) + mins
                if end >= b:
                    break
                day += timedelta(days=1)
        card['minutes'] = round(seconds / 60.0)
    for card in cards:
        card['original_error'] = estimate_error(card['original_estimate'], card['minutes'])
        card['final_error'] = estimate_error(card['final_estimate'], card['minutes'])
    cards.sort(key=lambda c: (-(c['minutes'] or 0), c['title'].lower()))

    def key(d):
        if bucket == 'week':
            return d - timedelta(days=d.weekday())
        return d.replace(day=1) if bucket == 'month' else d

    def following(k):
        if bucket == 'month':
            return (k.replace(day=28) + timedelta(days=4)).replace(day=1)
        return k + timedelta(days=7 if bucket == 'week' else 1)

    worked = [c for c in cards if c['minutes']]
    shown = [c['id'] for c in worked[:25]]                 # the same cards as the donut; the rest are one "Other" series
    sums, card_sums = {}, {}                              # bucket start -> minutes, and card id -> bucket start -> minutes
    for cid, days in card_days.items():
        for d, m in days.items():
            card_sums.setdefault(cid, {})[key(d)] = card_sums.get(cid, {}).get(key(d), 0.0) + m
            sums[key(d)] = sums.get(key(d), 0.0) + m
    buckets, hidden = [], 0
    series_raw = {cid: [] for cid in card_sums}            # per card, one value per bucket
    first = last = None
    if per_day:
        first, last = min(per_day), max(per_day)
        k = key(first)
        while k <= last:
            if hide_empty and round(sums.get(k, 0.0)) == 0:
                hidden += 1       # no work in this day/week/month (under half a minute shows as 0): leave it off the axis
            else:
                buckets.append({'start': k.isoformat(), 'label': k.strftime('%Y-%m') if bucket == 'month' else k.isoformat(),
                                'minutes': sums.get(k, 0.0)})
                for cid in card_sums:
                    series_raw[cid].append(card_sums[cid].get(k, 0.0))
            k = following(k)
        for b in buckets:
            b['minutes'] = round(b['minutes'])
    titles = {c['id']: c['title'] for c in cards}
    series = [{'id': cid, 'title': titles[cid], 'minutes': [round(v) for v in series_raw.get(cid, [])]} for cid in shown]
    others = [cid for cid in series_raw if cid not in shown]
    if others and buckets:
        series.append({'id': None, 'title': 'Other', 'minutes': [round(sum(series_raw[cid][i] for cid in others)) for i in range(len(buckets))]})
    top = [{'id': c['id'], 'title': c['title'], 'minutes': c['minutes']} for c in worked[:25]]
    rest = sum(c['minutes'] for c in worked[25:])
    if rest:
        top.append({'id': None, 'title': 'Other', 'minutes': rest, 'cards': len(worked) - 25})
    color = conn.execute('SELECT color FROM projects WHERE name = ?', (project,)).fetchone()
    used = {c['sprint_id'] for c in cards}
    sprints = [{'id': s['id'], 'name': s['name'], 'state': s['state'], 'end_date': s['end_date']}
               for s in list_sprints(conn, include_closed=True) if s['id'] in used]     # in the order they are worked
    return {'project': project, 'sprints': sprints, 'color': color['color'] if color else None, 'bucket': bucket, 'tz': getattr(zone, 'key', 'UTC'),
            'as_of': _iso(now), 'first': first.isoformat() if first else None, 'last': last.isoformat() if last else None,
            'hide_empty': hide_empty, 'hidden_buckets': hidden,
            'total_minutes': sum(c['minutes'] or 0 for c in cards),
            'estimates': {'original': estimate_totals([(c['original_estimate'], c['minutes']) for c in cards if not c.get('outlier')]),
                          'final': estimate_totals([(c['final_estimate'], c['minutes']) for c in cards if not c.get('outlier')])},
            'buckets': buckets, 'series': series, 'top': top, 'cards': cards}


def time_by_project_all_sprints(conn, now=None):
    """Minutes by project over every sprint that has started: the sum of each sprint's `by_project` from
    sprint_burnup, so the measure is the same as for one sprint (time in working columns while the card was in
    that sprint and inside its dates). A card carried over counts in each sprint only for the time it was there, so
    nothing is counted twice unless two sprints' dates overlap. Returns {'sprints': how many were summed,
    'by_project': [{project, color, minutes}, biggest first], 'as_of'}."""
    now = now or datetime.now(timezone.utc)
    per, colors, n = {}, {}, 0
    for r in conn.execute("SELECT id FROM sprints WHERE start_date IS NOT NULL AND start_date != ''").fetchall():
        part = sprint_burnup(conn, r['id'], now=now)
        n += 1
        for row in part['by_project']:
            per[row['project']] = per.get(row['project'], 0) + row['minutes']
            colors.setdefault(row['project'], row['color'])
    rows = sorted(({'project': k, 'color': colors[k], 'minutes': v} for k, v in per.items()),
                  key=lambda r: (-r['minutes'], (r['project'] or '').lower()))
    return {'sprints': n, 'by_project': rows, 'as_of': _iso(now)}


def hours_by_sprint(conn, now=None):
    """Tracked minutes per sprint, for the burn-up page's bar chart: one row per sprint that has started, oldest
    first, {id, name, state, start_date, end_date, minutes, by_project, done_cards, cards}; `by_project` is the
    sprint's own [{project, color, minutes}] (biggest first), which stacks the bar.

    `minutes` is the sprint's `total_minutes` from sprint_burnup, so the rule is the same as for the cumulative
    chart: time in columns marked counts_as_work while a card was in that sprint and inside its dates (a running
    sprint stops at `now`). Sprints that tracked nothing (before time tracking was in use) have 0, they are not
    left out. Because a card's time is counted only for the sprint it was in, the bars add up to
    `total_minutes` (the sum of time_by_project_all_sprints). `done_cards` and `cards` count the cards in the
    sprint now, the same figures the Sprints page shows. Planned sprints (not started, though one may carry a start date) are not listed."""
    now = now or datetime.now(timezone.utc)
    counts = _sprint_counts(conn)
    rows = []
    for r in conn.execute("SELECT * FROM sprints WHERE start_date IS NOT NULL AND start_date != '' AND state != 'planned' "
                          "ORDER BY start_date, end_date, id").fetchall():
        cards, done = counts.get(r['id'], (0, 0))
        part = sprint_burnup(conn, r['id'], now=now)
        rows.append({'id': r['id'], 'name': r['name'], 'state': r['state'], 'start_date': r['start_date'],
                     'end_date': r['end_date'], 'minutes': part['total_minutes'], 'by_project': part['by_project'],
                     'done_cards': done, 'cards': cards})
    return {'sprints': rows, 'total_minutes': sum(x['minutes'] for x in rows), 'as_of': _iso(now)}


def sprint_burnup(conn, sprint_id, now=None, step='day', hide_non_working=None):
    """Cumulative minutes spent on a sprint's cards, per day, for the burn-up page.

    Time spent = wall-clock time a card sat in a column marked counts_as_work, counted only while the card
    was in this sprint (card_sprint_history) and inside the sprint's dates (the start of start_date to the
    end of end_date, in PERKAN_TZ; a running sprint stops at `now`, a closed one at closed_at). Minutes are
    summed across cards. Cards with no observed column history are returned as unknown, never as 0; cards in
    the sprint with no sprint history count for the whole window and are flagged.

    The minutes are also split by how a card got into this sprint: planned (it was in the sprint when the
    sprint was started, or has no sprint history) or added (its latest move into the sprint came after
    started_at, the same rule as mid_sprint_additions). Every point carries `planned_minutes` and
    `added_minutes`, which add up to `minutes`; so do `planned_minutes` and `added_minutes` at the top level
    and `total_minutes`. Each card has `added`, and `additions` lists the added cards with the time each came in.

    step is 'day' (a point at the end of every finished day) or 'hour' (a point every hour from the start
    of the first day). Either way there is an origin point and, while the sprint runs, a last point at
    `now`. Every point carries `local`, its wall-clock time in PERKAN_TZ; `day_edges` are the local
    midnights (UTC) that bound each day, so a client can place points exactly.

    hide_non_working (default: the saved setting) leaves non-working time off the x-axis: days that are off in
    the working week or listed as holidays, and, in the hourly view, the hours outside that weekday's working
    hours. Time tracked in hidden stretches is not lost: it is already in the cumulative minutes of the next
    point, so total_minutes and the per-card minutes are identical either way. `bands` always lists the
    stretches the x-axis shows, one per day: {day, start, end} (UTC); day_edges are their starts plus the last end.
    While non-working time is shown, `non_working` lists its stretches as {start, end} (UTC), merged, so the page
    can shade them: whole non-working days, plus, in the hourly view, the hours outside working hours.
    """
    if step not in ('day', 'hour'):
        raise SprintError("step must be 'day' or 'hour'")
    row = conn.execute('SELECT * FROM sprints WHERE id = ?', (sprint_id,)).fetchone()
    if row is None:
        raise SprintError('sprint not found', 404)
    now = now or datetime.now(timezone.utc)
    zone = _local_zone()
    calendar = get_calendar(conn)
    hide = calendar['hide_non_working'] if hide_non_working is None else is_true(hide_non_working)
    holidays = {r['date'] for r in conn.execute('SELECT date FROM holidays')}
    work_cols = [r['id'] for r in conn.execute('SELECT id FROM columns WHERE counts_as_work = 1 ORDER BY position')]
    out = {'sprint': {'id': row['id'], 'name': row['name'], 'state': row['state'],
                      'start_date': row['start_date'], 'end_date': row['end_date']},
           'work_columns': [{'id': r['id'], 'title': r['title']} for r in conn.execute(
               'SELECT id, title FROM columns WHERE counts_as_work = 1 ORDER BY position')],
           'unit': 'minutes', 'step': step, 'tz': getattr(zone, 'key', 'UTC'), 'as_of': _iso(now),
           'hide_non_working': hide, 'hidden_days': 0, 'non_working': [],
           'days': [], 'day_edges': [], 'bands': [], 'points': [], 'total_minutes': 0,
           'planned_minutes': 0, 'added_minutes': 0, 'additions': [],
           'cards': [], 'by_project': [], 'unknown': [], 'notes': []}
    if not row['start_date']:
        out['notes'].append('This sprint has no start date yet (it starts when it is started).')
        return out
    start_d = datetime.strptime(row['start_date'], '%Y-%m-%d').date()
    end_d = datetime.strptime(row['end_date'], '%Y-%m-%d').date()
    n_days = (end_d - start_d).days + 1
    all_days = [start_d + timedelta(days=i) for i in range(n_days)]

    def is_working(d):
        return calendar['week'][d.weekday()]['on'] and d.isoformat() not in holidays

    def band(d):
        """The stretch of local day `d` the x-axis shows, as (start, end) UTC datetimes."""
        if hide and step == 'hour':
            w = calendar['week'][d.weekday()]
            a, b = _hhmm_minutes(w['start'], ''), _hhmm_minutes(w['end'], '')
            return (_midnight(d, zone) + timedelta(minutes=a) if a else _midnight(d, zone),
                    _midnight(d + timedelta(days=1), zone) if b == 1440 else _midnight(d, zone) + timedelta(minutes=b))
        return _midnight(d, zone), _midnight(d + timedelta(days=1), zone)

    days = [d for d in all_days if not hide or is_working(d)]
    out['hidden_days'] = len(all_days) - len(days)
    if not days:
        out['notes'].append('Every day of this sprint is non-working, so there is nothing to show with non-working '
                            'time hidden. Show non-working time, or change the working days in Settings > Working time.')
        days, hide, out['hide_non_working'] = all_days, False, False
        out['hidden_days'] = 0
    bands = [band(d) for d in days]
    out['days'] = [d.isoformat() for d in days]
    out['bands'] = [{'day': d.isoformat(), 'start': _iso(a), 'end': _iso(b)} for d, (a, b) in zip(days, bands)]
    out['day_edges'] = [_iso(a) for a, _ in bands] + [_iso(bands[-1][1])]
    if not hide:
        quiet = []
        for d, (a, b) in zip(days, bands):
            if not is_working(d):
                quiet.append((a, b))
            elif step == 'hour':
                w = calendar['week'][d.weekday()]
                lo, hi = _midnight(d, zone) + timedelta(minutes=_hhmm_minutes(w['start'], '')), _midnight(d, zone) + timedelta(minutes=_hhmm_minutes(w['end'], ''))
                if hi >= b:
                    hi = b
                if lo > a:
                    quiet.append((a, lo))
                if hi < b:
                    quiet.append((hi, b))
        merged = []
        for a, b in quiet:
            if merged and merged[-1][1] == a:
                merged[-1] = (merged[-1][0], b)
            else:
                merged.append((a, b))
        out['non_working'] = [{'start': _iso(a), 'end': _iso(b)} for a, b in merged]
    window_start = _midnight(start_d, zone)
    window_end = _midnight(end_d + timedelta(days=1), zone)
    stop = min(now, window_end)
    if row['state'] == 'closed' and row['closed_at']:
        stop = min(stop, _parse_ts(row['closed_at']))
    if not work_cols:
        out['notes'].append('No column is marked "Counts as work", so no time is counted. '
                            'Tick it for In Progress (or other working columns) in Settings > Statuses.')

    ids = [r['card_id'] for r in conn.execute('SELECT DISTINCT card_id FROM card_sprint_history WHERE to_sprint = ?', (sprint_id,))]
    ids += [r['id'] for r in conn.execute('SELECT id FROM cards WHERE sprint_id = ?', (sprint_id,))]
    seen, card_ids = set(), []
    for cid in ids:
        if cid not in seen:
            seen.add(cid)
            card_ids.append(cid)

    started_at = _parse_ts(row['started_at']) if row['started_at'] else None
    all_segments = []      # (start, end) of counted time across all cards
    added_segments = []    # the part of all_segments that belongs to cards added after the sprint started
    for cid in card_ids:
        card = conn.execute('SELECT title, sprint_id, project FROM cards WHERE id = ?', (cid,)).fetchone()
        if card is None:
            continue
        # when was the card in this sprint?
        member, open_since, entered, came_in = [], None, False, None
        for r in conn.execute('SELECT from_sprint, to_sprint, at FROM card_sprint_history WHERE card_id = ? ORDER BY id', (cid,)):
            if r['to_sprint'] == sprint_id:
                open_since, entered = _parse_ts(r['at']), True
                came_in = open_since
            elif r['from_sprint'] == sprint_id:
                member.append((open_since or window_start, _parse_ts(r['at'])))
                open_since = None
        if open_since is not None:
            member.append((open_since, stop))
        note = None
        if not entered and card['sprint_id'] == sprint_id:
            member, note = [(window_start, stop)], 'no sprint history: counted for the whole sprint'
        # where was the card, and when?
        hist = conn.execute('SELECT to_column, at, source FROM card_history WHERE card_id = ? ORDER BY id', (cid,)).fetchall()
        stays = _stays(hist, now)
        added = bool(started_at and came_in and came_in > started_at)
        if added:
            out['additions'].append({'id': cid, 'title': card['title'], 'at': _iso(came_in)})
        if stays is None:
            out['unknown'].append({'id': cid, 'title': card['title'], 'reason': 'no recorded column history'})
            continue
        work = [(begin, end) for col, begin, end in stays if col in work_cols]
        # keep only the part of the card's working time that was inside the sprint
        counted = []
        for wa, wb in work:
            for ma, mb in member:
                a, b = max(wa, ma, window_start), min(wb, mb, stop)
                if b > a:
                    counted.append((a, b))
        minutes = _overlap_minutes(counted, window_start, stop)
        all_segments.extend(counted)
        if added:
            added_segments.extend(counted)
        entry = {'id': cid, 'title': card['title'], 'project': card['project'], 'minutes': round(minutes), 'added': added}
        if note:
            entry['note'] = note
        out['cards'].append(entry)

    out['cards'].sort(key=lambda c: (-c['minutes'], c['title'].lower()))
    # minutes per project (the sum of its cards' minutes, as in the table, so cards worked in parallel each count)
    colors = {r['name']: r['color'] for r in conn.execute('SELECT name, color FROM projects')}
    per = {}
    for c in out['cards']:
        if c['minutes'] > 0:
            per[c['project']] = per.get(c['project'], 0) + c['minutes']
    out['by_project'] = sorted(({'project': k, 'color': colors.get(k), 'minutes': v} for k, v in per.items()),
                               key=lambda r: (-r['minutes'], (r['project'] or '').lower()))
    out['additions'].sort(key=lambda a: a['at'])
    # points: the origin, then the end of every finished day (or every hour), and a last point at the
    # moment the data stops while that is inside the sprint ("now" for a running sprint)
    def point(at, kind, day=None):
        local = at.astimezone(zone)
        total = round(_overlap_minutes(all_segments, window_start, at))
        added = min(total, round(_overlap_minutes(added_segments, window_start, at)))   # planned = the rest, so they add up
        return {'at': _iso(at), 'local': local.strftime('%Y-%m-%dT%H:%M'), 'day': day or local.strftime('%Y-%m-%d'),
                'kind': kind, 'minutes': total, 'planned_minutes': total - added, 'added_minutes': added}

    def closing(at):
        return 'end' if at >= window_end else ('now' if row['state'] == 'active' else 'closed')

    points = [point(bands[0][0], 'start', days[0].isoformat())]
    if step == 'day':
        for d, (a, b) in zip(days, bands):
            if b <= stop:
                points.append(point(b, 'day_end', d.isoformat()))      # labelled with the day it closes
            elif a < stop:
                points.append(point(stop, 'now' if row['state'] == 'active' else 'closed', d.isoformat()))
                break
    else:
        def add(p):
            if not points or points[-1]['at'] != p['at']:      # neighbouring bands can share an edge
                points.append(p)

        for a, b in bands:
            if a >= stop:
                break
            add(point(a, 'hour'))                               # where this band begins
            t = a + timedelta(minutes=(60 - a.astimezone(zone).minute) % 60 or 60)   # next whole local hour
            while t < min(b, stop):
                add(point(t, 'hour'))
                t += timedelta(hours=1)
            if b < stop:
                add(point(b, 'hour'))
        if stop > bands[0][0]:
            add(point(stop, closing(stop)))
    out['points'] = points
    out['total_minutes'] = points[-1]['minutes']
    out['planned_minutes'] = points[-1]['planned_minutes']
    out['added_minutes'] = points[-1]['added_minutes']
    return out


def active_sprint(conn):
    row = conn.execute("SELECT id FROM sprints WHERE state = 'active'").fetchone()
    return row['id'] if row else None


def resolve_sprint(conn, ref):
    """Sprint id for `ref` (an id or "active"), or None for backlog / no match. Use sprint_ref_ok to validate."""
    if not ref or ref in ('backlog', 'none'):
        return None
    if ref == 'active':
        return active_sprint(conn)
    row = conn.execute('SELECT id FROM sprints WHERE id = ?', (ref,)).fetchone()
    return row['id'] if row else None


def create_sprint(conn, end_date, name=None, goal='', start_date=None):
    """A new planned sprint ending at the end of end_date (yyyy-mm-dd). Every sprint has a start date, never
    after its end date. Without one it is today, or, while a sprint is active, the date that sprint ends (the
    new sprint follows it; completing a sprint makes the next one the same way)."""
    end = _check_date(end_date, 'end_date')
    if start_date:
        if _check_date(start_date, 'start_date') > end:
            raise SprintError('start_date is after end_date')
    else:
        current = active_sprint(conn)
        start_date = conn.execute('SELECT end_date FROM sprints WHERE id = ?', (current,)).fetchone()['end_date'] if current else today()
        if _check_date(start_date, 'start_date') > end:
            raise SprintError(f"start_date defaults to {start_date}"
                              f"{' (the date the active sprint ends)' if current else ''}, which is after end_date {end_date}; "
                              'give a start_date or a later end_date')
    name = (name or '').strip() or 'Sprint ' + end.strftime('%m/%d')
    sid = str(uuid.uuid4())
    conn.execute('INSERT INTO sprints (id, name, goal, start_date, end_date, state) VALUES (?,?,?,?,?,?)',
                 (sid, name, goal or '', start_date, end_date, 'planned'))
    return sid


def update_sprint(conn, sprint_id, **fields):
    row = conn.execute('SELECT * FROM sprints WHERE id = ?', (sprint_id,)).fetchone()
    if row is None:
        raise SprintError('sprint not found', 404)
    if row['state'] == 'closed':
        raise SprintError('a closed sprint cannot be edited')
    new = {k: v for k, v in fields.items() if v is not None}
    if 'name' in new:
        new['name'] = str(new['name']).strip()
        if not new['name']:
            raise SprintError('name cannot be empty')
    for key in ('start_date', 'end_date'):
        if new.get(key):
            _check_date(new[key], key)
    start = new.get('start_date', row['start_date'])
    end = new.get('end_date', row['end_date'])
    if 'start_date' in new and not new['start_date']:
        raise SprintError('a sprint needs a start date; it cannot be cleared')
    if start and start > end:
        raise SprintError('start_date is after end_date')
    for key in ('name', 'goal', 'start_date', 'end_date'):
        if key in new:
            conn.execute(f'UPDATE sprints SET {key} = ? WHERE id = ?', (new[key], sprint_id))


def start_sprint(conn, sprint_id, start_date=None):
    row = conn.execute('SELECT * FROM sprints WHERE id = ?', (sprint_id,)).fetchone()
    if row is None:
        raise SprintError('sprint not found', 404)
    if row['state'] != 'planned':
        raise SprintError(f"only a planned sprint can be started (this one is {row['state']})")
    other = active_sprint(conn)
    if other:
        raise SprintError('another sprint is already active; complete it first')
    start = start_date or row['start_date'] or today()
    if _check_date(start, 'start_date') > _check_date(row['end_date'], 'end_date'):
        raise SprintError('start_date is after end_date')
    conn.execute("UPDATE sprints SET state = 'active', start_date = ?, started_at = ? WHERE id = ?",
                 (start, now_iso(), sprint_id))
    # starting the sprint locks the original estimate of every card in it
    conn.execute('UPDATE cards SET original_locked = 1 WHERE sprint_id = ?', (sprint_id,))


def set_card_sprint(conn, card_id, sprint_id, source='api', allow_closed=False):
    """Put a card in a sprint (None = backlog) and record the change. Closed sprints cannot receive cards."""
    row = conn.execute('SELECT sprint_id FROM cards WHERE id = ?', (card_id,)).fetchone()
    if row is None:
        raise SprintError('card not found', 404)
    if sprint_id is not None:
        target = conn.execute('SELECT state FROM sprints WHERE id = ?', (sprint_id,)).fetchone()
        if target is None:
            raise SprintError('sprint not found', 404)
        if target['state'] == 'closed' and row['sprint_id'] != sprint_id and not allow_closed:
            raise SprintError('cards cannot be moved into a closed sprint')
    if row['sprint_id'] == sprint_id:
        return False
    conn.execute('UPDATE cards SET sprint_id = ? WHERE id = ?', (sprint_id, card_id))
    conn.execute('INSERT INTO card_sprint_history (card_id, from_sprint, to_sprint, at, source) VALUES (?,?,?,?,?)',
                 (card_id, row['sprint_id'], sprint_id, now_iso(), source))
    if sprint_id is not None and target['state'] == 'active':
        # a card in the active sprint can no longer change its original estimate, now or after it leaves
        conn.execute('UPDATE cards SET original_locked = 1 WHERE id = ?', (card_id,))
    return True


def card_sprint_history(conn, card_id):
    return [{'from': r['from_sprint'], 'to': r['to_sprint'], 'at': r['at'], 'source': r['source']}
            for r in conn.execute('SELECT * FROM card_sprint_history WHERE card_id = ? ORDER BY id', (card_id,))]


def complete_sprint(conn, sprint_id, unfinished='carry_over', next_sprint=None, next_end_date=None, next_start_date=None,
                    next_name=None, start_next=False, source='api'):
    """Close the active sprint in one go.

    Unfinished cards (not in a done column) are handled by `unfinished`:
      carry_over  move them to the next sprint (next_sprint id, or a new one made from
                  next_end_date / next_start_date / next_name; default end = this sprint's end + 7 days, default
                  start = this sprint's end date), keeping their column
      backlog     take them out of any sprint
      leave       keep them tagged to the closed sprint
    Done cards stay tagged to the closed sprint (the board then hides them from the Done column).
    committed / completed / carried are snapshotted on the sprint. Returns a summary dict.
    """
    if unfinished not in ('carry_over', 'backlog', 'leave'):
        raise SprintError('unfinished must be carry_over, backlog or leave')
    row = conn.execute('SELECT * FROM sprints WHERE id = ?', (sprint_id,)).fetchone()
    if row is None:
        raise SprintError('sprint not found', 404)
    if row['state'] != 'active':
        raise SprintError(f"only the active sprint can be completed (this one is {row['state']})")
    if unfinished != 'carry_over' and (next_sprint or next_end_date or next_start_date or next_name or start_next):
        raise SprintError('next_sprint, next_end_date, next_start_date, next_name and start_next only apply to carry_over')

    cards = conn.execute(
        'SELECT cards.id, columns.is_done AS d FROM cards JOIN columns ON columns.id = cards.column_id '
        'WHERE cards.sprint_id = ? ORDER BY cards.ord', (sprint_id,)).fetchall()
    open_ids = [c['id'] for c in cards if not c['d']]
    done_n = len(cards) - len(open_ids)

    target = None
    if unfinished == 'carry_over':
        if next_sprint:
            target = resolve_sprint(conn, next_sprint)
            if target is None or target == sprint_id:
                raise SprintError('next_sprint not found', 404)
            if conn.execute('SELECT state FROM sprints WHERE id = ?', (target,)).fetchone()['state'] != 'planned':
                raise SprintError('next_sprint must be a planned sprint')
        elif open_ids or start_next or next_end_date or next_start_date or next_name:
            end = next_end_date or (_check_date(row['end_date'], 'end_date') + timedelta(days=7)).strftime('%Y-%m-%d')
            target = create_sprint(conn, end, name=next_name, start_date=next_start_date)

    added_n = mid_sprint_additions(conn, by_sprint=True).get(sprint_id, 0)
    now = now_iso()
    conn.execute("UPDATE sprints SET state = 'closed', closed_at = ?, committed = ?, completed = ?, carried = ?, "
                 "added = ? WHERE id = ?",
                 (now, len(cards) - added_n, done_n, len(open_ids) if unfinished == 'carry_over' else 0, added_n, sprint_id))
    if unfinished == 'carry_over':
        for cid in open_ids:
            conn.execute('UPDATE cards SET sprint_id = ? WHERE id = ?', (target, cid))
            conn.execute('INSERT INTO card_sprint_history (card_id, from_sprint, to_sprint, at, source) '
                         'VALUES (?,?,?,?,?)', (cid, sprint_id, target, now, source))
    elif unfinished == 'backlog':
        for cid in open_ids:
            conn.execute('UPDATE cards SET sprint_id = NULL WHERE id = ?', (cid,))
            conn.execute('INSERT INTO card_sprint_history (card_id, from_sprint, to_sprint, at, source) '
                         'VALUES (?,?,?,?,?)', (cid, sprint_id, None, now, source))
    if start_next and target:
        start_sprint(conn, target)
    return {'sprint': get_sprint(conn, sprint_id), 'next_sprint': get_sprint(conn, target) if target else None,
            'committed': len(cards) - added_n, 'added': added_n, 'completed': done_n, 'unfinished': len(open_ids), 'unfinished_action': unfinished}


def delete_sprint(conn, sprint_id):
    """Delete a sprint; its cards go back to the backlog (the history keeps the move)."""
    if get_sprint(conn, sprint_id) is None:
        raise SprintError('sprint not found', 404)
    for r in conn.execute('SELECT id FROM cards WHERE sprint_id = ?', (sprint_id,)).fetchall():
        set_card_sprint(conn, r['id'], None)
    conn.execute('DELETE FROM sprints WHERE id = ?', (sprint_id,))


_WEEKLY_RE = re.compile(r'^\s*done\s+(\d{1,2})/(\d{1,2})\s*$', re.IGNORECASE)


def migrate_to_sprints(conn, today_str=None):
    """One-off conversion from "a done column per week" to sprints. Returns a report dict.

    * Every weekly done column ("Done 10/30") becomes a closed sprint ending on that date (7 days
      long); its cards are tagged to it and moved into the current done column. Done -> done moves
      keep completed_at. The emptied weekly columns are left in place (hidden).
    * Cards in the current done column that finished before today become one more closed sprint
      ending yesterday.
    * Cards in an "In Progress" or "Burn-In" column, plus cards that finished today, go into an
      active sprint ending at the end of today.
    * Everything else (To Do, Priority, Blocked, ...) stays in the backlog.
    Refuses to run when any sprint already exists.
    """
    if conn.execute('SELECT 1 FROM sprints').fetchone():
        raise SprintError('sprints already exist; the migration only runs on a board without any')
    cur = current_done_column(conn)
    if cur is None:
        raise SprintError('no current done column is marked (set is_current_done on the Done column first)')
    t = today_str or today()
    today_d = _check_date(t, 'today')
    report = {'closed_sprints': [], 'active_sprint': None, 'backlog': 0}

    def card_ids(column_id):
        return [r['id'] for r in conn.execute('SELECT id FROM cards WHERE column_id = ? ORDER BY ord', (column_id,))]

    def tag(ids, sprint_id, to_column=None):
        for cid in ids:
            if to_column:
                old = conn.execute('SELECT column_id FROM cards WHERE id = ?', (cid,)).fetchone()['column_id']
                if old != to_column:
                    conn.execute('UPDATE cards SET column_id = ? WHERE id = ?', (to_column, cid))
                    record_move(conn, cid, old, to_column, 'migration')
            set_card_sprint(conn, cid, sprint_id, 'migration', allow_closed=True)

    def closed_sprint(end_d, n):
        sid = create_sprint(conn, end_d.strftime('%Y-%m-%d'), start_date=(end_d - timedelta(days=6)).strftime('%Y-%m-%d'))
        stamp = end_d.strftime('%Y-%m-%d') + 'T23:59:59Z'
        conn.execute("UPDATE sprints SET state = 'closed', started_at = ?, closed_at = ?, committed = ?, "
                     "completed = ?, carried = 0 WHERE id = ?",
                     (end_d.strftime('%Y-%m-%d') + 'T00:00:00Z', stamp, n, n, sid))
        return sid

    weekly = []
    for col in conn.execute('SELECT id, title FROM columns WHERE is_done = 1 AND id != ?', (cur['id'],)).fetchall():
        m = _WEEKLY_RE.match(col['title'])
        if not m:
            continue
        try:
            end_d = datetime(today_d.year, int(m.group(1)), int(m.group(2))).date()
        except ValueError:
            continue
        if end_d > today_d:
            end_d = end_d.replace(year=end_d.year - 1)
        weekly.append((end_d, col))
    for end_d, col in sorted(weekly, key=lambda x: x[0]):
        ids = card_ids(col['id'])
        if not ids:
            continue
        sid = closed_sprint(end_d, len(ids))
        tag(ids, sid, cur['id'])
        report['closed_sprints'].append({'name': 'Sprint ' + end_d.strftime('%m/%d'), 'end_date': end_d.strftime('%Y-%m-%d'),
                                         'from_column': col['title'], 'cards': len(ids)})

    dates = card_dates(conn, card_ids(cur['id']))
    earlier, finished_today = [], []
    for cid in card_ids(cur['id']):
        completed = (dates.get(cid) or (None, None, None))[1]
        if conn.execute('SELECT sprint_id FROM cards WHERE id = ?', (cid,)).fetchone()['sprint_id']:
            continue
        (finished_today if completed and completed[:10] >= t else earlier).append(cid)
    if earlier:
        end_d = today_d - timedelta(days=1)
        sid = closed_sprint(end_d, len(earlier))
        tag(earlier, sid)
        report['closed_sprints'].append({'name': 'Sprint ' + end_d.strftime('%m/%d'), 'end_date': end_d.strftime('%Y-%m-%d'),
                                         'from_column': cur['title'] + ' (finished before today)', 'cards': len(earlier)})

    working = [r['id'] for r in conn.execute('SELECT id, title FROM columns') if
               re.search(r'in[\s-]*progress|burn[\s-]*in', r['title'], re.IGNORECASE)]
    active = [cid for col in working for cid in card_ids(col)] + finished_today
    if active:
        sid = create_sprint(conn, t, name='Sprint ' + today_d.strftime('%m/%d'), start_date=t)
        start_sprint(conn, sid, start_date=t)
        tag(active, sid)
        report['active_sprint'] = {'name': 'Sprint ' + today_d.strftime('%m/%d'), 'end_date': t,
                                   'cards': len(active), 'finished_today': len(finished_today)}
    report['backlog'] = conn.execute('SELECT COUNT(*) FROM cards WHERE sprint_id IS NULL').fetchone()[0]
    return report


# ---------------------------------------------------------------- startup / migration

def _migrate_1_to_2(conn):
    """v1 kept a per-column array position next to a mostly per-column `ord`. v2 has one
    global, unique `ord`. Keep the order people currently see: visible cards sorted by
    (ord, column, array position) -- exactly what the list view shows -- then hidden ones."""
    ids = [r['id'] for r in conn.execute(
        'SELECT cards.id FROM cards JOIN columns ON columns.id = cards.column_id '
        'ORDER BY columns.hidden, cards.ord, columns.position, cards.pos')]
    conn.executemany('UPDATE cards SET ord = ? WHERE id = ?', [((i + 1) * ORDER_STEP, cid) for i, cid in enumerate(ids)])
    conn.execute('DROP INDEX IF EXISTS idx_cards_column')
    conn.execute('ALTER TABLE cards DROP COLUMN pos')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_cards_column_ord ON cards(column_id, ord)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_cards_ord ON cards(ord)')
    logger.info('Migrated schema v1 -> v2: renumbered %d cards into one global order', len(ids))


def _migrate_2_to_3(conn):
    """v3 adds columns.is_done and the card_history table. Columns titled "Done..." are flagged
    as done, and cards already in them get a completion date from their description text."""
    conn.execute('ALTER TABLE columns ADD COLUMN is_done INTEGER NOT NULL DEFAULT 0')
    conn.execute("UPDATE columns SET is_done = 1 WHERE lower(title) LIKE 'done%'")
    conn.execute("""CREATE TABLE IF NOT EXISTS card_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
        from_column TEXT, to_column TEXT NOT NULL, at TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'api')""")
    conn.execute('CREATE INDEX IF NOT EXISTS idx_card_history_card ON card_history(card_id, id)')
    n = backfill_done_dates(conn)
    logger.info('Migrated schema v2 -> v3: added is_done and card_history, backfilled %d completion dates', n)


def _migrate_3_to_4(conn):
    """v4 adds cards.created_at. Existing cards stay empty: their creation time was never recorded."""
    conn.execute('ALTER TABLE cards ADD COLUMN created_at TEXT')
    logger.info('Migrated schema v3 -> v4: added cards.created_at')


def _migrate_4_to_5(conn):
    """v5 adds columns.is_current_done. Start it on the done column titled exactly "Done", if there is one."""
    conn.execute('ALTER TABLE columns ADD COLUMN is_current_done INTEGER NOT NULL DEFAULT 0')
    rows = conn.execute("SELECT id FROM columns WHERE is_done = 1 AND lower(trim(title)) = 'done'").fetchall()
    if len(rows) == 1:
        conn.execute('UPDATE columns SET is_current_done = 1 WHERE id = ?', (rows[0]['id'],))
    logger.info('Migrated schema v4 -> v5: added columns.is_current_done (%s)', rows[0]['id'] if len(rows) == 1 else 'unset')


def _migrate_5_to_6(conn):
    """v6 adds sprints: the sprints table, cards.sprint_id (null = backlog) and card_sprint_history."""
    conn.execute("""CREATE TABLE IF NOT EXISTS sprints (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, goal TEXT NOT NULL DEFAULT '', start_date TEXT,
        end_date TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'planned', started_at TEXT, closed_at TEXT,
        committed INTEGER, completed INTEGER, carried INTEGER)""")
    conn.execute('ALTER TABLE cards ADD COLUMN sprint_id TEXT REFERENCES sprints(id) ON DELETE SET NULL')
    conn.execute("""CREATE TABLE IF NOT EXISTS card_sprint_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
        from_sprint TEXT, to_sprint TEXT, at TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'api')""")
    conn.execute('CREATE INDEX IF NOT EXISTS idx_card_sprint_history_card ON card_sprint_history(card_id, id)')
    logger.info('Migrated schema v5 -> v6: added sprints (all cards start in the backlog)')


def _migrate_6_to_7(conn):
    """v7 adds sprints.added (cards added after the sprint started, snapshotted when it closes).
    Closed sprints keep it empty: committed there still counts every card."""
    conn.execute('ALTER TABLE sprints ADD COLUMN added INTEGER')
    logger.info('Migrated schema v6 -> v7: added sprints.added')


def _migrate_7_to_8(conn):
    """v8 gives projects optional repo_path, repo_url, notes and links (a JSON list of {text, url})."""
    for col in ('repo_path', 'repo_url', 'notes'):
        conn.execute("ALTER TABLE projects ADD COLUMN %s TEXT NOT NULL DEFAULT ''" % col)
    conn.execute("ALTER TABLE projects ADD COLUMN links TEXT NOT NULL DEFAULT '[]'")
    logger.info('Migrated schema v7 -> v8: added project repo_path, repo_url, notes and links')


def _migrate_8_to_9(conn):
    """v9 drops projects.position: projects are listed alphabetically."""
    conn.execute('ALTER TABLE projects DROP COLUMN position')
    logger.info('Migrated schema v8 -> v9: dropped projects.position')


def _migrate_9_to_10(conn):
    """v10 adds columns.stack_with_previous: the column is drawn under the visible column to its left."""
    conn.execute('ALTER TABLE columns ADD COLUMN stack_with_previous INTEGER NOT NULL DEFAULT 0')
    logger.info('Migrated schema v9 -> v10: added columns.stack_with_previous')


def _migrate_10_to_11(conn):
    """v11 renames columns.stack_with_previous to stacked: columns that are ticked and next to each other
    share one slot on the board (a column no longer stacks "under" its neighbour)."""
    conn.execute('ALTER TABLE columns RENAME COLUMN stack_with_previous TO stacked')
    logger.info('Migrated schema v10 -> v11: renamed columns.stack_with_previous to stacked')


def _migrate_11_to_12(conn):
    """v12 adds columns.counts_as_work: time a card spends in such a column is "time spent" on the burn-up."""
    conn.execute('ALTER TABLE columns ADD COLUMN counts_as_work INTEGER NOT NULL DEFAULT 0')
    logger.info('Migrated schema v11 -> v12: added columns.counts_as_work')


def _migrate_12_to_13(conn):
    """v13 adds the app-wide settings table and the holidays (non-working days) list for the working calendar."""
    conn.execute('CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
    conn.execute("CREATE TABLE IF NOT EXISTS holidays (date TEXT PRIMARY KEY, label TEXT NOT NULL DEFAULT '')")
    logger.info('Migrated schema v12 -> v13: added settings and holidays')


def _migrate_13_to_14(conn):
    """v14 adds cards.meeting: the card came from a meeting on the user's calendar."""
    if 'meeting' not in {r['name'] for r in conn.execute('PRAGMA table_info(cards)')}:
        conn.execute('ALTER TABLE cards ADD COLUMN meeting INTEGER NOT NULL DEFAULT 0')
    logger.info('Migrated schema v13 -> v14: added cards.meeting')


def _migrate_14_to_15(conn):
    """v15 adds card_notes: timestamped progress notes kept apart from the card description."""
    conn.execute('CREATE TABLE IF NOT EXISTS card_notes (id INTEGER PRIMARY KEY AUTOINCREMENT, '
                 'card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE, at TEXT NOT NULL, '
                 "text TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'api')")
    conn.execute('CREATE INDEX IF NOT EXISTS idx_card_notes_card ON card_notes(card_id, id)')
    logger.info('Migrated schema v14 -> v15: added card_notes')


def _migrate_15_to_16(conn):
    """v16 adds card_notes.edited_at: set when a note's text is edited."""
    if 'edited_at' not in {r['name'] for r in conn.execute('PRAGMA table_info(card_notes)')}:
        conn.execute('ALTER TABLE card_notes ADD COLUMN edited_at TEXT')
    logger.info('Migrated schema v15 -> v16: added card_notes.edited_at')


def _migrate_16_to_17(conn):
    """v17 adds columns.stack_group: stacked columns that sit next to each other share a slot only when they
    are in the same group. Every existing column starts in group 1, so current stacks look the same."""
    if 'stack_group' not in {r['name'] for r in conn.execute('PRAGMA table_info(columns)')}:
        conn.execute('ALTER TABLE columns ADD COLUMN stack_group INTEGER NOT NULL DEFAULT 1')
    logger.info('Migrated schema v16 -> v17: added columns.stack_group')


def _migrate_17_to_18(conn):
    """v18 adds card_tags: zero or more short lower-case tags per card. Existing cards start with none."""
    conn.execute('CREATE TABLE IF NOT EXISTS card_tags (card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE, '
                 'idx INTEGER NOT NULL, tag TEXT NOT NULL, PRIMARY KEY (card_id, idx), UNIQUE (card_id, tag))')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_card_tags_tag ON card_tags(tag)')
    logger.info('Migrated schema v17 -> v18: added card_tags')


def _migrate_18_to_19(conn):
    """v19 adds cards.original_estimate, final_estimate (whole minutes), estimate_source (human, laya or ai, for the
    final estimate) and original_locked (set once the card is in an active sprint). Existing cards start with no
    estimate and unlocked."""
    have = {r['name'] for r in conn.execute('PRAGMA table_info(cards)')}
    for col, ddl in (('original_estimate', 'INTEGER'), ('final_estimate', 'INTEGER'), ('estimate_source', 'TEXT'),
                     ('original_locked', 'INTEGER NOT NULL DEFAULT 0')):
        if col not in have:
            conn.execute('ALTER TABLE cards ADD COLUMN %s %s' % (col, ddl))
    logger.info('Migrated schema v18 -> v19: added the card estimate columns')


def _migrate_19_to_20(conn):
    """v20 adds card_merged_activity: the column and sprint moves of cards merged into another card, kept with
    their original timestamps and where they came from (merge_cards)."""
    conn.execute("""CREATE TABLE IF NOT EXISTS card_merged_activity (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
        kind TEXT NOT NULL, from_value TEXT, to_value TEXT, at TEXT NOT NULL,
        source TEXT NOT NULL DEFAULT 'api', merged_from_id TEXT NOT NULL, merged_from_title TEXT NOT NULL)""")
    conn.execute('CREATE INDEX IF NOT EXISTS idx_card_merged_activity_card ON card_merged_activity(card_id, at)')
    logger.info('Migrated schema v19 -> v20: added card_merged_activity')


def _migrate_20_to_21(conn):
    """v21 adds cards.close_at: when set (UTC ISO), the card is moved to the current done column at that time."""
    if 'close_at' not in {r['name'] for r in conn.execute('PRAGMA table_info(cards)')}:
        conn.execute('ALTER TABLE cards ADD COLUMN close_at TEXT')
    logger.info('Migrated schema v20 -> v21: added cards.close_at')


def _migrate_21_to_22(conn):
    """v22 adds cards.outlier: the card's minutes worked are known to be wrong, so estimate statistics skip it."""
    if 'outlier' not in {r['name'] for r in conn.execute('PRAGMA table_info(cards)')}:
        conn.execute('ALTER TABLE cards ADD COLUMN outlier INTEGER NOT NULL DEFAULT 0')
    logger.info('Migrated schema v21 -> v22: added cards.outlier')


def _backup_before_migration(from_version):
    """Copy the database to perkan.db.before-v<from_version>-<utc> (next to it) before a migration changes it.

    Called inside the migrating write transaction, so only one worker does it and the copy is the last committed
    state. Uses SQLite's online backup, which is safe with WAL. A failure raises: better not to start than to
    migrate without a way back. Old backups are never pruned.
    """
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    path = '%s.before-v%d-%s' % (DB_FILE, from_version, stamp)
    src = sqlite3.connect(DB_FILE, timeout=30)
    try:
        dst = sqlite3.connect(path)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    logger.info('Backed up %s to %s before migrating from schema v%d', DB_FILE, path, from_version)
    return path


def init(normalize, default_board):
    """Create or upgrade the database; on first run import kanban.json (or seed a blank board).

    `normalize` is app._normalize_board. Safe to call from several workers at once:
    the version check happens inside an exclusive transaction.
    """
    with read() as conn:
        version = conn.execute('PRAGMA user_version').fetchone()[0]
    if version == 0:
        # executescript commits implicitly, so it gets its own connection (IF NOT EXISTS makes races harmless)
        conn = _connect()
        try:
            conn.executescript(SCHEMA)
        finally:
            conn.close()

    migrated_from = None
    with write() as conn:
        version = conn.execute('PRAGMA user_version').fetchone()[0]
        if version >= SCHEMA_VERSION:
            return
        if version in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21):
            _backup_before_migration(version)
            if version == 1:
                _migrate_1_to_2(conn)
            if version <= 2:
                _migrate_2_to_3(conn)
            if version <= 3:
                _migrate_3_to_4(conn)
            if version <= 4:
                _migrate_4_to_5(conn)
            if version <= 5:
                _migrate_5_to_6(conn)
            if version <= 6:
                _migrate_6_to_7(conn)
            if version <= 7:
                _migrate_7_to_8(conn)
            if version <= 8:
                _migrate_8_to_9(conn)
            if version <= 9:
                _migrate_9_to_10(conn)
            if version <= 10:
                _migrate_10_to_11(conn)
            if version <= 11:
                _migrate_11_to_12(conn)
            if version <= 12:
                _migrate_12_to_13(conn)
            if version <= 13:
                _migrate_13_to_14(conn)
            if version <= 14:
                _migrate_14_to_15(conn)
            if version <= 15:
                _migrate_15_to_16(conn)
            if version <= 16:
                _migrate_16_to_17(conn)
            if version <= 17:
                _migrate_17_to_18(conn)
            if version <= 18:
                _migrate_18_to_19(conn)
            if version <= 19:
                _migrate_19_to_20(conn)
            if version <= 20:
                _migrate_20_to_21(conn)
            _migrate_21_to_22(conn)
        else:
            if os.path.exists(LEGACY_JSON):
                with open(LEGACY_JSON, 'r', encoding='utf-8') as f:
                    board = normalize(json.load(f))
                migrated_from = LEGACY_JSON
            else:
                board = normalize(json.loads(json.dumps(default_board)))
            replace_board(conn, board)
            n_cards = sum(len(c['cards']) for c in board['columns'])
        conn.execute('PRAGMA user_version = %d' % SCHEMA_VERSION)

    if migrated_from:
        backup = migrated_from + '.migrated'
        try:
            os.replace(migrated_from, backup)
        except OSError:
            logger.exception('Imported %s but could not rename it', migrated_from)
        logger.info('Migrated %d columns / %d cards from %s into %s (original kept as %s)',
                    len(board['columns']), n_cards, migrated_from, DB_FILE, backup)
    elif version == 0:
        logger.info('Created new blank kanban board at %s', DB_FILE)
