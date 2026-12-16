from flask import Flask, jsonify, request, render_template, Response, redirect
import json
import os
import uuid
import re
import logging
import random
import copy
import math
import threading
import time
from datetime import datetime, timedelta, timezone

import db

app = Flask(__name__, static_folder='static', template_folder='templates')

# Release version shown on Settings > About; a release edits only the VERSION file.
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'VERSION')) as _f:
    APP_VERSION = _f.read().strip()
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

DEFAULT_CARD_COLOR = '#5b2e8a'

DEFAULT_BOARD = {
    "columns": [
    {"id": "todo", "title": "To Do", "cards": [], "color": "#1f77b4", "hidden": False},
    {"id": "inprogress", "title": "In Progress", "cards": [], "color": "#ff8c00", "hidden": False},
    {"id": "blocked", "title": "Blocked", "cards": [], "color": "#d62728", "hidden": False},
    {"id": "done", "title": "Done", "cards": [], "color": "#2ca02c", "hidden": False, "is_done": True, "is_current_done": True}
    ],
    "projects": []
}


ESTIMATE_SOURCES = ('human', 'laya', 'ai')
CLOSE_TICK_SECONDS = 30   # how often each worker looks for cards whose close_at has passed


def _estimate_minutes(value):
    """Whole non-negative minutes, or None for no estimate (None or ''). Raises ValueError otherwise."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool) or isinstance(value, float) and not value.is_integer():
        raise ValueError('estimates are whole minutes')
    try:
        minutes = int(str(value).strip()) if isinstance(value, str) else int(value)
    except (TypeError, ValueError):
        raise ValueError('estimates are whole minutes')
    if minutes < 0:
        raise ValueError('estimates cannot be negative')
    return minutes


def _apply_estimates(card, data):
    """Copy original_estimate, final_estimate and estimate_source from a request into the card dict.

    The original is refused (ValueError) when it would change on a locked card. The source follows the final
    estimate: it is cleared with it, and defaults to 'human' when a new final estimate comes without one.
    """
    if 'original_estimate' in data:
        new = _estimate_minutes(data['original_estimate'])
        if new != card.get('original_estimate'):
            if card.get('original_locked'):
                raise ValueError('the original estimate is locked: the card has been in an active sprint')
            if new is None:
                card.pop('original_estimate', None)
            else:
                card['original_estimate'] = new
    if 'estimate_source' in data and data['estimate_source'] not in (None, ''):
        if data['estimate_source'] not in ESTIMATE_SOURCES:
            raise ValueError('estimate_source must be human, laya or ai')
    if 'final_estimate' in data:
        new = _estimate_minutes(data['final_estimate'])
        if new is None:
            card.pop('final_estimate', None)
            card.pop('estimate_source', None)
        else:
            card['final_estimate'] = new
            card['estimate_source'] = data.get('estimate_source') or 'human'
    elif data.get('estimate_source') and 'final_estimate' in card:
        card['estimate_source'] = data['estimate_source']
    elif data.get('estimate_source'):
        raise ValueError('estimate_source needs a final_estimate')


def _sanitize_card(card):
    if not isinstance(card, dict):
        return None
    sanitized = {}
    sanitized['id'] = str(card.get('id') or uuid.uuid4())
    sanitized['title'] = str(card.get('title') or '').strip() or 'Untitled'
    sanitized['description'] = str(card.get('description') or '')
    sanitized['links'] = _clean_links(card.get('links'))
    sanitized['tags'] = _clean_tags(card.get('tags'))
    if _truthy(card.get('meeting')):
        sanitized['meeting'] = True
    if _truthy(card.get('outlier')):
        sanitized['outlier'] = True
    for key in ('original_estimate', 'final_estimate'):
        try:
            minutes = _estimate_minutes(card.get(key))
        except ValueError:
            minutes = None
        if minutes is not None:
            sanitized[key] = minutes
    if 'final_estimate' in sanitized:
        sanitized['estimate_source'] = card.get('estimate_source') if card.get('estimate_source') in ESTIMATE_SOURCES else 'human'
    if _truthy(card.get('original_locked')):
        sanitized['original_locked'] = True
    close_at = card.get('close_at')
    if isinstance(close_at, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z', close_at):
        sanitized['close_at'] = close_at
    project_name = (card.get('project') or '').strip()
    if project_name:
        sanitized['project'] = project_name
    assignee = (card.get('assignee') or '').strip()
    if assignee:
        sanitized['assignee'] = assignee
    color = card.get('color')
    sanitized['color'] = color if color else DEFAULT_CARD_COLOR
    created_at = card.get('created_at')
    if isinstance(created_at, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z', created_at):
        sanitized['created_at'] = created_at
    sprint = card.get('sprint')
    if isinstance(sprint, str) and sprint:
        sanitized['sprint'] = sprint
    order = card.get('order')
    if order is not None:
        try:
            order = float(order)
            if math.isfinite(order):
                sanitized['order'] = order
        except (TypeError, ValueError):
            pass
    return sanitized


def _ensure_global_orders(columns):
    """Cards share one global order: every card needs a distinct `order`. If any are
    missing or repeated, renumber them all, keeping the order people see today (by
    existing order, then column, then position), with hidden columns' cards last."""
    entries = [(ci, idx, card) for ci, col in enumerate(columns) for idx, card in enumerate(col['cards'])]
    orders = [card.get('order') for _ci, _idx, card in entries]
    if all(o is not None for o in orders) and len(set(orders)) == len(orders):
        return

    def key(entry):
        ci, idx, card = entry
        order = card.get('order')
        return (bool(columns[ci]['hidden']), order if order is not None else math.inf, ci, idx)

    for n, (_ci, _idx, card) in enumerate(sorted(entries, key=key)):
        card['order'] = float((n + 1) * 1_000_000)


def _normalize_board(data):
    if not isinstance(data, dict):
        data = {}
    if 'columns' not in data or not isinstance(data['columns'], list):
        data['columns'] = []
    if 'projects' not in data or not isinstance(data['projects'], list):
        data['projects'] = []

    normalized_columns = []
    seen_ids = set()      # card ids must be unique across the whole board (they are a primary key)
    seen_columns = set()
    seen_current = False  # only one column may be the current done column
    for col in data['columns']:
        if not isinstance(col, dict):
            continue
        col_id = col.get('id') or str(uuid.uuid4())
        if col_id in seen_columns:
            col_id = str(uuid.uuid4())
        seen_columns.add(col_id)
        title = str(col.get('title') or '').strip() or 'Untitled'
        color = col.get('color') or '#9aa0a6'
        hidden = bool(col.get('hidden', False))
        is_done = _truthy(col['is_done']) if 'is_done' in col else title.lower().startswith('done')
        cards_payload = col.get('cards') if isinstance(col.get('cards'), list) else []
        normalized_cards = []
        for card in cards_payload:
            sanitized = _sanitize_card(card)
            if not sanitized:
                continue
            if sanitized['id'] in seen_ids:
                sanitized['id'] = str(uuid.uuid4())
            seen_ids.add(sanitized['id'])
            normalized_cards.append(sanitized)
        is_current = _truthy(col.get('is_current_done', False)) and not seen_current
        seen_current = seen_current or is_current
        normalized_columns.append({'id': col_id, 'title': title, 'color': color, 'hidden': hidden,
                                   'is_done': is_done or is_current, 'is_current_done': is_current,
                                   'stacked': _truthy(col.get('stacked', False)),
                                   'stack_group': _stack_group(col.get('stack_group')) or 1,
                                   'counts_as_work': _truthy(col.get('counts_as_work', False)),
                                   'cards': normalized_cards})

    _ensure_global_orders(normalized_columns)

    normalized_projects = []
    seen_projects = set()
    for proj in data['projects']:
        if not isinstance(proj, dict):
            continue
        name = (proj.get('name') or '').strip()
        if not name or name in seen_projects:
            continue
        normalized_projects.append(dict({'name': name, 'color': proj.get('color') or DEFAULT_CARD_COLOR},
                                        **_project_extras(proj)))
        seen_projects.add(name)

    data['columns'] = normalized_columns
    data['projects'] = normalized_projects
    if 'sprints' in data:
        data['sprints'] = _clean_sprints(data['sprints'])
    return data


def _clean_sprints(raw):
    """Valid sprint rows from an import payload (unknown fields dropped, at most one active)."""
    out, seen, active = [], set(), False
    for sp in raw if isinstance(raw, list) else []:
        if not isinstance(sp, dict) or not isinstance(sp.get('id'), str) or sp['id'] in seen:
            continue
        end = sp.get('end_date')
        if not isinstance(end, str) or not db.DATE_RE.fullmatch(end):
            continue
        state = sp.get('state') if sp.get('state') in ('planned', 'active', 'closed') else 'planned'
        if state == 'active':
            state, active = ('planned' if active else 'active'), True
        seen.add(sp['id'])
        row = {k: sp.get(k) for k in ('start_date', 'started_at', 'closed_at', 'committed', 'completed', 'carried', 'added')}
        row.update(id=sp['id'], name=str(sp.get('name') or '').strip() or 'Sprint ' + end[5:].replace('-', '/'),
                   goal=str(sp.get('goal') or ''), end_date=end, state=state)
        out.append(row)
    return out


def _source():
    """Who made this change: the X-Perkan-Source header (ui, mcp, ...) or 'api'."""
    return (request.headers.get('X-Perkan-Source') or 'api').strip()[:20] or 'api'


def _backdated_at(data, previous_at=None):
    """The back-dated time of a move or creation: `started_ago_minutes` (minutes before now) or `at` (UTC ISO),
    never both. Returns (at, error): (None, None) when neither is given, (None, message) when it is invalid, in the
    future or earlier than `previous_at` (the card's latest history row)."""
    has_ago, has_at = data.get('started_ago_minutes') is not None, data.get('at') is not None
    if not has_ago and not has_at:
        return None, None
    if has_ago and has_at:
        return None, 'give started_ago_minutes or at, not both'
    now = datetime.now(timezone.utc).replace(microsecond=0)
    if has_ago:
        minutes = _finite_or_none(data['started_ago_minutes'])
        if minutes is None or isinstance(data['started_ago_minutes'], bool) or minutes < 0:
            return None, 'started_ago_minutes must be a number of minutes, 0 or more'
        try:
            when = now - timedelta(minutes=minutes)
        except OverflowError:
            return None, 'started_ago_minutes is too large'
    else:
        text = str(data['at']).strip()
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z', text):
            return None, 'at must be an ISO UTC timestamp like 2026-12-15T14:30:00Z'
        try:
            when = datetime.strptime(text, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
        except ValueError:
            return None, 'at is not a valid timestamp'
    if when > now:
        return None, 'the start time cannot be in the future'
    if when.year < 1970:
        return None, 'the start time is too far in the past'
    at = when.strftime('%Y-%m-%dT%H:%M:%SZ')
    if previous_at and at < previous_at:
        return None, f'the start time cannot be earlier than the card\'s previous column change ({previous_at})'
    return at, None


def _close_request(data, previous_at=None):
    """The scheduled close asked for in a request: `close_at` (UTC ISO) or `close_after_minutes` (a number above 0,
    counted from now), never both; null or an empty string cancels. Returns (present, close_at, error): present is
    False when the request does not mention either, close_at None means cancel. A time in the past is accepted (the
    card closes at once) but not before `previous_at`, the card's latest column change."""
    has_at, has_after = 'close_at' in data, 'close_after_minutes' in data
    if not has_at and not has_after:
        return False, None, None
    if has_at and has_after and data['close_at'] not in (None, '') and data['close_after_minutes'] not in (None, ''):
        return True, None, 'give close_at or close_after_minutes, not both'
    key = 'close_at' if data.get('close_at') not in (None, '') or not has_after else 'close_after_minutes'
    value = data.get(key)
    if value in (None, ''):
        return True, None, None
    if key == 'close_after_minutes':
        minutes = _finite_or_none(value)
        if minutes is None or isinstance(value, bool) or minutes <= 0:
            return True, None, 'close_after_minutes must be a number of minutes above 0'
        try:
            when = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(minutes=minutes)
        except OverflowError:
            return True, None, 'close_after_minutes is too large'
        if when.year > 9000:
            return True, None, 'close_after_minutes is too large'
        at = when.strftime('%Y-%m-%dT%H:%M:%SZ')
    else:
        text = str(value).strip()
        try:
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z', text):
                raise ValueError
            when = datetime.strptime(text, '%Y-%m-%dT%H:%M:%SZ')
        except ValueError:
            return True, None, 'close_at must be an ISO UTC timestamp like 2026-12-15T14:30:00Z'
        if when.year < 1970:
            return True, None, 'close_at is too far in the past'
        at = text
    if previous_at and at < previous_at:
        return True, None, f"close_at cannot be earlier than the card's previous column change ({previous_at})"
    return True, at, None


@app.before_request
def _apply_scheduled_closes():
    """Lazily close cards whose close_at has passed, before any page or API call is served. The cheap check
    needs no write lock; the closing itself re-selects inside an exclusive transaction, so workers racing on the
    same card write one history row."""
    if request.path.startswith('/static/'):
        return
    close_due_cards()


def close_due_cards():
    with db.read() as conn:
        due = db.has_due_close(conn)
    if due:
        with db.write() as conn:
            return db.close_due(conn)
    return 0


def _close_tick():
    while True:
        time.sleep(CLOSE_TICK_SECONDS)
        try:
            close_due_cards()
        except Exception:
            app.logger.exception('Scheduled close tick failed')


@app.errorhandler(db.SprintError)
def _sprint_error(err):
    return jsonify({'error': str(err)}), err.status


def _sprint_target(conn, ref):
    """Sprint id for a card's `sprint` argument: an id, "active", or ""/"backlog" (= None, the backlog)."""
    if ref in (None, '', 'backlog', 'none'):
        return None
    if ref == 'active':
        sid = db.active_sprint(conn)
        if sid is None:
            raise db.SprintError('there is no active sprint')
        return sid
    sid = db.resolve_sprint(conn, ref)
    if sid is None:
        raise db.SprintError('sprint not found', 404)
    return sid


def _finite_or_none(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _truthy(value):
    return str(value).strip().lower() in ('1', 'true', 'yes', 'on')


def _stack_group(value):
    """A stack group number (1 or more), or None when absent or not a positive whole number."""
    n = _int_or_none(value)
    return n if n is not None and n >= 1 else None


def _int_or_none(value):
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _generate_unique_color(conn, attempts=32):
    existing = {(r['color'] or '').lower() for r in conn.execute('SELECT color FROM projects') if r['color']}
    for _ in range(attempts):
        color = f"#{random.randint(0, 0xFFFFFF):06x}"
        if color.lower() not in existing:
            return color
    return f"#{random.randint(0, 0xFFFFFF):06x}"


def _find_project(conn, project_name):
    if not project_name:
        return None
    return db.get_project(conn, project_name)


def _ensure_project(conn, project_name):
    project_name = (project_name or '').strip()
    if not project_name:
        return None
    existing = _find_project(conn, project_name)
    if existing:
        return existing
    color = _generate_unique_color(conn)
    conn.execute('INSERT INTO projects (name, color) VALUES (?,?)', (project_name, color))
    return {'name': project_name, 'color': color}


def _ensure_data_file():
    """Create the schema, importing a legacy kanban.json on first run."""
    db.init(_normalize_board, DEFAULT_BOARD)


MAX_TAGS = 20
MAX_TAG_LENGTH = 40


def _clean_tags(raw):
    """Tags as a list of short lower-case strings: trimmed, empties and repeats dropped, first-seen order.
    A string is accepted too (some clients send arrays as text): one that parses as a JSON array is read as
    that array, any other is a comma-separated list."""
    if isinstance(raw, str):
        text = raw.strip()
        parsed = None
        if text.startswith('['):
            try:
                parsed = json.loads(text)
            except ValueError:
                parsed = None
        raw = parsed if isinstance(parsed, list) else text.split(',')
    cleaned = []
    if isinstance(raw, (list, tuple)):
        for item in raw:
            tag = ' '.join(str(item or '').split()).lower()[:MAX_TAG_LENGTH]
            if tag and tag not in cleaned:
                cleaned.append(tag)
    return cleaned[:MAX_TAGS]


def _apply_description_edits(description, raw_edits):
    """Apply find-and-replace edits, in order, to `description`. Returns (new_text, replacements, error) where
    error is (message, status) or None. `raw_edits` is a list of {find, replace, replaceAll?}, or a JSON string of
    one (some clients send arrays as text). Each find must match exactly once unless replaceAll is true; any miss
    refuses the whole list, and the caller saves nothing."""
    if isinstance(raw_edits, str):
        try:
            raw_edits = json.loads(raw_edits)
        except ValueError:
            return None, 0, ('description_edits must be a list of {find, replace, replaceAll?} objects', 400)
    if not isinstance(raw_edits, list) or not raw_edits:
        return None, 0, ('description_edits must be a non-empty list of {find, replace, replaceAll?} objects', 400)
    text = description
    total = 0
    for i, edit in enumerate(raw_edits, 1):
        if not isinstance(edit, dict) or not isinstance(edit.get('find'), str) or not edit['find'] \
                or not isinstance(edit.get('replace', ''), str):
            return None, 0, (f'description_edits[{i}] needs a non-empty string "find" and a string "replace"', 400)
        count = text.count(edit['find'])
        if count == 0:
            return None, 0, (f'description_edits[{i}]: "find" matched 0 times; nothing was changed', 409)
        if count > 1 and not _truthy(edit.get('replaceAll')):
            return None, 0, (f'description_edits[{i}]: "find" matched {count} times; make it unique or set '
                             'replaceAll; nothing was changed', 409)
        text = text.replace(edit['find'], edit.get('replace', ''))
        total += count
    return text, total, None


def _clean_links(raw_links):
    """Return a list of {'text','url'} objects with minimal validation."""
    cleaned = []
    if isinstance(raw_links, list):
        for item in raw_links:
            if not isinstance(item, dict):
                continue
            text = str(item.get('text', '') or '').strip()
            url = str(item.get('url', '') or '').strip()
            if not url:
                continue
            cleaned.append({'text': text or url, 'url': url})
    return cleaned


def _project_extras(data, only_present=False):
    """The optional project fields (repo_path, repo_url, notes, links) found in `data`, cleaned.
    Empty values are dropped, except with only_present, where a key that was sent stays (to clear it)."""
    extras = {}
    for key in db.PROJECT_TEXT_FIELDS:
        if key in data:
            value = str(data[key] or '').strip()
            if value or only_present:
                extras[key] = value
    if 'links' in data:
        links = _clean_links(data['links'])
        if links or only_present:
            extras['links'] = links
    return extras


def _merge_boards(existing, incoming):
    base = copy.deepcopy(_normalize_board(copy.deepcopy(existing)))
    incoming_board = _normalize_board(copy.deepcopy(incoming))

    columns_lookup = {col['id']: col for col in base.get('columns', [])}
    for inc_col in incoming_board.get('columns', []):
        col_id = inc_col['id']
        if col_id in columns_lookup:
            target = columns_lookup[col_id]
            target['title'] = inc_col.get('title', target['title'])
            target['color'] = inc_col.get('color', target.get('color'))
            target['hidden'] = bool(inc_col.get('hidden', target.get('hidden', False)))
            if 'is_done' in inc_col:
                target['is_done'] = _truthy(inc_col['is_done'])
            existing_ids = {card['id'] for card in target.get('cards', [])}
            for card in inc_col.get('cards', []):
                sanitized = _sanitize_card(card)
                if not sanitized:
                    continue
                if sanitized['id'] in existing_ids:
                    sanitized['id'] = str(uuid.uuid4())
                existing_ids.add(sanitized['id'])
                target.setdefault('cards', []).append(sanitized)
        else:
            base.setdefault('columns', []).append(copy.deepcopy(inc_col))
            columns_lookup[col_id] = base['columns'][-1]

    projects = base.setdefault('projects', [])
    project_lookup = {proj['name']: proj for proj in projects if proj.get('name')}
    for proj in incoming_board.get('projects', []):
        name = proj.get('name')
        if not name:
            continue
        if name in project_lookup:
            if proj.get('color'):
                project_lookup[name]['color'] = proj['color']
            project_lookup[name].update(_project_extras(proj))     # an import fills in, never blanks
        else:
            projects.append(dict({'name': name, 'color': proj.get('color') or DEFAULT_CARD_COLOR},
                                 **_project_extras(proj)))
            project_lookup[name] = projects[-1]

    return _normalize_board(base)



# Make sure the database exists as soon as the app module loads
_ensure_data_file()


@app.route('/')
def index():
    return render_template('index.html')


@app.route('/list')
def list_view():
    # the List page was removed (the Sprints page covers it); keep old bookmarks working, with ?project= intact
    query = request.query_string.decode()
    return redirect('/sprints' + ('?' + query if query else ''))


@app.route('/sprints')
def sprints_view():
    return render_template('sprints.html')


@app.route('/projectsummary')
def projectsummary_view():
    return render_template('projectsummary.html')


@app.route('/burnup')
def burnup_view():
    return render_template('burnup.html')


@app.route('/settings')
def settings_view():
    return render_template('settings.html', version=APP_VERSION)


@app.route('/card/new')
def new_card_page():
    """A blank card page: the form that creates a card (`?column=` and `?project=` pre-fill it)."""
    return render_template('card.html', card_id='', found=True, is_new=True)


@app.route('/card/<card_id>')
def card_page(card_id):
    """One card as a full page with its own URL. An unknown or deleted id gets the same page with a 404 status,
    which shows a "card not found" message instead of an error."""
    with db.read() as conn:
        card, _column_id = db.get_card(conn, card_id)
    return render_template('card.html', card_id=card_id, found=card is not None), 200 if card else 404


@app.route('/api/board', methods=['GET'])
def get_board():
    # Hidden columns (and their cards) are left out unless ?include_hidden=true
    with db.read() as conn:
        return jsonify(db.load_board(conn, include_hidden=_truthy(request.args.get('include_hidden')),
                                     include_closed=_truthy(request.args.get('include_closed'))))


@app.route('/api/board/export', methods=['GET'])
def export_board():
    with db.read() as conn:
        board = db.load_board(conn, include_hidden=True, include_closed=True)   # a backup must contain everything
        board['sprints'] = db.list_sprints(conn, include_closed=True)
    return Response(json.dumps(board, indent=2), mimetype='application/json',
                    headers={'Content-Disposition': 'attachment; filename=kanban.json'})


@app.route('/api/board/import', methods=['POST'])
def import_board():
    upload = request.files.get('file')
    if not upload:
        return jsonify({'error': 'Import file is required'}), 400
    try:
        payload = json.load(upload)
    except json.JSONDecodeError:
        return jsonify({'error': 'Uploaded file is not valid JSON'}), 400

    mode = (request.form.get('mode') or 'merge').lower()
    if mode not in {'merge', 'replace'}:
        mode = 'merge'

    with db.write() as conn:
        if mode == 'replace':
            board = _normalize_board(payload)
        else:
            board = _merge_boards(db.load_board(conn, include_hidden=True), payload)
        db.replace_board(conn, board)
    return jsonify({'status': 'ok', 'mode': mode})


@app.route('/api/cards', methods=['GET'])
def get_cards():
    """Cards in global order. Filters: column, project, assignee, query; paging: limit, offset.
    Cards in hidden columns are skipped unless include_hidden=true or `column` names that column."""
    args = request.args
    limit = offset = None
    if args.get('limit') not in (None, ''):
        limit = _int_or_none(args.get('limit'))
        if limit is None or limit < 0:
            return jsonify({'error': 'limit must be a non-negative integer'}), 400
    if args.get('offset') not in (None, ''):
        offset = _int_or_none(args.get('offset'))
        if offset is None or offset < 0:
            return jsonify({'error': 'offset must be a non-negative integer'}), 400
    with db.read() as conn:
        cards, total = db.list_cards(
            conn, column=args.get('column') or None, project=args.get('project') or None,
            assignee=args.get('assignee') or None, tag=args.get('tag') or None, query=args.get('query') or None,
            limit=limit, offset=offset or 0, include_hidden=_truthy(args.get('include_hidden')),
            meeting=_truthy(args.get('meeting')) if args.get('meeting') not in (None, '') else None,
            outlier=_truthy(args.get('outlier')) if args.get('outlier') not in (None, '') else None,
            sprint=args.get('sprint') or None, include_closed=_truthy(args.get('include_closed')))
    return jsonify({'cards': cards, 'total': total})


@app.route('/api/card/<card_id>', methods=['GET'])
def get_card(card_id):
    """One card with its column id (the same shape as a card in /api/cards)."""
    with db.read() as conn:
        card, column_id = db.get_card(conn, card_id)
    if card is None:
        return jsonify({'error': 'card not found'}), 404
    return jsonify(dict(card, column=column_id))


@app.route('/api/card/<card_id>/similar', methods=['GET'])
def get_similar_cards(card_id):
    """The finished cards most like this one with their minutes worked (plain text matching, read-only)."""
    limit = 8
    if request.args.get('limit') not in (None, ''):
        limit = _int_or_none(request.args.get('limit'))
        if limit is None or not 1 <= limit <= 15:
            return jsonify({'error': 'limit must be an integer from 1 to 15'}), 400
    with db.read() as conn:
        out = db.similar_cards(conn, card_id, limit)
    if out is None:
        return jsonify({'error': 'card not found'}), 404
    return jsonify(out)


@app.route('/api/card', methods=['POST'])
def create_card():
    data = request.get_json() or {}
    title = data.get('title')
    description = data.get('description', '')
    column_id = data.get('column', 'todo')
    color = data.get('color')
    project_name = (data.get('project') or '').strip()
    assignee = (data.get('assignee') or '').strip()
    links = _clean_links(data.get('links'))
    tags = _clean_tags(data.get('tags'))
    meeting = _truthy(data.get('meeting'))
    outlier = _truthy(data.get('outlier'))
    position = _int_or_none(data.get('position'))  # optional index within the column
    if not title:
        return jsonify({'error': 'title required'}), 400

    with db.write() as conn:
        column_id = db.resolve_column(conn, column_id)
        if column_id is None:
            return jsonify({'error': 'column not found'}), 404
        if 'sprint' in data:
            sprint_id = _sprint_target(conn, data.get('sprint'))
        elif column_id != db.list_columns(conn, include_hidden=True)[0]['id']:
            # created past the first column (work already under way or done): it belongs to the active sprint
            sprint_id = db.active_sprint(conn)
        else:
            sprint_id = None
        card = {
            'id': str(uuid.uuid4()),
            'title': title,
            'description': description,
            'links': links,
            'tags': tags
        }
        if meeting:
            card['meeting'] = True
        if outlier:
            card['outlier'] = True
        try:
            _apply_estimates(card, data)
        except ValueError as err:
            return jsonify({'error': str(err)}), 400
        if assignee:
            card['assignee'] = assignee
        project_details = None
        if project_name:
            project_details = _ensure_project(conn, project_name)
            card['project'] = project_name
            if project_details and project_details.get('color'):
                card['color'] = project_details['color']

        if color and not project_details:
            card['color'] = color
        if 'color' not in card:
            card['color'] = DEFAULT_CARD_COLOR

        explicit = _finite_or_none(data.get('order'))
        if explicit is not None:
            card['order'] = db.order_for_explicit(conn, explicit)
        elif position is not None:
            card['order'] = db.order_for_position(conn, column_id, position)
        else:
            card['order'] = db.end_order(conn)   # default: after everything else
        backdated, err = _backdated_at(data)
        if err:
            return jsonify({'error': err}), 400
        card['created_at'] = backdated or db.now_iso()
        close_requested, close_at, err = _close_request(data, card['created_at'])
        if err:
            return jsonify({'error': err}), 400
        if close_requested and close_at:
            is_done = conn.execute('SELECT is_done FROM columns WHERE id = ?', (column_id,)).fetchone()
            if is_done and is_done['is_done']:
                return jsonify({'error': 'the card is created in a done column; there is nothing to close'}), 400
            if column_id == db.list_columns(conn, include_hidden=True)[0]['id'] and not (
                    sprint_id and sprint_id == db.active_sprint(conn)):
                return jsonify({'error': 'only cards in the active sprint can leave the first column, so '
                                         'only they can be scheduled to close; add the card to the active sprint first'}), 409
            card['close_at'] = close_at
        db.insert_card(conn, column_id, card)
        db.record_move(conn, card['id'], None, column_id, 'backdated' if backdated else _source(), at=card['created_at'])
        if sprint_id:
            db.set_card_sprint(conn, card['id'], sprint_id, _source())
            if backdated:      # created for work already under way: it joins the sprint then too
                conn.execute('UPDATE card_sprint_history SET at = ? WHERE card_id = ?', (backdated, card['id']))
        db.close_due(conn)
        card, _col = db.get_card(conn, card['id'])
        return jsonify(card), 201


@app.route('/api/card/<card_id>', methods=['PUT'])
def update_card(card_id):
    data = request.get_json() or {}
    target_col = data.get('column')
    position = _int_or_none(data.get('position'))  # optional integer
    order = data.get('order')
    title = data.get('title')
    description = data.get('description')
    edits = data.get('description_edits')
    color = data.get('color')
    links = data.get('links')
    project_payload = data.get('project') if 'project' in data else None
    assignee_payload = data.get('assignee') if 'assignee' in data else None

    if edits is not None and description is not None:
        return jsonify({'error': 'send either description or description_edits, not both: they edit the same text'}), 400

    with db.write() as conn:
        card_obj, original_column_id = db.get_card(conn, card_id)
        if card_obj is None:
            return jsonify({'error': 'card not found'}), 404
        replacements = None
        if edits is not None:
            new_text, replacements, err = _apply_description_edits(card_obj.get('description') or '', edits)
            if err:
                return jsonify({'error': err[0]}), err[1]
            description = new_text
        sprint_change = 'sprint' in data
        sprint_id = _sprint_target(conn, data.get('sprint')) if sprint_change else None
        if target_col:
            target_col = db.resolve_column(conn, target_col)
            if target_col is None:
                return jsonify({'error': 'target column not found'}), 404

        destination_column_id = target_col or original_column_id
        if destination_column_id != original_column_id:
            todo_id = db.list_columns(conn, include_hidden=True)[0]['id']
            card_sprint = sprint_id if sprint_change else card_obj.get('sprint')
            if original_column_id == todo_id and (not card_sprint or card_sprint != db.active_sprint(conn)):
                return jsonify({'error': 'only cards in the active sprint can move out of the first column; '
                                         'add the card to the active sprint first'}), 409

        # update fields
        if title is not None:
            card_obj['title'] = title
        if description is not None:
            card_obj['description'] = description
        if color is not None:
            card_obj['color'] = color
        if project_payload is not None:
            normalized_project = (project_payload or '').strip()
            if normalized_project:
                project_details = _ensure_project(conn, normalized_project)
                card_obj['project'] = normalized_project
                if project_details and project_details.get('color'):
                    card_obj['color'] = project_details['color']
            else:
                card_obj.pop('project', None)
                if color is None:
                    card_obj['color'] = DEFAULT_CARD_COLOR
        if assignee_payload is not None:
            normalized_assignee = (assignee_payload or '').strip()
            if normalized_assignee:
                card_obj['assignee'] = normalized_assignee
            else:
                card_obj.pop('assignee', None)
        if links is not None:
            card_obj['links'] = _clean_links(links)
        if data.get('tags') is not None:
            card_obj['tags'] = _clean_tags(data['tags'])
        if 'meeting' in data:
            if _truthy(data['meeting']):
                card_obj['meeting'] = True
            else:
                card_obj.pop('meeting', None)
        if 'outlier' in data:
            if _truthy(data['outlier']):
                card_obj['outlier'] = True
            else:
                card_obj.pop('outlier', None)
        try:
            _apply_estimates(card_obj, data)
        except ValueError as err:
            return jsonify({'error': str(err)}), 400 if 'locked' not in str(err) else 409
        if card_obj.get('project'):
            project_details = _find_project(conn, card_obj['project'])
            if project_details and project_details.get('color'):
                card_obj['color'] = project_details['color']
        elif 'color' not in card_obj:
            card_obj['color'] = DEFAULT_CARD_COLOR

        explicit = _finite_or_none(order)
        if explicit is not None:
            # an explicit order value wins (kept unique); position is ignored
            card_obj['order'] = db.order_for_explicit(conn, explicit, card_id)
        elif position is not None:
            # index among the destination column's other cards; rewrites only this card's order
            card_obj['order'] = db.order_for_position(conn, destination_column_id, position, card_id)
        # else: a plain column move keeps the card's order, so relative positions survive moves

        backdated = None
        if destination_column_id != original_column_id:
            history = db.card_history(conn, card_id)
            backdated, err = _backdated_at(data, history[-1]['at'] if history else None)
            if err:
                return jsonify({'error': err}), 400
        elif data.get('started_ago_minutes') is not None or data.get('at') is not None:
            return jsonify({'error': 'started_ago_minutes and at only apply when the card changes column'}), 400
        moved = destination_column_id != original_column_id
        if moved:
            card_obj.pop('close_at', None)      # a manual move cancels a scheduled close
        history = db.card_history(conn, card_id)
        close_requested, close_at, err = _close_request(data, backdated or (history[-1]['at'] if history else None))
        if err:
            return jsonify({'error': err}), 400
        if close_requested and close_at:
            is_done = conn.execute('SELECT is_done FROM columns WHERE id = ?', (destination_column_id,)).fetchone()
            if is_done and is_done['is_done']:
                return jsonify({'error': 'the card is in a done column; there is nothing to close'}), 400
            if destination_column_id == db.list_columns(conn, include_hidden=True)[0]['id']:
                card_sprint = sprint_id if sprint_change else card_obj.get('sprint')
                if not card_sprint or card_sprint != db.active_sprint(conn):
                    return jsonify({'error': 'only cards in the active sprint can leave the first column, so '
                                             'only they can be scheduled to close; add the card to the active sprint first'}), 409
        if close_requested:
            if close_at:
                card_obj['close_at'] = close_at
            else:
                card_obj.pop('close_at', None)
        db.update_card_row(conn, card_obj, destination_column_id)
        if moved:
            db.record_move(conn, card_id, original_column_id, destination_column_id,
                           'backdated' if backdated else _source(), at=backdated)
            if close_requested and close_at:    # the move cleared it; the request asks for a new one
                conn.execute('UPDATE cards SET close_at = ? WHERE id = ?', (close_at, card_id))
        if sprint_change:
            db.set_card_sprint(conn, card_id, sprint_id, _source())
        db.close_due(conn)
        card_obj, _col = db.get_card(conn, card_id)
        if replacements is not None:       # the caller has the text it edited; report the count instead
            card_obj.pop('description', None)
            card_obj['description_replacements'] = replacements
        return jsonify(card_obj)


STATS_COMPACT_FIELDS = ['project', 'completed_at', 'work_minutes', 'original_estimate', 'final_estimate']


@app.route('/api/stats', methods=['GET'])
def stats():
    """Durations in days per card (backlog, work, lead, time in current column) with summaries.
    Filters: project, sprint (id, active or backlog), created_since, completed_since (yyyy-mm-dd or ISO). by_sprint has committed/completed per sprint. cards=false leaves out the per-card rows."""
    args = request.args

    def bound(name):
        value = (args.get(name) or '').strip()
        if not value:
            return None, None
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
            value += 'T00:00:00Z'
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z', value):
            return None, f'{name} must be yyyy-mm-dd or an ISO UTC timestamp'
        return value, None

    created_since, err = bound('created_since')
    if err:
        return jsonify({'error': err}), 400
    completed_since, err = bound('completed_since')
    if err:
        return jsonify({'error': err}), 400
    fields = [f.strip() for f in (args.get('fields') or '').split(',') if f.strip()] or None
    if _truthy(args.get('compact')) and not fields:
        fields = STATS_COMPACT_FIELDS
    with db.read() as conn:
        result = db.card_stats(conn, project=args.get('project') or None,
                               created_since=created_since, completed_since=completed_since,
                               sprint=args.get('sprint') or None, fields=fields)
    if args.get('cards') is not None and not _truthy(args.get('cards')):
        result.pop('cards')
    elif _truthy(args.get('compact')):
        # columnar card list with no summaries: the shortest form, for lists of hundreds of cards
        columns = ['id'] + [f for f in fields if f != 'id']
        result = {'as_of': result['as_of'], 'fields': columns,
                  'rows': [[r.get(f) for f in columns] for r in result['cards']]}
    return jsonify(result)


def _shift_sprint_join(conn, card_id, old_start, new_start):
    """A card back-dated to `new_start` (UTC ISO) that joined its current sprint at or after its old start (a card
    created or added to the sprint for work already under way) joins it at the new start too, so the back-dated time
    reaches the sprint's burn-up. The join moves by the same amount, never before the card's previous sprint row.
    A card that was already in the sprint before its old start is left alone."""
    row = conn.execute('SELECT sprint_id FROM cards WHERE id = ?', (card_id,)).fetchone()
    if row is None or not row['sprint_id']:
        return
    joins = conn.execute('SELECT id, at FROM card_sprint_history WHERE card_id = ? ORDER BY id', (card_id,)).fetchall()
    if not joins or joins[-1]['at'] < old_start:
        return
    delta = _parse_iso(old_start) - _parse_iso(new_start)
    shifted = (_parse_iso(joins[-1]['at']) - delta).strftime('%Y-%m-%dT%H:%M:%SZ')
    if len(joins) > 1:
        shifted = max(shifted, joins[-2]['at'])
    if shifted < joins[-1]['at']:
        conn.execute('UPDATE card_sprint_history SET at = ? WHERE id = ?', (shifted, joins[-1]['id']))


def _parse_iso(text):
    return datetime.strptime(text, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)


@app.route('/api/card/<card_id>/backdate', methods=['POST'])
def backdate_card(card_id):
    """Move the start of the card's current stay earlier by `minutes` ("I actually started earlier"): its latest
    history row, the move into the column it is in, is shifted back and marked 'backdated', and the sprint join moves with it when the card joined at or after the old start. Refused (400) when the
    shift would land before the card's previous history row, 409 when the card has no history row."""
    data = request.get_json() or {}
    minutes = _finite_or_none(data.get('minutes'))
    if minutes is None or isinstance(data.get('minutes'), bool) or minutes <= 0:
        return jsonify({'error': 'minutes must be a number greater than 0'}), 400
    with db.write() as conn:
        card, _col = db.get_card(conn, card_id)
        if card is None:
            return jsonify({'error': 'card not found'}), 404
        rows = conn.execute('SELECT id, at FROM card_history WHERE card_id = ? ORDER BY id', (card_id,)).fetchall()
        if not rows:
            return jsonify({'error': 'the card has no recorded column history to back-date'}), 409
        last = rows[-1]
        try:
            moved = datetime.strptime(last['at'], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc) - timedelta(minutes=minutes)
        except OverflowError:
            return jsonify({'error': 'minutes is too large'}), 400
        if moved.year < 1970:
            return jsonify({'error': 'minutes is too large'}), 400
        at = moved.strftime('%Y-%m-%dT%H:%M:%SZ')
        if len(rows) > 1 and at < rows[-2]['at']:
            return jsonify({'error': f"the start cannot be earlier than the card's previous column change ({rows[-2]['at']})"}), 400
        conn.execute("UPDATE card_history SET at = ?, source = 'backdated' WHERE id = ?", (at, last['id']))
        _shift_sprint_join(conn, card_id, last['at'], at)
    return jsonify({'id': card_id, 'started_at': at, 'moved_back_minutes': minutes})


@app.route('/api/card/<card_id>/history', methods=['GET'])
def card_history(card_id):
    """Column-change history, oldest first, plus the dates and the time per column derived from it."""
    with db.read() as conn:
        card, column_id = db.get_card(conn, card_id)
        if card is None:
            return jsonify({'error': 'card not found'}), 404
        history = db.card_history(conn, card_id)
        time_in_columns = db.card_time_in_columns(conn, card_id)
        notes = db.card_notes(conn, card_id)
        merged = db.merged_activity(conn, card_id)
    out = {'id': card_id, 'column': column_id, 'created_at': card.get('created_at'),
           'started_at': card.get('started_at'), 'completed_at': card.get('completed_at'),
           'column_since': card.get('column_since'), 'history': history,
           'time_in_columns': time_in_columns, 'notes': notes,
           'estimates': db.card_estimates(
               card, time_in_columns['work_minutes'] if time_in_columns['known'] else None)}
    if card.get('estimate_source'):
        out['estimates']['estimate_source'] = card['estimate_source']     # who set the final estimate (only when there is one)
    if merged:
        out['merged_activity'] = merged     # moves of cards merged into this one; not part of the dates above
    return jsonify(out)


@app.route('/api/card/<card_id>/notes', methods=['POST'])
def add_card_note(card_id):
    """Append a progress note to a card without touching its description. Returns the note, not the card."""
    data = request.get_json(silent=True)
    text = data.get('text') if isinstance(data, dict) else None
    if not isinstance(text, str) or not text.strip():
        return jsonify({'error': 'text required'}), 400
    with db.write() as conn:
        card, _column_id = db.get_card(conn, card_id)
        if card is None:
            return jsonify({'error': 'card not found'}), 404
        note = db.add_card_note(conn, card_id, text.strip(), _source())
    return jsonify({'id': card_id, 'note': note}), 201


@app.route('/api/card/<card_id>/notes/<int:note_id>', methods=['PUT'])
def update_card_note(card_id, note_id):
    """Edit a note's text. The note keeps its id, time and source; edited_at records the edit."""
    data = request.get_json(silent=True)
    text = data.get('text') if isinstance(data, dict) else None
    if not isinstance(text, str) or not text.strip():
        return jsonify({'error': 'text required'}), 400
    with db.write() as conn:
        note = db.update_card_note(conn, card_id, note_id, text.strip())
    if note is None:
        return jsonify({'error': 'note not found'}), 404
    return jsonify({'id': card_id, 'note': note})


@app.route('/api/card/<card_id>/notes/<int:note_id>', methods=['DELETE'])
def delete_card_note(card_id, note_id):
    """Remove a note entirely; nothing of it is kept."""
    with db.write() as conn:
        removed = db.delete_card_note(conn, card_id, note_id)
    if not removed:
        return jsonify({'error': 'note not found'}), 404
    return jsonify({'id': card_id, 'deleted': note_id})


@app.route('/api/card/<card_id>/links', methods=['POST', 'DELETE'])
def card_link(card_id):
    """POST adds one link (or updates the text of the one with the same url); DELETE removes one by url.
    Only that link changes; the others are neither read nor resent. Returns the card's links."""
    data = request.get_json(silent=True)
    data = data if isinstance(data, dict) else {}
    url = data.get('url')
    url = url.strip() if isinstance(url, str) else ''
    if not url:
        return jsonify({'error': 'url required'}), 400
    with db.write() as conn:
        card, _column_id = db.get_card(conn, card_id)
        if card is None:
            return jsonify({'error': 'card not found'}), 404
        if request.method == 'POST':
            text = data.get('text')
            text = text.strip() if isinstance(text, str) else ''
            created = db.add_card_link(conn, card_id, url, text or url)
            status = 201 if created else 200
        else:
            if not db.remove_card_link(conn, card_id, url):
                return jsonify({'error': 'link not found on this card'}), 404
            status = 200
        links = db._links_for(conn, [card_id]).get(card_id, [])
    return jsonify({'id': card_id, 'links': links}), status


@app.route('/api/card/<card_id>', methods=['DELETE'])
def delete_card(card_id):
    with db.write() as conn:
        deleted = conn.execute('DELETE FROM cards WHERE id = ?', (card_id,)).rowcount
    if deleted:
        return jsonify({'deleted': True})
    return jsonify({'error': 'card not found'}), 404


@app.route('/api/columns', methods=['GET'])
def get_columns():
    with db.read() as conn:
        cols = db.list_columns(conn, include_hidden=_truthy(request.args.get('include_hidden')))
        current = db.current_done_column(conn)
    return jsonify({'columns': cols, 'current_done': current})


@app.route('/api/column', methods=['POST'])
def create_column():
    data = request.get_json() or {}
    title = data.get('title')
    position = _int_or_none(data.get('position'))
    color = data.get('color') or '#9aa0a6'
    if not title:
        return jsonify({'error': 'title required'}), 400

    def _slug(s):
        s = s.lower()
        s = re.sub(r'[^a-z0-9]+', '-', s).strip('-')
        return s or str(uuid.uuid4())

    hidden = _truthy(data.get('hidden', False))
    is_current_done = _truthy(data.get('is_current_done', False))
    is_done = _truthy(data.get('is_done', False)) or is_current_done
    stacked = _truthy(data.get('stacked', False))
    stack_group = _stack_group(data.get('stack_group')) or 1
    counts_as_work = _truthy(data.get('counts_as_work', False))
    with db.write() as conn:
        ids = db.column_ids(conn)
        col_id = _slug(title)
        if col_id in ids:
            col_id = f"{col_id}-{str(uuid.uuid4())[:8]}"
        conn.execute('INSERT INTO columns (id, title, color, hidden, position, is_done, stacked, stack_group, counts_as_work) '
                     'VALUES (?,?,?,?,?,?,?,?,?)',
                     (col_id, title, color, 1 if hidden else 0, len(ids), 1 if is_done else 0, 1 if stacked else 0,
                      stack_group, 1 if counts_as_work else 0))
        if position is not None and position < len(ids):
            ids.insert(max(0, position), col_id)
        else:
            ids.append(col_id)
        db.place_columns(conn, ids)
        if is_current_done:
            db.set_current_done(conn, col_id)
    return jsonify({'id': col_id, 'title': title, 'cards': [], 'color': color, 'hidden': hidden,
                    'is_done': is_done, 'is_current_done': is_current_done, 'stacked': stacked,
                    'stack_group': stack_group, 'counts_as_work': counts_as_work}), 201


@app.route('/api/column/<col_id>', methods=['PUT'])
def update_column(col_id):
    data = request.get_json() or {}
    title = data.get('title')
    position = _int_or_none(data.get('position'))
    color = data.get('color')
    hidden = data.get('hidden')
    is_done = data.get('is_done')
    is_current_done = data.get('is_current_done')
    stacked = data.get('stacked')
    stack_group = _stack_group(data.get('stack_group'))
    counts_as_work = data.get('counts_as_work')
    with db.write() as conn:
        ids = db.column_ids(conn)
        if col_id not in ids:
            return jsonify({'error': 'column not found'}), 404
        if title is not None:
            conn.execute('UPDATE columns SET title = ? WHERE id = ?', (title, col_id))
        if color is not None:
            conn.execute('UPDATE columns SET color = ? WHERE id = ?', (color, col_id))
        if hidden is not None:
            conn.execute('UPDATE columns SET hidden = ? WHERE id = ?', (1 if hidden else 0, col_id))
        if counts_as_work is not None:
            conn.execute('UPDATE columns SET counts_as_work = ? WHERE id = ?',
                         (1 if _truthy(counts_as_work) else 0, col_id))
        if stacked is not None:
            conn.execute('UPDATE columns SET stacked = ? WHERE id = ?',
                         (1 if _truthy(stacked) else 0, col_id))
        if stack_group is not None:
            conn.execute('UPDATE columns SET stack_group = ? WHERE id = ?', (stack_group, col_id))
        if is_done is not None:
            conn.execute('UPDATE columns SET is_done = ? WHERE id = ?', (1 if _truthy(is_done) else 0, col_id))
            if not _truthy(is_done):  # a column that is not a done column cannot be the current one
                conn.execute('UPDATE columns SET is_current_done = 0 WHERE id = ?', (col_id,))
        if is_current_done is not None:
            if _truthy(is_current_done):
                db.set_current_done(conn, col_id)
            else:
                conn.execute('UPDATE columns SET is_current_done = 0 WHERE id = ?', (col_id,))
        if position is not None:
            ids.remove(col_id)
            ids.insert(min(max(0, position), len(ids)), col_id)
            db.place_columns(conn, ids)
        col = next(c for c in db.load_board(conn, include_hidden=True)['columns'] if c['id'] == col_id)
    return jsonify(col)


@app.route('/api/column/<col_id>', methods=['DELETE'])
def delete_column(col_id):
    data = request.get_json() or {}
    move_to = data.get('move_to')
    with db.write() as conn:
        ids = db.column_ids(conn)
        if col_id not in ids:
            return jsonify({'error': 'column not found'}), 404
        ids.remove(col_id)
        if move_to and move_to in ids:
            for (cid,) in conn.execute('SELECT id FROM cards WHERE column_id = ?', (col_id,)).fetchall():
                db.record_move(conn, cid, col_id, move_to, _source())
            conn.execute('UPDATE cards SET column_id = ? WHERE column_id = ?', (move_to, col_id))  # order values are kept
        conn.execute('DELETE FROM columns WHERE id = ?', (col_id,))  # cascades to any cards left behind
        db.place_columns(conn, ids)
    return jsonify({'deleted': True})


# ---------------------------------------------------------------- sprints

@app.route('/api/sprints', methods=['GET'])
def get_sprints():
    """Active sprint first, then planned by end date; closed sprints (newest first) only with include_closed=true."""
    with db.read() as conn:
        return jsonify({'sprints': db.list_sprints(conn, include_closed=_truthy(request.args.get('include_closed'))),
                        'today': db.today()})


@app.route('/api/sprint', methods=['POST'])
def create_sprint():
    data = request.get_json() or {}
    if not data.get('end_date'):
        return jsonify({'error': 'end_date required (yyyy-mm-dd; the sprint ends at the end of that day)'}), 400
    with db.write() as conn:
        sid = db.create_sprint(conn, data['end_date'], name=data.get('name'), goal=data.get('goal') or '',
                               start_date=data.get('start_date') or None)
        sprint = db.get_sprint(conn, sid)
        if _truthy(data.get('start')):
            db.start_sprint(conn, sid)
            sprint = db.get_sprint(conn, sid)
    return jsonify(sprint), 201


@app.route('/api/sprint/<sprint_id>', methods=['GET'])
def get_sprint(sprint_id):
    with db.read() as conn:
        sprint = db.get_sprint(conn, sprint_id)
    if sprint is None:
        return jsonify({'error': 'sprint not found'}), 404
    return jsonify(sprint)


@app.route('/api/sprint/active/burnup/summary', methods=['GET'])
def active_burnup_summary():
    """The active sprint's burn-up line for the header thumbnail (points, bands, total minutes and days).
    200 with sprint null when no sprint is active. See db.sprint_burnup_summary."""
    with db.read() as conn:
        return jsonify(db.sprint_burnup_summary(conn))


@app.route('/api/sprint/<sprint_id>/burnup', methods=['GET'])
def sprint_burnup(sprint_id):
    """Cumulative minutes spent on a sprint's cards (sprint id, or "active"); ?step=day (default) or hour;
    ?hide_non_working=true|false overrides the saved setting. See db.sprint_burnup."""
    with db.read() as conn:
        if sprint_id == 'active':
            sprint_id = db.active_sprint(conn)
            if sprint_id is None:
                return jsonify({'error': 'there is no active sprint'}), 404
        try:
            hide = request.args.get('hide_non_working')
            return jsonify(db.sprint_burnup(conn, sprint_id, step=request.args.get('step') or 'day',
                                            hide_non_working=None if hide in (None, '') else hide))
        except db.SprintError as err:
            return jsonify({'error': str(err)}), err.status


@app.route('/api/sprints/time-by-project', methods=['GET'])
def time_by_project_all_sprints():
    """Minutes by project summed over every sprint that has started. See db.time_by_project_all_sprints."""
    with db.read() as conn:
        return jsonify(db.time_by_project_all_sprints(conn))


@app.route('/api/sprints/hours', methods=['GET'])
def hours_by_sprint():
    """Tracked minutes per started sprint, oldest first (the burn-up page's bar chart). See db.hours_by_sprint."""
    with db.read() as conn:
        return jsonify(db.hours_by_sprint(conn))


@app.route('/api/project-summary', methods=['GET'])
def project_summary():
    """Time spent on one project's cards: ?project=<name> (required), ?bucket=day (default), week or month;
    ?hide_empty=true leaves days/weeks/months with no work off the axis.
    See db.project_summary."""
    name = request.args.get('project')
    if not name:
        return jsonify({'error': 'project is required'}), 400
    with db.read() as conn:
        try:
            return jsonify(db.project_summary(conn, name, bucket=request.args.get('bucket') or 'day',
                                              hide_empty=db.is_true(request.args.get('hide_empty'))))
        except db.SprintError as err:
            return jsonify({'error': str(err)}), err.status


def _calendar_payload(conn):
    out = db.get_calendar(conn)
    out['holidays'] = db.list_holidays(conn)
    return out


@app.route('/api/settings/calendar', methods=['GET'])
def get_calendar():
    """The working calendar: week (7 days, Monday first, each {day, on, start, end}), hide_non_working, day_hours (thumbnail override or null), holidays."""
    with db.read() as conn:
        return jsonify(_calendar_payload(conn))


@app.route('/api/settings/calendar', methods=['PUT'])
def put_calendar():
    """Body: week, hide_non_working and/or day_hours (whichever is given is saved). day_hours is the hours per
    workday the header burn-up thumbnail divides by; null or "" goes back to the working week's average day."""
    data = request.get_json() or {}
    with db.write() as conn:
        try:
            db.set_calendar(conn, week=data.get('week'), hide_non_working=data.get('hide_non_working'),
                            **({'day_hours': data['day_hours']} if 'day_hours' in data else {}))
        except db.SprintError as err:
            return jsonify({'error': str(err)}), err.status
        return jsonify(_calendar_payload(conn))


@app.route('/api/settings/holidays', methods=['POST'])
def add_holidays():
    """Body: any of text (one 'yyyy-mm-dd[..yyyy-mm-dd] [label]' per line, # comments allowed), dates (list of
    yyyy-mm-dd), or start with an optional end (a range, both days included), with an optional label for the
    dates and range. All or nothing: a bad line or range rejects the whole request."""
    data = request.get_json() or {}
    try:
        entries = db.parse_holiday_text(data.get('text') or '')
        label = (data.get('label') or '').strip()
        entries += db.parse_holiday_text('\n'.join(str(d) for d in data.get('dates') or []))
        if data.get('start'):
            entries += [(d, '') for d in db.holiday_range(data['start'], data.get('end') or None)]
        elif data.get('end'):
            return jsonify({'error': 'give a start date with the end date'}), 400
        if label:
            entries = [(d, l or label) for d, l in entries]
        if not entries:
            return jsonify({'error': 'give at least one date (yyyy-mm-dd)'}), 400
        with db.write() as conn:
            added = db.add_holidays(conn, entries)
            out = _calendar_payload(conn)
    except db.SprintError as err:
        return jsonify({'error': str(err)}), err.status
    out['added'] = added
    return jsonify(out), 201


@app.route('/api/settings/holidays/<date>', methods=['DELETE'])
def delete_holiday(date):
    with db.write() as conn:
        try:
            db.delete_holiday(conn, date)
        except db.SprintError as err:
            return jsonify({'error': str(err)}), err.status
        return jsonify(_calendar_payload(conn))


@app.route('/api/sprint/<sprint_id>', methods=['PUT'])
def update_sprint(sprint_id):
    data = request.get_json() or {}
    with db.write() as conn:
        db.update_sprint(conn, sprint_id, name=data.get('name'), goal=data.get('goal'),
                         start_date=data.get('start_date'), end_date=data.get('end_date'))
        return jsonify(db.get_sprint(conn, sprint_id))


@app.route('/api/sprint/<sprint_id>', methods=['DELETE'])
def delete_sprint(sprint_id):
    with db.write() as conn:
        db.delete_sprint(conn, sprint_id)
    return jsonify({'deleted': True})


@app.route('/api/sprint/<sprint_id>/start', methods=['POST'])
def start_sprint(sprint_id):
    data = request.get_json(silent=True) or {}
    with db.write() as conn:
        db.start_sprint(conn, sprint_id, start_date=data.get('start_date') or None)
        return jsonify(db.get_sprint(conn, sprint_id))


@app.route('/api/sprint/<sprint_id>/complete', methods=['POST'])
def complete_sprint(sprint_id):
    data = request.get_json(silent=True) or {}
    with db.write() as conn:
        result = db.complete_sprint(
            conn, sprint_id, unfinished=data.get('unfinished') or 'carry_over',
            next_sprint=data.get('next_sprint') or None, next_end_date=data.get('next_end_date') or None,
            next_start_date=data.get('next_start_date') or None,
            next_name=data.get('next_name') or None, start_next=_truthy(data.get('start_next', False)),
            source=_source())
    return jsonify(result)


@app.route('/api/card/<card_id>/sprint-history', methods=['GET'])
def card_sprint_history(card_id):
    with db.read() as conn:
        card, _col = db.get_card(conn, card_id)
        if card is None:
            return jsonify({'error': 'card not found'}), 404
        return jsonify({'id': card_id, 'sprint': card.get('sprint'), 'history': db.card_sprint_history(conn, card_id)})


@app.route('/api/merge-cards', methods=['POST'])
def merge_cards():
    """Merge card `source` into card `target` (the target survives, the source is deleted). Without confirm true
    nothing changes and the answer is a preview of what would be merged (merged: false)."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'JSON body required: {source, target, confirm}'}), 400
    source_id, target_id = data.get('source'), data.get('target')
    try:
        if not _truthy(data.get('confirm', False)):
            with db.read() as conn:
                preview = db.merge_preview(conn, source_id, target_id)
            return jsonify({'merged': False, 'confirmation_required': True, 'preview': preview,
                            'message': 'Nothing was changed. Merging deletes the source card; send confirm: true '
                                       'to merge it into the target.'})
        with db.write() as conn:
            result = db.merge_cards(conn, source_id, target_id)
    except db.MergeError as exc:
        return jsonify({'error': str(exc)}), exc.status
    return jsonify(result)


@app.route('/api/projects', methods=['GET'])
def get_projects():
    with db.read() as conn:
        projects = db.list_projects(conn)
    return jsonify({'projects': projects})


@app.route('/api/project', methods=['POST'])
def create_project():
    data = request.get_json() or {}
    name = (data.get('name') or '').strip()
    color = data.get('color')
    if not name:
        return jsonify({'error': 'name required'}), 400

    with db.write() as conn:
        names = db.project_names(conn)
        if name in names:
            return jsonify({'error': 'project name must be unique'}), 400
        if not color:
            color = _generate_unique_color(conn)
        conn.execute('INSERT INTO projects (name, color, repo_path, repo_url, notes, links) '
                     'VALUES (?,?,?,?,?,?)',
                     (name, color) + db.project_values(_project_extras(data)))
        project = _find_project(conn, name)
    return jsonify(project), 201


@app.route('/api/project/<int:project_idx>', methods=['PUT'])
def update_project(project_idx):
    data = request.get_json() or {}
    name = data.get('name')
    color = data.get('color')

    with db.write() as conn:
        names = db.project_names(conn)
        if project_idx < 0 or project_idx >= len(names):
            return jsonify({'error': 'project not found'}), 404
        current = names[project_idx]

        if name is not None:
            name = name.strip()
            if not name:
                return jsonify({'error': 'name required'}), 400
            if any(i != project_idx and n == name for i, n in enumerate(names)):
                return jsonify({'error': 'project name must be unique'}), 400
            if name != current:
                conn.execute('UPDATE projects SET name = ? WHERE name = ?', (name, current))
                conn.execute('UPDATE cards SET project = ?, color = (SELECT color FROM projects WHERE name = ?) WHERE project = ?',
                             (name, name, current))
                names[project_idx] = name
                current = name
        if color is not None:
            conn.execute('UPDATE projects SET color = ? WHERE name = ?', (color, current))
            conn.execute('UPDATE cards SET color = ? WHERE project = ?', (color or DEFAULT_CARD_COLOR, current))

        extras = _project_extras(data, only_present=True)
        if extras:
            merged = dict(_find_project(conn, current), **extras)
            conn.execute('UPDATE projects SET repo_path = ?, repo_url = ?, notes = ?, links = ? WHERE name = ?',
                         db.project_values(merged) + (current,))

        project = _find_project(conn, current)
    return jsonify(project)


@app.route('/api/project/<int:project_idx>', methods=['DELETE'])
def delete_project(project_idx):
    with db.write() as conn:
        names = db.project_names(conn)
        if project_idx < 0 or project_idx >= len(names):
            return jsonify({'error': 'project not found'}), 404
        removed = names[project_idx]
        conn.execute('UPDATE cards SET project = NULL, color = ? WHERE project = ?', (DEFAULT_CARD_COLOR, removed))
        conn.execute('DELETE FROM projects WHERE name = ?', (removed,))
    return jsonify({'deleted': True})


from mcp_server import mcp_bp  # noqa: E402
app.register_blueprint(mcp_bp)


def _start_close_tick():
    """One daemon thread per worker closes due cards even when nobody is reading the board. Safe with several
    workers (and across restarts): the closing is idempotent, see db.close_due."""
    if os.environ.get('PERKAN_CLOSE_TICK', '1') == '0':
        return
    threading.Thread(target=_close_tick, name='close-tick', daemon=True).start()


_start_close_tick()


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=True)
