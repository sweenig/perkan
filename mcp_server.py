"""Minimal stateless MCP server (Streamable HTTP transport) for PerKan.

Exposes the board through JSON-RPC 2.0 over POST /mcp. Every tool delegates to the
existing /api/* routes via Flask's in-process test client, so behavior and validation
are identical to the web UI. No authentication (the app has none).
"""
import json
import os
from urllib.parse import urlencode, urlparse

from flask import Blueprint, Response, current_app, jsonify, request

mcp_bp = Blueprint('mcp', __name__)

SERVER_INFO = {'name': 'perkan', 'version': '1.0.0'}
SUPPORTED_VERSIONS = ['2025-06-18', '2025-03-26', '2024-11-05']

_STR = {'type': 'string'}


def _obj(props, required=None):
    schema = {'type': 'object', 'properties': props}
    if required:
        schema['required'] = required
    return schema


_HIDDEN = {'include_hidden': {'type': 'boolean',
                              'description': 'Also include hidden columns (and their cards). Off by default.'}}

_DONE = {'type': 'boolean',
         'description': 'True for a done column: moving a card into it (from a non-done column) sets '
                        "the card's completed_at."}

_STACK = {'type': 'boolean',
          'description': 'True to stack the column: visible columns that are stacked and next to each other share '
                         'one horizontal slot on the board, top to bottom, splitting its height equally. A stacked '
                         'column with no stacked neighbour looks like a normal one. Only columns in the same stack_group '
                         'share a slot. Cards do not move.'}

_STACK_GROUP = {'type': 'integer', 'minimum': 1,
                'description': 'Stack group number (default 1). Stacked columns next to each other share one slot only '
                               'when they have the same group, so two stacks side by side use different numbers.'}

_WORK = {'type': 'boolean',
         'description': 'True if time a card spends in this column counts as time spent (work) on the sprint '
                        'burn-up page, e.g. In Progress. Leave off for waiting columns.'}

_SPRINT_ARG = {'type': 'string', 'description': 'Sprint id, "active" (the active sprint) or "backlog" (no sprint).'}
_DATE = {'type': 'string', 'description': 'yyyy-mm-dd; a sprint ends at the end of its end_date.'}

_LINKS = {
    'type': 'array',
    'description': 'Links attached to the card.',
    'items': _obj({'text': _STR, 'url': _STR}, ['url']),
}

_DESCRIPTION_EDITS = {
    'type': 'array',
    'description': 'Find-and-replace edits applied in order to the saved description, in one write. Each find must '
                   'match exactly once unless replaceAll is true; zero or several matches refuse the whole call with '
                   'the match count and change nothing. Example, ticking a box: '
                   '[{"find": "- [ ] Cause found", "replace": "- [x] Cause found"}]. Not with description.',
    'items': {'type': 'object',
              'properties': {'find': dict(_STR, description='Text to find (non-empty).'),
                             'replace': dict(_STR, description='Replacement text (empty deletes the match).'),
                             'replaceAll': {'type': 'boolean', 'description': 'Replace every match instead of requiring one.'}},
              'required': ['find', 'replace']}}

_TAGS = {
    'type': 'array',
    'description': 'Tags on the card: short, case-insensitive (stored lower-case), duplicates dropped, at most 20 '
                   'of up to 40 characters. On update the list replaces the card\'s tags; [] clears them.',
    'items': _STR,
}

_PROJECT_FIELDS = {
    'repo_path': dict(_STR, description='Local checkout where the project\'s work lives, e.g. /home/me/perkan.'),
    'repo_url': dict(_STR, description='Remote repository URL.'),
    'notes': dict(_STR, description='Free text about the project (test and deploy hints, portal, customer).'),
    'links': dict(_LINKS, description='Links for the project, e.g. a Confluence page or portal URL.'),
}


# ---------------------------------------------------------------------------
# Tool implementations. Each returns (status_code, json_payload).
# ---------------------------------------------------------------------------

def _api(method, path, body=None):
    client = current_app.test_client()
    resp = client.open(path, method=method, json=body if body is not None else None,
                       headers={'X-Perkan-Source': 'mcp'})
    try:
        payload = resp.get_json(silent=True)
    except Exception:
        payload = None
    return resp.status_code, payload


def _project_index(name):
    status, payload = _api('GET', '/api/projects')
    for i, proj in enumerate((payload or {}).get('projects', [])):
        if proj.get('name') == name:
            return i
    return None


def _with_query(path, args, names):
    params = {k: args[k] for k in names if args.get(k) not in (None, '')}
    return path + ('?' + urlencode(params) if params else '')


_OUTLIER_PROP = {'type': 'boolean', 'description': "True when the card's minutes worked are known to be wrong (for example a timer left running in In Progress overnight), so estimate statistics skip it. Default false; flag it only on a finished card whose time is a mistake, never because the work simply took long or short. Shown with a badge; list_cards can filter on it."}


def _tool_get_board(args):
    return _api('GET', _with_query('/api/board', args, ['include_hidden', 'include_closed']))


def _tool_list_cards(args):
    return _api('GET', _with_query('/api/cards', args,
                                   ['column', 'project', 'assignee', 'query', 'limit', 'offset', 'include_hidden',
                                    'sprint', 'include_closed', 'meeting', 'outlier', 'tag']))


def _tool_create_card(args):
    return _api('POST', '/api/card', args)


def _tool_update_card(args):
    args = dict(args)
    card_id = args.pop('id', None)
    if not card_id:
        return 400, {'error': 'id required'}
    return _api('PUT', f'/api/card/{card_id}', args)


def _sprint_id(args):
    args = dict(args)
    sid = args.pop('id', None)
    return sid, args


def _tool_list_sprints(args):
    return _api('GET', _with_query('/api/sprints', args, ['include_closed']))


def _tool_create_sprint(args):
    return _api('POST', '/api/sprint', args)


def _tool_update_sprint(args):
    sid, body = _sprint_id(args)
    if not sid:
        return 400, {'error': 'id required'}
    return _api('PUT', f'/api/sprint/{sid}', body)


def _tool_delete_sprint(args):
    sid, _ = _sprint_id(args)
    if not sid:
        return 400, {'error': 'id required'}
    return _api('DELETE', f'/api/sprint/{sid}')


def _tool_start_sprint(args):
    sid, body = _sprint_id(args)
    if not sid:
        return 400, {'error': 'id required'}
    return _api('POST', f'/api/sprint/{sid}/start', body)


def _tool_complete_sprint(args):
    sid, body = _sprint_id(args)
    if not sid:
        return 400, {'error': 'id required'}
    return _api('POST', f'/api/sprint/{sid}/complete', body)


def _tool_get_card_sprint_history(args):
    return _api('GET', f"/api/card/{args.get('id', '')}/sprint-history")


def _tool_get_card_history(args):
    return _api('GET', f"/api/card/{args.get('id', '')}/history")


def _tool_add_card_note(args):
    return _api('POST', f"/api/card/{args.get('id', '')}/notes", {'text': args.get('text')})


def _tool_update_card_note(args):
    return _api('PUT', f"/api/card/{args.get('id', '')}/notes/{args.get('note_id', '')}", {'text': args.get('text')})


def _tool_delete_card_note(args):
    return _api('DELETE', f"/api/card/{args.get('id', '')}/notes/{args.get('note_id', '')}")


def _tool_add_card_link(args):
    return _api('POST', f"/api/card/{args.get('id', '')}/links", {'url': args.get('url'), 'text': args.get('text')})


def _tool_remove_card_link(args):
    return _api('DELETE', f"/api/card/{args.get('id', '')}/links", {'url': args.get('url')})


def _tool_backdate_card(args):
    return _api('POST', f"/api/card/{args.get('id', '')}/backdate", {'minutes': args.get('minutes')})


def _tool_similar_cards(args):
    return _api('GET', _with_query(f"/api/card/{args.get('id', '')}/similar", args, ['limit']))


def _tool_get_card_stats(args):
    if isinstance(args.get('fields'), list):
        args = dict(args, fields=','.join(str(f) for f in args['fields']))
    return _api('GET', _with_query('/api/stats', args, ['project', 'sprint', 'created_since', 'completed_since', 'cards', 'fields', 'compact']))


def _tool_get_working_time(args):
    return _api('GET', '/api/settings/calendar')


def _tool_update_working_time(args):
    body = {k: args[k] for k in ('week', 'hide_non_working', 'day_hours') if k in args}    # only what was sent
    if not body:
        return 400, {'error': 'give at least one of week, hide_non_working, day_hours'}
    return _api('PUT', '/api/settings/calendar', body)


def _tool_add_holidays(args):
    body = {k: args[k] for k in ('start', 'end', 'dates', 'text', 'label') if args.get(k) not in (None, '', [])}
    return _api('POST', '/api/settings/holidays', body)


def _tool_remove_holiday(args):
    return _api('DELETE', f"/api/settings/holidays/{args.get('date', '')}")


def _tool_merge_cards(args):
    return _api('POST', '/api/merge-cards', {'source': args.get('source'), 'target': args.get('target'),
                                             'confirm': args.get('confirm')})


def _tool_delete_card(args):
    return _api('DELETE', f"/api/card/{args.get('id', '')}")


def _tool_list_columns(args):
    return _api('GET', _with_query('/api/columns', args, ['include_hidden']))


def _tool_create_column(args):
    return _api('POST', '/api/column', args)


def _tool_update_column(args):
    args = dict(args)
    col_id = args.pop('id', None)
    if not col_id:
        return 400, {'error': 'id required'}
    return _api('PUT', f'/api/column/{col_id}', args)


def _tool_delete_column(args):
    args = dict(args)
    col_id = args.pop('id', None)
    if not col_id:
        return 400, {'error': 'id required'}
    return _api('DELETE', f'/api/column/{col_id}', args)


def _tool_list_projects(args):
    return _api('GET', '/api/projects')


def _tool_create_project(args):
    return _api('POST', '/api/project', args)


def _tool_update_project(args):
    args = dict(args)
    name = args.pop('current_name', None)
    idx = _project_index(name)
    if idx is None:
        return 404, {'error': 'project not found'}
    return _api('PUT', f'/api/project/{idx}', args)


def _tool_delete_project(args):
    idx = _project_index(args.get('name'))
    if idx is None:
        return 404, {'error': 'project not found'}
    return _api('DELETE', f'/api/project/{idx}')


_BACKDATE_PROPS = {
    'started_ago_minutes': {'type': 'number', 'minimum': 0,
                            'description': 'Back-date the move (or the creation): the card changed column this many minutes ago, '
                                           'so time worked before you touched the board counts. Recorded with source "backdated". '
                                           'Refused (400) if it lands before the card\'s previous column change.'},
    'at': {'type': 'string', 'description': 'Same as started_ago_minutes but as a UTC timestamp like 2026-12-15T14:30:00Z; '
                                            'not in the future, not before the card\'s previous column change. Not with started_ago_minutes.'},
}


_CLOSE_PROPS = {
    'close_at': {'type': ['string', 'null'],
                 'description': 'Close the card automatically at this UTC time (like 2026-12-15T14:30:00Z): it moves to the current done column and '
                                'the history row is stamped at that time (source "scheduled"), so a meeting or fixed-length task records exactly '
                                'that worked time even if nobody moves it. null or "" cancels. A time already past closes the card at once. '
                                'Not before the card\'s previous column change; not with close_after_minutes. A manual column move cancels it.'},
    'close_after_minutes': {'type': ['number', 'null'], 'exclusiveMinimum': 0,
                            'description': 'Convenience for close_at: close the card this many minutes from now. null or "" cancels a scheduled close.'},
}


_ESTIMATE_PROPS = {
    'original_estimate': {'type': ['integer', 'null'], 'minimum': 0,
                          'description': 'First estimate of the work, in whole minutes (null or empty clears it). '
                                         'Locked for good once the card has been in an active sprint: changing it then is refused (409).'},
    'final_estimate': {'type': ['integer', 'null'], 'minimum': 0,
                       'description': 'Revised estimate in whole minutes (null or empty clears it); editable at any time.'},
    'estimate_source': {'type': 'string', 'enum': ['human', 'laya', 'ai'],
                        'description': "Who set final_estimate (default 'human'): 'ai' for an estimate an agent wrote, so it can be told apart from yours; cleared with the final estimate."}}

_CARD_ESTIMATES = (' Cards carry original_estimate and final_estimate (whole minutes), estimate_source (human, laya or ai, '
                   'for the final estimate), estimate (the working figure: the final estimate, else the original) and '
                   'original_locked (true once the card has been in an active sprint).')

TOOLS = [
    ('get_board', 'Get the board: visible columns (with their cards, sorted by order) and projects. '
                  'Hidden columns are left out unless include_hidden is true. Large; prefer list_cards '
                  'with a limit when you only need a few cards.' + _CARD_ESTIMATES,
     _obj(dict(_HIDDEN, include_closed={'type': 'boolean', 'description': 'Also include done cards of closed '
                                                                         'sprints (hidden by default).'})),
     _tool_get_board),
    ('list_cards', 'List cards in global order (the "order" field, lowest first), optionally filtered and paged. '
                   'Each card includes its column id; "total" is the number of matches before limit/offset.' + _CARD_ESTIMATES + ' ' +
                   'Use column + limit to get the top N cards of a column. Cards in hidden columns are skipped '
                   'unless include_hidden is true or column names that hidden column.',
     _obj({'column': dict(_STR, description='Column id.'),
           'project': dict(_STR, description='Project name.'),
           'assignee': _STR,
           'meeting': {'type': 'boolean', 'description': 'true: only meeting cards; false: only other cards.'},
           'outlier': {'type': 'boolean', 'description': 'true: only cards flagged as outliers; false: only unflagged cards.'},
           'tag': dict(_STR, description='Only cards carrying this tag (case-insensitive).'),
           'sprint': dict(_SPRINT_ARG, description='Only cards in this sprint: an id, "active" or "backlog". '
                                                    'Includes done cards of closed sprints.'),
           'include_closed': {'type': 'boolean', 'description': 'Also include done cards of closed sprints '
                                                                  '(hidden by default).'},
           'query': dict(_STR, description='Case-insensitive text to find in title or description.'),
           'limit': {'type': 'integer', 'minimum': 0, 'description': 'Return at most this many cards.'},
           'offset': {'type': 'integer', 'minimum': 0, 'description': 'Skip this many matching cards first.'},
           **_HIDDEN}),
     _tool_list_cards),
    ('create_card', 'Create a card. Setting a project creates it if missing and applies its color. '
                    'It goes after all other cards unless position is given. A card created in any column but the first joins the active sprint (as added mid-sprint) unless sprint is given.'
                    ' original_estimate, final_estimate and estimate_source set its estimates (whole minutes); a card created in the active sprint has its original locked at once.'
                    ' started_ago_minutes (or at) back-dates the creation, for work already under way.'
                    ' close_at (or close_after_minutes) schedules an automatic close into the current done column, as in update_card; not for a card in the first column outside the active sprint.',
     _obj({'title': _STR, 'description': _STR,
           'column': dict(_STR, description="Column id (default 'todo')."),
           'position': {'type': 'integer', 'description': 'Index within the column (0 = top).'},
           'project': _STR, 'assignee': _STR, 'color': dict(_STR, description='Hex color; ignored if project set.'),
           'sprint': _SPRINT_ARG, 'links': _LINKS, 'tags': _TAGS,
           'meeting': {'type': 'boolean', 'description': 'True only when the card IS a meeting on the calendar that cannot be done at any other time. Do not set it on a card that merely came out of a meeting (an action item or follow-up). Shown with a badge, filterable.'},
           'outlier': _OUTLIER_PROP,
           **_ESTIMATE_PROPS, **_BACKDATE_PROPS, **_CLOSE_PROPS}, ['title']),
     _tool_create_card),
    ('update_card', "Update a card's fields, move it to another column, and/or reorder it. "
                    "Order is one global value per card. Moving with only 'column' keeps the card's order "
                    "value, so it lands where that value falls in the destination column. 'position' (0 = top) "
                    "places it at that index among the column's other cards, changing only this card's order "
                    "value; it works within the current column too. Pass an empty string for project/assignee to clear them. A card outside the active sprint cannot leave the first column (add it to the sprint first, or in the same call). "
                    "original_estimate, final_estimate and estimate_source change the card's estimates (whole minutes); the original is refused with 409 once the card has been in an active sprint, the final estimate stays editable. "
                    "When the move changes the card's column, started_ago_minutes (or at) back-dates it: say 'I actually started 18 minutes ago' and the time counts in work_minutes and the burn-up. "
                    "close_at (or close_after_minutes) schedules an automatic close into the current done column, stamped at that time; the card then shows close_at until it closes. "
                    "'links' replaces the card's whole link list; for a single change use add_card_link or remove_card_link. "
                    "To change part of the description (tick a box, add a line) use description_edits instead of resending it: "
                    "find-and-replace edits applied in order, each find must match exactly once unless replaceAll; any miss "
                    "refuses the whole call and changes nothing. The result then has description_replacements (the count) "
                    "instead of the description. Not together with description.",
     _obj({'id': _STR, 'title': _STR, 'description': _STR, 'description_edits': _DESCRIPTION_EDITS,
           'column': dict(_STR, description='Destination column id, or "done" for the current done column.'),
           'position': {'type': 'integer', 'description': 'Index among the destination column\'s other cards (0 = top).'},
           'project': _STR, 'assignee': _STR, 'color': _STR, 'sprint': _SPRINT_ARG, 'links': _LINKS, 'tags': _TAGS,
           'meeting': {'type': 'boolean', 'description': 'True only when the card IS a meeting on the calendar that cannot be done at any other time. Do not set it on a card that merely came out of a meeting (an action item or follow-up). Shown with a badge, filterable.'},
           'outlier': _OUTLIER_PROP,
           **_ESTIMATE_PROPS, **_BACKDATE_PROPS, **_CLOSE_PROPS}, ['id']),
     _tool_update_card),
    ('get_card_history', "A card's column-change history, oldest first (from/to column ids, UTC timestamp, "
                         "source), plus created_at, started_at, completed_at and column_since. started_at is the first move to another "
                         "column; completed_at is when the card last entered a done column (absent while it "
                         "is outside every done column). Cards also carry started_at/completed_at in "
                         "list_cards and get_board. time_in_columns gives the total wall-clock minutes the card spent in each column it "
                         "has been in (repeated stays summed, the current column counting up to now; not active effort), "
                         "with stays and counts_as_work per column and work_minutes, the sum over columns marked Counts as "
                         "work. It is {known: false, reason} for cards with no recorded column history, never zeros. A card that "
                         "other cards were merged into (merge_cards) also has merged_activity: the merged cards' column "
                         "and sprint moves with their original timestamps and merged_from {id, title}; they do not "
                         "change this card's own dates or time_in_columns. The estimates block gives original_estimate, "
                         "final_estimate, estimate, work_minutes and the errors, plus estimate_source (human, laya or ai: who set the "
                         "final estimate) whenever a final estimate exists.",
     _obj({'id': _STR}, ['id']), _tool_get_card_history),
    ('add_card_note', "Append a timestamped progress note to a card without resending its description. Returns the "
                      "card id and the new note ({id, at, text, source}), not the card. Notes are listed under "
                      "'notes' in get_card_history and shown on the card. Use it instead of update_card for progress "
                      "notes. A wrong note can be corrected with update_card_note or removed with delete_card_note.",
     _obj({'id': _STR, 'text': dict(_STR, description='The note text.')}, ['id', 'text']), _tool_add_card_note),
    ('update_card_note', "Replace the text of a progress note. The note keeps its id, original time and source; "
                         "edited_at is set to now and shown with the note. Get note ids from get_card_history "
                         "('notes') or add_card_note. Returns the card id and the updated note.",
     _obj({'id': _STR, 'note_id': dict(_STR, description="The note's id (a number, from get_card_history).",
                                       type=['integer', 'string']),
           'text': dict(_STR, description='The new note text.')}, ['id', 'note_id', 'text']), _tool_update_card_note),
    ('delete_card_note', "Delete a progress note from a card. The note is removed completely and nothing of it is "
                         "kept; the card's column history is not affected. Get note ids from get_card_history "
                         "('notes'). Returns the card id and the deleted note id.",
     _obj({'id': _STR, 'note_id': dict(_STR, description="The note's id (a number, from get_card_history).",
                                       type=['integer', 'string'])}, ['id', 'note_id']), _tool_delete_card_note),
    ('add_card_link', "Add one link to a card without resending the others. A url already on the card keeps its "
                      "place and only its text is updated (no duplicate). Returns the card id and its links. Use it "
                      "instead of update_card's whole-list 'links' for a single addition.",
     _obj({'id': _STR, 'url': dict(_STR, description='The link URL.'),
           'text': dict(_STR, description='Link text; defaults to the URL.')}, ['id', 'url']), _tool_add_card_link),
    ('remove_card_link', "Remove one link from a card by its url, leaving the others untouched. Returns the card id and "
                         "its remaining links; an error (404) when the card has no link with that url.",
     _obj({'id': _STR, 'url': dict(_STR, description='The URL of the link to remove.')}, ['id', 'url']),
     _tool_remove_card_link),
    ('backdate_card', "Move the start of the card's current stay earlier by N minutes, for when work began before the card was "
                      "moved on the board. Shifts the latest column change back (marked source 'backdated') so work_minutes and the "
                      "burn-up count the extra time. Refused (400) if it would land before the card's previous column change.",
     _obj({'id': _STR, 'minutes': {'type': 'number', 'exclusiveMinimum': 0, 'description': 'Minutes to move the start back.'}},
          ['id', 'minutes']), _tool_backdate_card),
    ('get_card_stats', 'Durations in days per card plus summaries (n, avg, median, min, max). backlog_days = '
                       'created to started; work_days = started to completed; lead_days = created to completed; '
                       'in_column_days = time in the current column for cards not in a done column '
                       '(e.g. how long cards have been in Burn-In). Also returns by_project summaries and '
                       'open_by_column. A metric is missing for a card when a timestamp it needs was never '
                       'recorded (cards from before history). Cards carry created_at, started_at, completed_at '
                       'and column_since in list_cards and get_board too. Every card with known history carries work_minutes (the same figure as the card page), and cards that have an estimate also carry '
                       'original_error / final_error (worked divided by the estimate: 1 = on target, above 1 it took '
                       'longer; missing when there is no estimate or no worked time). summary and each by_project entry '
                       'have estimate_error {original, final}, each {cards, estimated_minutes, worked_minutes, ratio}, '
                       'counting only cards with that estimate and worked time (unestimated cards are left out, not zero), and skipping cards flagged as outliers (outlier: true); excluded_outliers says how many estimated cards with worked time were skipped.',
     _obj({'project': _STR,
           'sprint': dict(_SPRINT_ARG, description='Only cards in this sprint (id, "active" or "backlog"). '
                                                    'by_sprint always summarises sprints: committed (the set at the start), '
                                                    'added (cards added after it started), completed/carried '
                                                    'and the lead/work time summaries of completed cards.'),
           'created_since': dict(_STR, description='Only cards created on/after this date (yyyy-mm-dd).'),
           'completed_since': dict(_STR, description='Only cards completed on/after this date (yyyy-mm-dd).'),
           'cards': {'type': 'boolean', 'description': 'false returns summaries only (default true).'},
           'fields': {'type': 'array', 'items': _STR, 'description': 'Keep only these keys on each card (id is always kept), e.g. '
                      '["title", "project", "completed_at", "work_minutes", "final_estimate"]. A 250-card list in full is over '
                      '130,000 characters; with a handful of fields it is much shorter. Summaries are unaffected.'},
           'compact': {'type': 'boolean', 'description': 'true returns only {as_of, fields, rows}: one array per card, in the order of '
                       'fields (default id, project, completed_at, work_minutes, original_estimate, final_estimate), and no summaries. '
                       'The shortest form: about 90 characters a card, so a 300-card list fits in a tool result. Use cards=false for '
                       'the summaries alone.'}}),
     _tool_get_card_stats),
    ('get_working_time', 'The working calendar (Settings > Working time): week (7 days, Monday first, each {day, on, start, end} '
                         'with times as hh:mm, end up to 24:00), hide_non_working (whether the burn-up hides non-working time '
                         'by default), day_hours (hours per workday for the header burn-up thumbnail, or null to use the '
                         "working week's average day) and holidays [{date, label}].",
     _obj({}), _tool_get_working_time),
    ('update_working_time', 'Change the working calendar; only the fields you send change. week is all 7 days, Monday first, each '
                            '{on, start, end} (hh:mm, end up to 24:00, start before end). hide_non_working hides non-working time '
                            'in the burn-up by default. day_hours is the hours in a workday used only by the header burn-up '
                            'thumbnail (above 0, at most 24; null or "" clears it so the working week\'s average day is used); '
                            'the calculated day does not subtract lunch. Validation errors are returned as they are. '
                            'Returns the whole calendar including holidays.',
     _obj({'week': {'type': 'array', 'description': 'Exactly 7 entries, Monday first.',
                    'items': _obj({'on': {'type': 'boolean'}, 'start': dict(_STR, description='hh:mm, default 00:00'),
                                   'end': dict(_STR, description='hh:mm up to 24:00, default 24:00')})},
           'hide_non_working': {'type': 'boolean'},
           'day_hours': {'type': ['number', 'string', 'null'],
                         'description': 'Hours per workday for the header thumbnail only; null or "" clears it.'}}),
     _tool_update_working_time),
    ('add_holidays', 'Add whole days off to the working calendar. Give a single day or several in dates, a range with start '
                     'and end (both days included; end optional), or text with one "yyyy-mm-dd[..yyyy-mm-dd] [label]" per '
                     'line (# comments allowed). label names the dates and range. All or nothing: one bad date rejects the '
                     'request. A date that is already a holiday is updated. Returns the calendar and added (how many dates were given).',
     _obj({'dates': {'type': 'array', 'items': _STR, 'description': 'yyyy-mm-dd days.'},
           'start': _DATE, 'end': dict(_DATE, description='Last day of the range (needs start).'),
           'label': dict(_STR, description="Name for these days, e.g. 'Thanksgiving'."),
           'text': dict(_STR, description='One entry per line, see the tool description.')}),
     _tool_add_holidays),
    ('remove_holiday', 'Remove one holiday (a date, yyyy-mm-dd) from the working calendar; 404 when it is not a holiday. '
                       'Returns the calendar.',
     _obj({'date': dict(_STR, description='yyyy-mm-dd')}, ['date']), _tool_remove_holiday),
    ('merge_cards', "Merge a duplicate card (source) into another card (target) without losing its data. The target "
                    "survives with its own title, project, column, sprint and estimates; it gains the source's "
                    "description (appended under a 'Merged from: <title> (<id>)' separator), every note (with its "
                    "original time and source), links (exact duplicate URLs dropped), tags (union, at most 20), and the "
                    "source's column and sprint moves with their original timestamps (returned as 'merged_activity' "
                    "by get_card_history; they are kept apart from the target's own history so its dates and time per "
                    "column do not change). A note on the target records the merge, and another records the "
                    "source's estimates when it had any (the target's are kept). The source card is DELETED and cannot be "
                    "brought back. Both cards must be in the same column (otherwise 409: move one first; there is no rule for which column the merged card would take). All or nothing: any failure (unknown id, source equal to target, different columns) changes nothing and "
                    "returns an error. Without confirm true nothing is changed and the result is a preview "
                    "({merged: false, preview}); ASK THE USER to confirm before calling again with confirm true.",
     _obj({'source': dict(_STR, description='Id of the card to merge away (it is deleted).'),
           'target': dict(_STR, description='Id of the card that keeps everything (it survives).'),
           'confirm': {'type': 'boolean', 'description': 'true to really merge and delete the source; leave out '
                                                         '(or false) to get a preview only.'}},
          ['source', 'target']), _tool_merge_cards),
    ('similar_cards', 'The finished cards most like a given card, with their real minutes worked (work_minutes) and a '
                      'similarity from 0 to 1: evidence to read when estimating, not a prediction. Plain text matching '
                      '(TF-IDF on project, title and description), no AI. Only Done cards with work minutes above 0 count '
                      '(closed sprints included); the card itself and outlier-flagged cards are never neighbours (the '
                      'result counts skipped_outliers); for a done card, cards finished after it was created are left out. '
                      'Weakness: in a test on 75 held-out cards this method was about as accurate as always guessing "15 '
                      'minutes or less" (59% right bucket, 75% within one), so weigh the neighbours, do not copy them. '
                      'Cost: one card per call, about 3.8k tokens per card estimated in the spike; output is compact '
                      '(id, title cut to 80 characters, project, minutes, similarity). Read-only.',
     _obj({'id': dict(_STR, description='Card to find neighbours for.'),
           'limit': {'type': 'integer', 'minimum': 1, 'maximum': 15, 'description': 'Neighbours to return (default 8, max 15).'}},
          ['id']), _tool_similar_cards),
    ('delete_card', 'Delete a card by id.', _obj({'id': _STR}, ['id']), _tool_delete_card),
    ('list_columns', 'List columns (id, title, color, hidden, is_done, is_current_done, stacked, stack_group, counts_as_work) without cards. Hidden '
                     'columns are left out unless include_hidden is true. The result also has "current_done" '
                     '({id, title} of the current done column, hidden or not, or null).', _obj(_HIDDEN), _tool_list_columns),
    ('create_column', 'Create a column. Set is_done for a column that holds finished cards; is_current_done makes it '
                      'the one current done column (clearing the marker elsewhere). stacked puts it in a stack with the '
                      'stacked columns next to it that have the same stack_group (one shared slot on the board). counts_as_work marks a column whose '
                      'time counts as time spent on the sprint burn-up.',
     _obj({'title': _STR, 'color': _STR, 'hidden': {'type': 'boolean'}, 'is_done': _DONE, 'is_current_done': _DONE,
           'stacked': _STACK, 'stack_group': _STACK_GROUP, 'counts_as_work': _WORK, 'position': {'type': 'integer'}}, ['title']),
     _tool_create_column),
    ('update_column', 'Rename, recolor, hide/show, mark as a done column, mark as the current done column '
                      '(is_current_done; only one column holds it, so use this at weekly rollover), stack it with the stacked '
                      'columns next to it that share its stack_group (stacked, stack_group), mark it as a column whose time counts as work (counts_as_work), or reposition '
                      'a column.',
     _obj({'id': _STR, 'title': _STR, 'color': _STR, 'hidden': {'type': 'boolean'}, 'is_done': _DONE, 'is_current_done': _DONE,
           'stacked': _STACK, 'stack_group': _STACK_GROUP, 'counts_as_work': _WORK, 'position': {'type': 'integer'}}, ['id']),
     _tool_update_column),
    ('delete_column', 'Delete a column. Optionally move its cards to another column first; otherwise they are deleted.',
     _obj({'id': _STR, 'move_to': dict(_STR, description='Column id to receive the cards.')}, ['id']),
     _tool_delete_column),
    ('list_sprints', 'List sprints: the active one first, then planned ones by end date. Closed sprints (newest '
                     'first) only with include_closed. Each has id, name, goal, state (planned|active|closed), '
                     'start_date, end_date, card counts (cards, done), overdue_days for an active sprint past its '
                     'end, added (cards added after it started), and committed/completed/carried for closed ones. Also returns today\'s date.',
     _obj({'include_closed': {'type': 'boolean'}}), _tool_list_sprints),
    ('create_sprint', 'Create a planned sprint ending at the END of end_date. name defaults to "Sprint mm/dd". '
                      'Every sprint has a start_date, never after end_date; when omitted it is today, or, while a sprint is '
                      'active, the date that sprint ends. '
                      'start:true starts it right away (fails if another sprint is active). A sprint is a time box '
                      'that cards belong to (card.sprint); columns stay the workflow status. No sprint = backlog.',
     _obj({'end_date': _DATE, 'name': _STR, 'goal': _STR, 'start_date': _DATE, 'start': {'type': 'boolean'}},
          ['end_date']),
     _tool_create_sprint),
    ('update_sprint', 'Rename a planned or active sprint, set its goal, or change its dates. A sprint always keeps a start_date (an empty one is refused) and it cannot be after the end_date.',
     _obj({'id': _STR, 'name': _STR, 'goal': _STR, 'start_date': _DATE, 'end_date': _DATE}, ['id']),
     _tool_update_sprint),
    ('delete_sprint', 'Delete a sprint; its cards go back to the backlog.', _obj({'id': _STR}, ['id']),
     _tool_delete_sprint),
    ('start_sprint', 'Start a planned sprint (start_date defaults to the date already set on the sprint). Only one sprint can be active.',
     _obj({'id': _STR, 'start_date': _DATE}, ['id']), _tool_start_sprint),
    ('complete_sprint', 'Close the active sprint. unfinished (cards not in a done column): carry_over (default) '
                        'moves them to the next sprint keeping their column; backlog takes them out of any sprint; '
                        'leave keeps them in the closed sprint. For carry_over the next sprint is next_sprint (a '
                        'planned sprint id) or a new one made from next_end_date (default: this sprint\'s end + 7 '
                        'days), optional next_start_date (default: this sprint\'s end date) and next_name; start_next starts it on its start date. Done cards stay in the closed sprint and '
                        'disappear from the board. Returns committed (the set at the start) / added (cards added mid-sprint) / completed / unfinished counts.',
     _obj({'id': _STR, 'unfinished': {'type': 'string', 'enum': ['carry_over', 'backlog', 'leave']},
           'next_sprint': dict(_STR, description='Id of a planned sprint to receive the unfinished cards.'),
           'next_end_date': _DATE, 'next_start_date': _DATE, 'next_name': _STR, 'start_next': {'type': 'boolean'}}, ['id']),
     _tool_complete_sprint),
    ('get_card_sprint_history', "A card's sprint changes, oldest first (from/to sprint ids, UTC time, source), "
                                "plus its current sprint.", _obj({'id': _STR}, ['id']),
     _tool_get_card_sprint_history),
    ('list_projects', 'List projects alphabetically: name, color and, when set, repo_path, repo_url, notes and links.',
     _obj({}), _tool_list_projects),
    ('create_project', 'Create a project. A color is generated if omitted. repo_path, repo_url, notes and links '
                       'say where the project\'s work lives.',
     _obj(dict({'name': _STR, 'color': _STR}, **_PROJECT_FIELDS), ['name']),
     _tool_create_project),
    ('update_project', 'Rename, recolor or describe a project (identified by its current name). '
                       'Cards in the project are updated to match. Pass an empty string (or an empty links list) '
                       'to clear repo_path, repo_url, notes or links; fields you leave out are unchanged. '
                       'links replaces the whole list.',
     _obj(dict({'current_name': _STR, 'name': dict(_STR, description='New name.'), 'color': _STR},
               **_PROJECT_FIELDS), ['current_name']),
     _tool_update_project),
    ('delete_project', 'Delete a project by name. Its cards are kept but un-assigned from the project.',
     _obj({'name': _STR}, ['name']), _tool_delete_project),
]

_TOOL_MAP = {name: fn for name, _d, _s, fn in TOOLS}


def _tool_list():
    return [{'name': n, 'description': d, 'inputSchema': s} for n, d, s, _f in TOOLS]


# ---------------------------------------------------------------------------
# Prompts: ready-made instructions for the user's own connected agent (Perkan makes no AI calls itself)
# ---------------------------------------------------------------------------

ESTIMATE_TOKENS_PER_CARD = 3800     # measured in the estimate spike


def _estimate_cards_prompt(args):
    raw = args.get('count')
    if raw in (None, ''):
        count = 1
    else:
        try:
            count = int(str(raw).strip())
        except ValueError:
            raise ValueError('count must be a whole number of cards, 1 or more')
        if count < 1:
            raise ValueError('count must be a whole number of cards, 1 or more')
    many = ''
    if count > 5:
        many = (f"\nBefore you start, tell the user the expected cost: about {ESTIMATE_TOKENS_PER_CARD:,} tokens per card, "
                f"so about {count * ESTIMATE_TOKENS_PER_CARD:,} tokens for {count} cards. Then continue.\n")
    return f"""Estimate {count} backlog card{'s' if count != 1 else ''} in Perkan from similar finished cards. Estimate exactly {count} and then stop; do not go on to more, and do not offer to do the whole backlog.
{many}
Which cards (eligible): not in the active sprint, not in a done column, and without a final estimate set by a human (estimate_source "human" is never overwritten). Use list_cards with sprint "backlog" (it is in board order) and skip done cards. Take cards that have no final estimate first, in board order; only when there are fewer than {count} of those, continue with cards whose final estimate came from "ai" or "laya", so repeated runs do not keep redoing the same card. If fewer than {count} cards are eligible, estimate what there is and say so.

For each card:
1. Read the card (title, description, project, any Done-when list).
2. Call similar_cards with its id. The neighbours are finished cards with the minutes actually worked; read them as evidence, not as an answer.
3. Decide a whole number of minutes and set it with update_card: final_estimate = that number, estimate_source = "ai". Leave original_estimate alone: it stays the user's own first guess.
4. Add a note with add_card_note, in the form "Estimate 45 min (was none): <one-line reason>", or "(was 30 min, ai)" when you replace an earlier estimate. The reason names the neighbour or neighbours it rests on.

Known weaknesses, which you must repeat in your summary: these estimates run high on small cards, and the long-card flags are often wrong. Treat the result as a prompt to look at the card, not a plan. similar_cards is plain text matching and was about as accurate as always guessing "15 minutes or less" in a test, so weigh the neighbours; do not copy them.

Finish with a table: card, old estimate, new estimate, and the total of the new minutes, followed by the weaknesses above in one or two sentences."""


PROMPTS = [
    ('estimate_cards', 'Guide your agent through estimating a few backlog cards from similar finished ones. count (default 1) is how many '
                       'cards; it stops after that many. About 3.8k tokens a card. Perkan itself makes no AI calls: your agent writes the estimates.',
     [{'name': 'count', 'description': 'How many backlog cards to estimate (whole number, default 1). Above 5 the agent states the expected token cost first.',
       'required': False}],
     _estimate_cards_prompt),
]
_PROMPT_MAP = {p[0]: p for p in PROMPTS}


def _prompt_list():
    return [{'name': n, 'description': d, 'arguments': a} for n, d, a, _f in PROMPTS]


# ---------------------------------------------------------------------------
# JSON-RPC handling
# ---------------------------------------------------------------------------

def _rpc_error(req_id, code, message):
    return {'jsonrpc': '2.0', 'id': req_id, 'error': {'code': code, 'message': message}}


def _handle(msg):
    """Handle one JSON-RPC message. Returns a response dict, or None for notifications."""
    if not isinstance(msg, dict) or msg.get('jsonrpc') != '2.0':
        return _rpc_error(None, -32600, 'Invalid Request')
    method = msg.get('method')
    req_id = msg.get('id')
    params = msg.get('params') or {}
    is_notification = 'id' not in msg

    if method is None:
        return None  # a client response; nothing to do
    if is_notification:
        return None  # e.g. notifications/initialized, notifications/cancelled

    if method == 'initialize':
        requested = params.get('protocolVersion')
        version = requested if requested in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0]
        return {'jsonrpc': '2.0', 'id': req_id, 'result': {
            'protocolVersion': version,
            'capabilities': {'tools': {'listChanged': False}, 'prompts': {'listChanged': False}},
            'serverInfo': SERVER_INFO,
        }}
    if method == 'ping':
        return {'jsonrpc': '2.0', 'id': req_id, 'result': {}}
    if method == 'tools/list':
        return {'jsonrpc': '2.0', 'id': req_id, 'result': {'tools': _tool_list()}}
    if method == 'prompts/list':
        return {'jsonrpc': '2.0', 'id': req_id, 'result': {'prompts': _prompt_list()}}
    if method == 'prompts/get':
        prompt = _PROMPT_MAP.get(params.get('name'))
        if prompt is None:
            return _rpc_error(req_id, -32602, f"Unknown prompt: {params.get('name')}")
        args = params.get('arguments') or {}
        if not isinstance(args, dict):
            return _rpc_error(req_id, -32602, 'arguments must be an object')
        try:
            text = prompt[3](args)
        except ValueError as exc:
            return _rpc_error(req_id, -32602, str(exc))
        return {'jsonrpc': '2.0', 'id': req_id, 'result': {
            'description': prompt[1], 'messages': [{'role': 'user', 'content': {'type': 'text', 'text': text}}]}}
    if method == 'tools/call':
        fn = _TOOL_MAP.get(params.get('name'))
        if fn is None:
            return _rpc_error(req_id, -32602, f"Unknown tool: {params.get('name')}")
        args = params.get('arguments') or {}
        if not isinstance(args, dict):
            return _rpc_error(req_id, -32602, 'arguments must be an object')
        try:
            status, payload = fn(args)
        except Exception as exc:  # surface as a tool error, not a protocol error
            current_app.logger.exception('MCP tool %s failed', params.get('name'))
            return {'jsonrpc': '2.0', 'id': req_id, 'result': {
                'content': [{'type': 'text', 'text': f'Error: {exc}'}], 'isError': True}}
        is_error = status >= 400
        text = json.dumps(payload, indent=2) if payload is not None else ''
        if is_error:
            text = (payload or {}).get('error', f'HTTP {status}') if isinstance(payload, dict) else f'HTTP {status}'
        result = {'content': [{'type': 'text', 'text': text}], 'isError': is_error}
        if not is_error and isinstance(payload, dict):
            result['structuredContent'] = payload
        return {'jsonrpc': '2.0', 'id': req_id, 'result': result}
    return _rpc_error(req_id, -32601, f'Method not found: {method}')


def _origin_ok():
    """Reject browser requests from foreign origins (DNS-rebinding protection)."""
    origin = request.headers.get('Origin')
    if not origin:
        return True  # non-browser clients don't send Origin
    allowed = [o.strip() for o in os.environ.get('MCP_ALLOWED_ORIGINS', '').split(',') if o.strip()]
    if origin in allowed or '*' in allowed:
        return True
    return urlparse(origin).netloc == request.host


@mcp_bp.route('/mcp', methods=['POST'])
def mcp_post():
    if not _origin_ok():
        return jsonify(_rpc_error(None, -32600, 'Origin not allowed')), 403
    payload = request.get_json(silent=True)
    if payload is None:
        return jsonify(_rpc_error(None, -32700, 'Parse error')), 400

    if isinstance(payload, list):
        if not payload:
            return jsonify(_rpc_error(None, -32600, 'Invalid Request')), 400
        responses = [r for r in (_handle(m) for m in payload) if r is not None]
        if not responses:
            return Response(status=202)
        return jsonify(responses)

    response = _handle(payload)
    if response is None:
        return Response(status=202)
    return jsonify(response)


@mcp_bp.route('/mcp', methods=['GET', 'DELETE'])
def mcp_unsupported():
    # Stateless server: no SSE stream and no sessions to terminate.
    return Response(status=405, headers={'Allow': 'POST'})
