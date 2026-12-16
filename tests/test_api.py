"""API tests: global card order, hidden columns, paging, MCP tools.

Run from the perkan directory:  python -m unittest discover -s tests -v
Uses a throwaway data directory; never touches ./data.
"""
import datetime
import io
import json
import os
import sys
import tempfile
import unittest

_TMP = tempfile.mkdtemp(prefix='perkan-test-')
os.environ['PERKAN_DATA_DIR'] = _TMP
os.environ['PERKAN_CLOSE_TICK'] = '0'   # the tests apply scheduled closes themselves
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as perkan   # noqa: E402
import db              # noqa: E402


def board_fixture():
    """todo: t1 t2 t3 | doing: d1 d2 | done: (empty) | archive (hidden): h1 h2.
    Orders are one global sequence, deliberately interleaved across columns."""
    def card(cid, order):
        return {'id': cid, 'title': cid.upper(), 'description': f'about {cid}', 'order': order}
    return {
        'columns': [
            {'id': 'todo', 'title': 'To Do', 'cards': [card('t1', 1e6), card('t2', 3e6), card('t3', 5e6)]},
            {'id': 'doing', 'title': 'Doing', 'cards': [card('d1', 2e6), card('d2', 4e6)]},
            {'id': 'done', 'title': 'Done', 'is_current_done': True, 'cards': []},
            {'id': 'archive', 'title': 'Archive', 'hidden': True, 'cards': [card('h1', 6e6), card('h2', 7e6)]},
        ],
        'projects': [],
    }


def day(n=0):
    """The date n days from today (as the app sees it) as yyyy-mm-dd, so date-bound tests never go stale."""
    return (datetime.datetime.strptime(db.today(), '%Y-%m-%d') + datetime.timedelta(days=n)).strftime('%Y-%m-%d')


class Base(unittest.TestCase):
    def setUp(self):
        with db.write() as conn:
            conn.execute('DELETE FROM card_history')   # replace_board keeps history of surviving card ids
            conn.execute('DELETE FROM card_sprint_history')
            conn.execute('DELETE FROM card_notes')
            conn.execute('DELETE FROM sprints')
            conn.execute("DELETE FROM settings WHERE key = 'working_calendar'")   # every test starts from the default calendar
            conn.execute('DELETE FROM holidays')
            db.replace_board(conn, perkan._normalize_board(board_fixture()))
        self.c = perkan.app.test_client()

    # helpers
    def get(self, url):
        r = self.c.get(url)
        self.assertEqual(r.status_code, 200, r.data)
        return r.get_json()

    def put(self, card_id, **body):
        r = self.c.put(f'/api/card/{card_id}', json=body)
        self.assertEqual(r.status_code, 200, r.data)
        return r.get_json()

    def post(self, **body):
        r = self.c.post('/api/card', json=body)
        self.assertEqual(r.status_code, 201, r.data)
        return r.get_json()

    def ids(self, col):
        board = self.get('/api/board?include_hidden=true')
        return [c['id'] for c in next(x for x in board['columns'] if x['id'] == col)['cards']]

    def order(self, card_id):
        board = self.get('/api/board?include_hidden=true')
        return next(c['order'] for col in board['columns'] for c in col['cards'] if c['id'] == card_id)

    def global_ids(self):
        return [c['id'] for c in self.get('/api/cards?include_hidden=true')['cards']]

    def assert_invariants(self):
        board = self.get('/api/board?include_hidden=true')
        orders = [c['order'] for col in board['columns'] for c in col['cards']]
        self.assertEqual(len(orders), len(set(orders)), 'orders must be globally unique')
        for col in board['columns']:
            col_orders = [c['order'] for c in col['cards']]
            self.assertEqual(col_orders, sorted(col_orders), f"{col['id']} must be sorted by order")
        flat = self.get('/api/cards?include_hidden=true')['cards']
        self.assertEqual([c['order'] for c in flat], sorted(c['order'] for c in flat))


class InActiveSprint:
    """Mixin: every fixture card, and every card the post helper creates, is in a started sprint, so tests
    that move cards out of the first column are not stopped by the active-sprint rule."""
    def setUp(self):
        super().setUp()
        with db.write() as conn:
            sid = db.create_sprint(conn, '2999-01-01')
            db.start_sprint(conn, sid)
            for r in conn.execute('SELECT id FROM cards').fetchall():
                db.set_card_sprint(conn, r['id'], sid)

    def post(self, **body):
        body.setdefault('sprint', 'active')
        return super().post(**body)


class OrderingTests(InActiveSprint, Base):
    def test_create_at_position_zero_gets_lowest_order_in_column(self):
        card = self.post(title='new top', column='todo', position=0)
        self.assertEqual(self.ids('todo')[0], card['id'])
        self.assertLess(card['order'], self.order('t1'))
        self.assert_invariants()

    def test_create_default_goes_after_everything(self):
        card = self.post(title='last', column='doing')
        self.assertEqual(self.ids('doing')[-1], card['id'])
        self.assertGreater(card['order'], self.order('h2'))
        self.assert_invariants()

    def test_create_in_the_middle(self):
        card = self.post(title='mid', column='todo', position=1)
        self.assertEqual(self.ids('todo'), ['t1', card['id'], 't2', 't3'])
        self.assert_invariants()

    def test_update_position_zero_moves_card_to_top_of_its_column(self):
        self.put('t3', position=0)
        self.assertEqual(self.ids('todo'), ['t3', 't1', 't2'])
        self.assertEqual(self.get('/api/cards?column=todo&limit=1')['cards'][0]['id'], 't3')
        self.assert_invariants()

    def test_position_past_the_end_means_bottom(self):
        self.put('t1', position=99)
        self.assertEqual(self.ids('todo'), ['t2', 't3', 't1'])
        self.assert_invariants()

    def test_reorder_changes_only_the_moved_card(self):
        before = {c: self.order(c) for c in ['t1', 't2', 'd1', 'd2', 'h1', 'h2']}
        self.put('t3', position=0)
        for cid, value in before.items():
            self.assertEqual(self.order(cid), value, f'{cid} must not change')

    def test_card_already_in_its_slot_keeps_its_order(self):
        before = self.order('t2')
        self.put('t2', position=1)
        self.assertEqual(self.order('t2'), before)

    def test_plain_column_move_keeps_order_value(self):
        before = {c: self.order(c) for c in ['t1', 't2', 't3']}
        for cid, col in [('t1', 'doing'), ('t2', 'done'), ('t3', 'doing')]:
            self.assertEqual(self.put(cid, column=col)['order'], before[cid])
        self.assertEqual(self.ids('doing'), ['t1', 'd1', 'd2', 't3'])   # slotted in by global order (t3=5e6 > d2=4e6)
        self.assertEqual(self.ids('done'), ['t2'])
        self.assert_invariants()

    def test_moving_cards_away_and_back_keeps_their_relative_order(self):
        """The scenario from the design: three cards leave a column for different columns,
        get reordered there, then return -- their relative order must not change."""
        original = [c for c in self.global_ids() if c in ('t1', 't2', 't3')]
        self.put('t1', column='doing', position=0)       # top of Doing: already above d1, so unchanged
        self.put('t2', column='done')
        self.put('t3', column='archive', position=0)     # top of the hidden column
        self.put('t3', column='todo')
        self.put('t2', column='todo')
        self.put('t1', column='todo')
        self.assertEqual([c for c in self.global_ids() if c in ('t1', 't2', 't3')], original)
        self.assertEqual(self.ids('todo'), ['t1', 't2', 't3'])
        self.assert_invariants()

    def test_explicit_reorder_may_change_relative_order(self):
        self.put('t1', position=99)   # explicit reorder: t1 now after t3
        self.assertEqual(self.ids('todo'), ['t2', 't3', 't1'])

    def test_move_to_column_with_position_lands_at_that_index(self):
        self.put('t1', column='doing', position=1)
        self.assertEqual(self.ids('doing'), ['d1', 't1', 'd2'])
        self.assert_invariants()

    def test_move_into_empty_column_keeps_order(self):
        before = self.order('d2')
        self.put('d2', column='done', position=0)
        self.assertEqual(self.order('d2'), before)

    def test_explicit_order_is_honoured_and_kept_unique(self):
        self.put('t1', order=4.5e6)
        self.assertEqual(self.order('t1'), 4.5e6)
        self.put('t2', order=4.5e6)      # collides with t1
        self.assertNotEqual(self.order('t2'), self.order('t1'))
        self.assertLess(self.order('t2') - 4.5e6, 1e6)
        self.assert_invariants()

    def test_non_finite_order_is_ignored(self):
        before = self.order('t1')
        r = self.c.put('/api/card/t1', data='{"order": NaN, "title": "x"}', content_type='application/json')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.order('t1'), before)

    def test_repeated_inserts_at_one_spot_never_collide(self):
        """Halving the gap 100 times exhausts float precision; the board must respace itself."""
        created = [self.post(title=f'n{i}', column='todo', position=1)['id'] for i in range(100)]
        self.assertEqual(self.ids('todo')[0], 't1')
        self.assertEqual(self.ids('todo')[1:101], created[::-1])      # newest first at index 1
        self.assertEqual(self.ids('todo')[-2:], ['t2', 't3'])
        self.assert_invariants()

    def test_deleting_a_column_with_move_to_keeps_order_values(self):
        before = self.order('d2')
        r = self.c.delete('/api/column/doing', json={'move_to': 'todo'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.order('d2'), before)
        self.assertEqual(self.ids('todo'), ['t1', 'd1', 't2', 'd2', 't3'])
        self.assert_invariants()


class HiddenColumnTests(Base):
    def test_board_excludes_hidden_columns_by_default(self):
        board = self.get('/api/board')
        self.assertEqual([c['id'] for c in board['columns']], ['todo', 'doing', 'done'])
        full = self.get('/api/board?include_hidden=true')
        self.assertEqual([c['id'] for c in full['columns']], ['todo', 'doing', 'done', 'archive'])
        self.assertEqual(self.get('/api/board?include_hidden=1')['columns'][-1]['id'], 'archive')

    def test_board_reports_the_active_sprint(self):
        self.assertIsNone(self.get('/api/board')['active_sprint'])
        r = self.c.post('/api/sprint', json={'end_date': '2999-01-01', 'start': True})
        self.assertEqual(r.status_code, 201, r.data)
        sid = r.get_json()['id']
        self.assertEqual(self.get('/api/board')['active_sprint'], sid)

    def test_columns_list_excludes_hidden_by_default(self):
        self.assertEqual([c['id'] for c in self.get('/api/columns')['columns']], ['todo', 'doing', 'done'])
        self.assertEqual(len(self.get('/api/columns?include_hidden=true')['columns']), 4)

    def test_cards_exclude_hidden_unless_asked(self):
        self.assertEqual([c['id'] for c in self.get('/api/cards')['cards']], ['t1', 'd1', 't2', 'd2', 't3'])
        self.assertEqual(self.get('/api/cards')['total'], 5)
        self.assertEqual(len(self.get('/api/cards?include_hidden=true')['cards']), 7)

    def test_naming_a_hidden_column_is_an_explicit_request(self):
        self.assertEqual([c['id'] for c in self.get('/api/cards?column=archive')['cards']], ['h1', 'h2'])

    def test_export_and_import_keep_hidden_columns(self):
        exported = json.loads(self.c.get('/api/board/export').data)
        self.assertIn('archive', [c['id'] for c in exported['columns']])
        extra = {'columns': [{'id': 'todo', 'title': 'To Do', 'cards': [{'id': 'x', 'title': 'X'}]}], 'projects': []}
        r = self.c.post('/api/board/import', data={'file': (io.BytesIO(json.dumps(extra).encode()), 'f.json'),
                                                   'mode': 'merge'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.ids('archive'), ['h1', 'h2'])            # merge must not drop hidden columns
        self.assertEqual(len(self.get('/api/cards?include_hidden=true')['cards']), 8)
        self.assert_invariants()

    def test_hiding_a_column_via_update_still_returns_it(self):
        r = self.c.put('/api/column/doing', json={'hidden': True})
        self.assertEqual(r.status_code, 200)
        self.assertEqual([c['id'] for c in r.get_json()['cards']], ['d1', 'd2'])
        self.assertNotIn('doing', [c['id'] for c in self.get('/api/board')['columns']])


class ListCardsTests(Base):
    def test_limit_returns_the_first_n_in_global_order(self):
        r = self.get('/api/cards?limit=2')
        self.assertEqual([c['id'] for c in r['cards']], ['t1', 'd1'])
        self.assertEqual(r['total'], 5)

    def test_top_of_a_column(self):
        self.assertEqual([c['id'] for c in self.get('/api/cards?column=todo&limit=1')['cards']], ['t1'])
        self.assertEqual(self.get('/api/cards?column=todo&limit=1')['cards'][0]['column'], 'todo')

    def test_offset_pages(self):
        self.assertEqual([c['id'] for c in self.get('/api/cards?limit=2&offset=2')['cards']], ['t2', 'd2'])
        self.assertEqual(self.get('/api/cards?offset=99')['cards'], [])

    def test_filters(self):
        self.post(title='tagged', column='todo', project='Proj', assignee='sam')
        self.assertEqual(len(self.get('/api/cards?project=Proj')['cards']), 1)
        self.assertEqual(len(self.get('/api/cards?assignee=sam')['cards']), 1)
        self.assertEqual([c['id'] for c in self.get('/api/cards?query=ABOUT%20D1')['cards']], ['d1'])

    def test_meeting_flag(self):
        m = self.post(title='standup', column='todo', meeting='true')   # MCP clients send string booleans
        self.assertTrue(m['meeting'])
        self.assertNotIn('meeting', self.post(title='plain', column='todo'))
        self.assertEqual([c['id'] for c in self.get('/api/cards?meeting=true')['cards']], [m['id']])
        self.assertEqual(self.get('/api/cards?meeting=false')['total'], 5 + 1)
        board = self.get('/api/board')
        flagged = [k['id'] for col in board['columns'] for k in col['cards'] if k.get('meeting')]
        self.assertEqual(flagged, [m['id']])
        self.assertNotIn('meeting', self.put(m['id'], meeting=False))
        self.assertTrue(self.put(m['id'], meeting=True)['meeting'])
        self.assertTrue(self.put(m['id'], title='renamed')['meeting'])   # other edits keep the flag

    def test_outlier_flag_set_cleared_and_filtered(self):
        o = self.post(title='stuck timer', column='todo', outlier='true')   # MCP clients send string booleans
        self.assertTrue(o['outlier'])
        self.assertNotIn('outlier', self.post(title='plain', column='todo'))
        self.assertEqual([c['id'] for c in self.get('/api/cards?outlier=true')['cards']], [o['id']])
        self.assertEqual(self.get('/api/cards?outlier=false')['total'], 5 + 1)
        board = self.get('/api/board')
        self.assertEqual([k['id'] for col in board['columns'] for k in col['cards'] if k.get('outlier')], [o['id']])
        self.assertNotIn('outlier', self.put(o['id'], outlier=False))
        self.assertTrue(self.put(o['id'], outlier='true')['outlier'])
        self.assertTrue(self.put(o['id'], title='renamed')['outlier'])   # other edits keep the flag
        self.assertNotIn('outlier', self.put(o['id'], outlier='false'))

    def test_bad_paging_is_rejected(self):
        for q in ('limit=-1', 'limit=abc', 'offset=-3'):
            self.assertEqual(self.c.get('/api/cards?' + q).status_code, 400, q)


class McpPromptTests(Base):
    def rpc(self, method, **params):
        r = self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params})
        return r.get_json()

    def prompt_text(self, **arguments):
        out = self.rpc('prompts/get', name='estimate_cards', arguments=arguments)
        return out['result']['messages'][0]['content']['text']

    def test_the_server_advertises_and_lists_the_estimate_prompt(self):
        init = self.rpc('initialize', protocolVersion='2025-06-18')
        self.assertIn('prompts', init['result']['capabilities'])
        listed = self.rpc('prompts/list')['result']['prompts']
        self.assertEqual([p['name'] for p in listed], ['estimate_cards'])
        arg = listed[0]['arguments'][0]
        self.assertEqual((arg['name'], arg['required']), ('count', False))

    def test_count_defaults_to_one_and_limits_the_run(self):
        self.assertIn('Estimate 1 backlog card ', self.prompt_text())
        self.assertIn('exactly 1 and then stop', self.prompt_text())
        text = self.prompt_text(count='3')                                            # prompt arguments are strings
        self.assertIn('Estimate 3 backlog cards ', text)
        self.assertIn('exactly 3 and then stop', text)
        self.assertEqual(self.prompt_text(count=3), text)

    def test_the_prompt_names_the_skip_rules_and_the_write_steps(self):
        text = self.prompt_text()
        for needle in ('not in the active sprint', 'not in a done column', 'estimate_source "human" is never overwritten',
                       'similar_cards', 'estimate_source = "ai"', 'add_card_note', 'Leave original_estimate alone',
                       'do not offer to do the whole backlog', 'table', 'run high on small cards', 'long-card flags are often wrong'):
            self.assertIn(needle, text, needle)

    def test_many_cards_ask_for_the_token_cost_first(self):
        self.assertNotIn('expected cost', self.prompt_text(count=5))
        text = self.prompt_text(count=6)
        self.assertIn('expected cost', text)
        self.assertIn('22,800 tokens for 6 cards', text)

    def test_a_bad_count_or_prompt_name_is_an_error(self):
        for bad in ('0', '-2', 'lots', '1.5'):
            out = self.rpc('prompts/get', name='estimate_cards', arguments={'count': bad})
            self.assertEqual(out['error']['code'], -32602, bad)
        self.assertEqual(self.rpc('prompts/get', name='nope')['error']['code'], -32602)


class McpTests(Base):
    def call(self, name, **arguments):
        r = self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                       'params': {'name': name, 'arguments': arguments}})
        result = r.get_json()['result']
        self.assertFalse(result['isError'], result)
        return result.get('structuredContent')

    def test_outlier_flag_over_mcp(self):
        o = self.call('create_card', title='stuck timer', outlier='true')
        self.assertTrue(o['outlier'])
        self.assertEqual([c['id'] for c in self.call('list_cards', outlier='true')['cards']], [o['id']])
        self.assertNotIn('outlier', self.call('update_card', id=o['id'], outlier='false'))

    def test_list_cards_limit_and_string_arguments(self):
        out = self.call('list_cards', column='todo', limit='1')
        self.assertEqual([c['id'] for c in out['cards']], ['t1'])
        self.assertEqual(out['total'], 3)

    def test_get_board_hidden_flag_accepts_strings(self):
        self.assertEqual(len(self.call('get_board')['columns']), 3)
        self.assertEqual(len(self.call('get_board', include_hidden='true')['columns']), 4)
        self.assertEqual(len(self.call('list_columns', include_hidden=True)['columns']), 4)

    def test_create_and_update_card_position(self):
        top = self.call('create_card', title='top', column='todo', position=0)
        self.assertEqual(self.ids('todo')[0], top['id'])
        self.call('update_card', id='t3', position=0)
        self.assertEqual(self.ids('todo')[0], 't3')
        self.assert_invariants()

    def test_sprint_tools(self):
        sp = self.call('create_sprint', end_date=day(3))
        self.assertEqual((sp['state'], sp['start_date']), ('planned', day(0)))           # no start_date given: today
        card = self.call('create_card', title='s', sprint=sp['id'])        # planned before the start, so it is committed
        self.assertEqual(card['sprint'], sp['id'])
        self.assertEqual(self.call('start_sprint', id=sp['id'])['state'], 'active')
        self.assertEqual([c['id'] for c in self.call('list_cards', sprint='active')['cards']], [card['id']])
        self.call('update_card', id=card['id'], column='done')
        out = self.call('complete_sprint', id=sp['id'], start_next='true')
        self.assertEqual((out['committed'], out['completed'], out['unfinished']), (1, 1, 0))
        self.assertEqual(out['next_sprint']['state'], 'active')
        self.assertEqual(len(self.call('list_sprints')['sprints']), 1)
        self.assertEqual(self.call('get_card_sprint_history', id=card['id'])['sprint'], sp['id'])
        self.call('update_sprint', id=out['next_sprint']['id'], goal='Ship it')
        self.call('delete_sprint', id=out['next_sprint']['id'])


class DescriptionEditsTests(Base):
    def setUp(self):
        super().setUp()
        self.card = self.post(title='e', description='- [ ] Cause found\n- [ ] Fixed\nShipped: no\nx x')

    def edit(self, edits, **extra):
        return self.c.put(f"/api/card/{self.card['id']}", json=dict(description_edits=edits, **extra))

    def text(self):
        return self.get('/api/cards?include_hidden=true')['cards'] and next(
            c['description'] for c in self.get('/api/cards?include_hidden=true')['cards'] if c['id'] == self.card['id'])

    def test_one_match_ticks_a_box_and_reports_the_count(self):
        r = self.edit([{'find': '- [ ] Cause found', 'replace': '- [x] Cause found'}])
        self.assertEqual(r.status_code, 200, r.data)
        body = r.get_json()
        self.assertEqual(body['description_replacements'], 1)
        self.assertNotIn('description', body)
        self.assertEqual(self.text(), '- [x] Cause found\n- [ ] Fixed\nShipped: no\nx x')

    def test_several_matches_refused_and_nothing_changes(self):
        r = self.edit([{'find': '- [ ]', 'replace': '- [x]'}])
        self.assertEqual(r.status_code, 409)
        self.assertIn('2 times', r.get_json()['error'])
        self.assertEqual(self.text(), self.card['description'])

    def test_no_match_refused_and_nothing_changes(self):
        r = self.edit([{'find': 'nope', 'replace': 'y'}])
        self.assertEqual(r.status_code, 409)
        self.assertIn('0 times', r.get_json()['error'])
        self.assertEqual(self.text(), self.card['description'])

    def test_replace_all(self):
        r = self.edit([{'find': '- [ ]', 'replace': '- [x]', 'replaceAll': True}])
        self.assertEqual(r.get_json()['description_replacements'], 2)
        self.assertEqual(self.text().count('- [x]'), 2)

    def test_edits_apply_in_order_and_a_late_miss_changes_nothing(self):
        r = self.edit([{'find': 'Shipped: no', 'replace': 'Shipped: v1'}, {'find': 'Shipped: v1', 'replace': 'Shipped: v2'}])
        self.assertEqual(r.status_code, 200)
        self.assertIn('Shipped: v2', self.text())
        r = self.edit([{'find': 'Shipped: v2', 'replace': 'Shipped: v3'}, {'find': 'missing', 'replace': ''}])
        self.assertEqual(r.status_code, 409)
        self.assertIn('Shipped: v2', self.text())

    def test_with_description_is_refused_and_string_form_is_accepted(self):
        r = self.edit([{'find': 'Fixed', 'replace': 'Done'}], description='other')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.text(), self.card['description'])
        r = self.edit(json.dumps([{'find': 'Fixed', 'replace': 'Done'}]))
        self.assertEqual(r.status_code, 200, r.data)
        self.assertIn('- [ ] Done', self.text())

    def test_malformed_edits_are_refused(self):
        for bad in ('not json', [], [{'find': '', 'replace': 'x'}], [{'replace': 'x'}], 5):
            self.assertEqual(self.edit(bad).status_code, 400, bad)

    def test_other_fields_still_update_with_edits_and_mcp_tool_works(self):
        r = self.edit([{'find': 'Fixed', 'replace': 'Done'}], title='renamed')
        self.assertEqual(r.get_json()['title'], 'renamed')
        out = McpTests.call(self, 'update_card', id=self.card['id'], description_edits='[{"find":"Done","replace":"Fixed"}]')
        self.assertEqual(out['description_replacements'], 1)


class CardLinkTests(Base):
    def call(self, name, **arguments):
        r = self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                       'params': {'name': name, 'arguments': arguments}})
        result = r.get_json()['result']
        self.assertFalse(result['isError'], result)
        return result.get('structuredContent')

    def links(self, card_id):
        return self.get(f'/api/cards?query={card_id}')['cards'][0]['links']

    def test_add_and_remove_one_link(self):
        a = self.c.post('/api/card/t1/links', json={'url': 'https://a.example', 'text': 'A'})
        self.assertEqual(a.status_code, 201, a.data)
        b = self.c.post('/api/card/t1/links', json={'url': 'https://b.example'})
        self.assertEqual(b.get_json()['links'], [{'text': 'A', 'url': 'https://a.example'},
                                                 {'text': 'https://b.example', 'url': 'https://b.example'}])
        r = self.c.delete('/api/card/t1/links', json={'url': 'https://a.example'})
        self.assertEqual(r.get_json(), {'id': 't1', 'links': [{'text': 'https://b.example', 'url': 'https://b.example'}]})
        self.assertEqual(self.links('t1'), r.get_json()['links'])

    def test_same_url_updates_text_not_duplicate(self):
        self.c.post('/api/card/t1/links', json={'url': 'https://a.example', 'text': 'old'})
        self.c.post('/api/card/t1/links', json={'url': 'https://b.example', 'text': 'B'})
        r = self.c.post('/api/card/t1/links', json={'url': 'https://a.example', 'text': 'new'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()['links'], [{'text': 'new', 'url': 'https://a.example'},
                                                 {'text': 'B', 'url': 'https://b.example'}])

    def test_errors(self):
        self.assertEqual(self.c.delete('/api/card/t1/links', json={'url': 'https://nope'}).status_code, 404)
        self.assertEqual(self.c.post('/api/card/t1/links', json={}).status_code, 400)
        self.assertEqual(self.c.post('/api/card/zzz/links', json={'url': 'https://a'}).status_code, 404)

    def test_update_card_links_still_replaces_whole_list(self):
        self.c.post('/api/card/t1/links', json={'url': 'https://a.example'})
        self.c.put('/api/card/t1', json={'links': [{'url': 'https://z.example', 'text': 'Z'}]})
        self.assertEqual(self.links('t1'), [{'text': 'Z', 'url': 'https://z.example'}])

    def test_mcp_tools(self):
        out = self.call('add_card_link', id='t1', url='https://a.example', text='A')
        self.assertEqual(out['links'], [{'text': 'A', 'url': 'https://a.example'}])
        self.call('add_card_link', id='t1', url='https://b.example')
        out = self.call('remove_card_link', id='t1', url='https://a.example')
        self.assertEqual([l['url'] for l in out['links']], ['https://b.example'])


class CardNoteTests(Base):
    def note(self, card_id, text):
        return self.c.post(f'/api/card/{card_id}/notes', json={'text': text})

    def test_note_added_description_untouched(self):
        before = self.get('/api/cards?query=t1')['cards'][0]
        r = self.note('t1', ' halfway there ')
        self.assertEqual(r.status_code, 201, r.data)
        body = r.get_json()
        self.assertEqual(set(body), {'id', 'note'})          # the note and the card id, not the card
        self.assertEqual(body['id'], 't1')
        self.assertEqual(body['note']['text'], 'halfway there')
        self.assertRegex(body['note']['at'], r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$')
        self.assertEqual(self.get('/api/cards?query=t1')['cards'][0]['description'], before['description'])

    def test_notes_listed_oldest_first_in_history(self):
        self.note('t1', 'one')
        self.note('t1', 'two')
        notes = self.get('/api/card/t1/history')['notes']
        self.assertEqual([n['text'] for n in notes], ['one', 'two'])
        self.assertEqual(self.get('/api/card/t2/history')['notes'], [])

    def test_unknown_card_and_empty_text_are_errors(self):
        self.assertEqual(self.note('nope', 'x').status_code, 404)
        self.assertEqual(self.note('t1', '   ').status_code, 400)
        self.assertEqual(self.c.post('/api/card/t1/notes', json={}).status_code, 400)

    def test_notes_survive_merge_import_and_card_delete_removes_them(self):
        self.note('t1', 'keep me')
        r = self.c.post('/api/board/import', data={'mode': 'merge', 'file': (io.BytesIO(b'{"columns": []}'), 'b.json')},
                        content_type='multipart/form-data')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(self.get('/api/card/t1/history')['notes'][0]['text'], 'keep me')
        self.assertEqual(self.c.delete('/api/card/t1').status_code, 200)
        with db.read() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM card_notes WHERE card_id = 't1'").fetchone()[0], 0)

    def test_mcp_tool(self):
        r = self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                      'params': {'name': 'add_card_note', 'arguments': {'id': 't1', 'text': 'via mcp'}}})
        res = r.get_json()['result']['structuredContent']
        self.assertEqual(res['note']['source'], 'mcp')
        self.assertEqual(res['id'], 't1')

    # ---- edit and delete
    def edit_note(self, card_id, note_id, text):
        return self.c.put(f'/api/card/{card_id}/notes/{note_id}', json={'text': text})

    def test_edit_keeps_id_time_and_source_and_sets_edited_at(self):
        note = self.note('t1', 'first draft').get_json()['note']
        self.assertNotIn('edited_at', note)                           # only an edited note carries it
        r = self.edit_note('t1', note['id'], '  better text ')
        self.assertEqual(r.status_code, 200, r.data)
        body = r.get_json()
        self.assertEqual(set(body), {'id', 'note'})
        edited = body['note']
        self.assertEqual((edited['id'], edited['at'], edited['source']), (note['id'], note['at'], note['source']))
        self.assertEqual(edited['text'], 'better text')
        self.assertRegex(edited['edited_at'], r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$')
        listed = self.get('/api/card/t1/history')['notes']
        self.assertEqual([(n['id'], n['text']) for n in listed], [(note['id'], 'better text')])
        self.assertIn('edited_at', listed[0])

    def test_edit_errors(self):
        note = self.note('t1', 'x').get_json()['note']
        self.assertEqual(self.edit_note('t1', note['id'], '   ').status_code, 400)
        self.assertEqual(self.c.put(f"/api/card/t1/notes/{note['id']}", json={}).status_code, 400)
        self.assertEqual(self.edit_note('t1', 99999, 'y').status_code, 404)
        self.assertEqual(self.edit_note('t2', note['id'], 'y').status_code, 404)    # a note of another card
        self.assertEqual(self.get('/api/card/t1/history')['notes'][0]['text'], 'x')

    def test_delete_removes_the_note_completely(self):
        a = self.note('t1', 'wrong').get_json()['note']
        b = self.note('t1', 'right').get_json()['note']
        r = self.c.delete(f"/api/card/t1/notes/{a['id']}")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.get_json(), {'id': 't1', 'deleted': a['id']})
        self.assertEqual([n['text'] for n in self.get('/api/card/t1/history')['notes']], ['right'])
        with db.read() as conn:                                      # no audit row is kept
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM card_notes WHERE id = ?', (a['id'],)).fetchone()[0], 0)
        self.assertEqual(self.c.delete(f"/api/card/t1/notes/{a['id']}").status_code, 404)
        self.assertEqual(self.c.delete(f"/api/card/t2/notes/{b['id']}").status_code, 404)   # not this card's note
        self.assertEqual(len(self.get('/api/card/t1/history')['notes']), 1)

    def test_edited_at_survives_merge_import(self):
        note = self.note('t1', 'old').get_json()['note']
        self.edit_note('t1', note['id'], 'new')
        r = self.c.post('/api/board/import', data={'mode': 'merge', 'file': (io.BytesIO(b'{"columns": []}'), 'b.json')},
                        content_type='multipart/form-data')
        self.assertEqual(r.status_code, 200, r.data)
        kept = self.get('/api/card/t1/history')['notes'][0]
        self.assertEqual(kept['text'], 'new')
        self.assertIn('edited_at', kept)

    def test_migration_from_v15_adds_edited_at_and_keeps_notes(self):
        import sqlite3
        conn = sqlite3.connect(':memory:')
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE card_notes (id INTEGER PRIMARY KEY AUTOINCREMENT, card_id TEXT NOT NULL, "
                     "at TEXT NOT NULL, text TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'api')")
        conn.execute("INSERT INTO card_notes (card_id, at, text, source) VALUES ('c', '2026-01-01T00:00:00Z', 'kept', 'mcp')")
        db._migrate_15_to_16(conn)
        db._migrate_15_to_16(conn)                                    # safe to run twice
        row = conn.execute('SELECT text, source, edited_at FROM card_notes').fetchone()
        self.assertEqual((row['text'], row['source'], row['edited_at']), ('kept', 'mcp', None))
        self.assertGreaterEqual(db.SCHEMA_VERSION, 16)                 # this migration is v16; later ones are tested on their own

    def mcp(self, name, **arguments):
        r = self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                      'params': {'name': name, 'arguments': arguments}})
        return r.get_json()['result']

    def test_mcp_update_and_delete_note(self):
        tools = {t['name']: t for t in self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
                 .get_json()['result']['tools']}
        self.assertIn('update_card_note', tools)
        self.assertIn('delete_card_note', tools)
        self.assertNotIn('cannot be edited or deleted', tools['add_card_note']['description'])
        note = self.mcp('add_card_note', id='t1', text='draft')['structuredContent']['note']
        upd = self.mcp('update_card_note', id='t1', note_id=note['id'], text='final')['structuredContent']
        self.assertEqual((upd['note']['id'], upd['note']['text'], upd['note']['source']), (note['id'], 'final', 'mcp'))
        self.assertIn('edited_at', upd['note'])
        gone = self.mcp('delete_card_note', id='t1', note_id=str(note['id']))['structuredContent']   # a string id works too
        self.assertEqual(gone, {'id': 't1', 'deleted': note['id']})
        self.assertEqual(self.get('/api/card/t1/history')['notes'], [])
        self.assertTrue(self.mcp('delete_card_note', id='t1', note_id=note['id']).get('isError'))

    def test_card_page_note_changes_redraw_only_the_side_panes(self):
        js = self.c.get('/static/card.js').data.decode()
        item = js[js.index('function noteItem'):js.index('function renderHistory')]
        self.assertNotIn('load()', item)                    # a note edit or delete must not reload (and so wipe) the card form
        self.assertIn('refreshSide()', item)
        self.assertEqual(item.count('await refreshSide()'), 2)    # after an edit and after a delete
        self.assertIn('function refreshSide', js)
        self.assertIn('let panes = null', js)                 # not "side": render() has a local of that name (a TDZ error at load)
        self.assertNotIn('side = {', js.replace('const side = el', ''))

    def test_notes_can_be_added_from_the_card_page(self):
        js = self.c.get('/static/card.js').data.decode()
        self.assertIn("send('POST', '/api/card/' + encodeURIComponent(cardId) + '/notes'", js)
        self.assertIn('Add note', js)
        self.assertIn('Add a note', js)

    def test_card_page_marks_its_changes_as_coming_from_the_ui(self):
        js = self.c.get('/static/card.js').data.decode() + self.c.get('/static/cardshared.js').data.decode()
        self.assertIn("'X-Perkan-Source': 'ui'", js)
        r = self.c.post('/api/card/t1/notes', json={'text': 'from the page'}, headers={'X-Perkan-Source': 'ui'})
        self.assertEqual(r.get_json()['note']['source'], 'ui')

    def test_ui_has_edit_and_delete_on_the_card_page(self):
        page = self.c.get('/static/card.js').data.decode()
        for needle in ("send('PUT'", "send('DELETE'", '/notes/', 'edited_at', 'confirm('):
            self.assertIn(needle, page)


class BackdateTests(InActiveSprint, Base):
    """started_ago_minutes / at: a move or creation recorded as having happened earlier."""

    def work_minutes(self, card_id):
        return self.get(f'/api/card/{card_id}/history')['time_in_columns']['work_minutes']

    def test_move_with_started_ago_minutes_records_an_earlier_row_and_counts_the_time(self):
        self.c.put('/api/column/doing', json={'counts_as_work': True})
        self.put('t1', column='doing', started_ago_minutes=18)
        row = self.get('/api/card/t1/history')['history'][-1]
        self.assertEqual((row['from'], row['to'], row['source']), ('todo', 'doing', 'backdated'))
        age = (datetime.datetime.now(datetime.timezone.utc) - datetime.datetime.strptime(row['at'], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=datetime.timezone.utc))
        self.assertAlmostEqual(age.total_seconds() / 60, 18, delta=1)
        self.assertIn(self.work_minutes('t1'), (18, 19))
        board = {c['id']: c for col in self.get('/api/board')['columns'] for c in col['cards']}
        self.assertIn(board['t1']['work_minutes'], (18, 19))

    def test_create_in_a_working_column_with_started_ago_minutes(self):
        self.c.put('/api/column/doing', json={'counts_as_work': True})
        card = self.post(title='unplanned', column='doing', started_ago_minutes=30)
        hist = self.get(f"/api/card/{card['id']}/history")
        self.assertEqual([(e['from'], e['to'], e['source']) for e in hist['history']], [(None, 'doing', 'backdated')])
        self.assertIn(hist['time_in_columns']['work_minutes'], (30, 31))
        self.assertEqual(hist['created_at'], hist['history'][0]['at'])

    def test_at_is_accepted_as_a_timestamp(self):
        at = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=5)).strftime('%Y-%m-%dT%H:%M:%SZ')
        self.put('t1', column='doing', at=at)
        self.assertEqual(self.get('/api/card/t1/history')['history'][-1]['at'], at)

    def test_future_and_too_early_times_are_refused(self):
        future = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=5)).strftime('%Y-%m-%dT%H:%M:%SZ')
        for body in ({'at': future}, {'started_ago_minutes': -1}, {'started_ago_minutes': 'soon'},
                     {'at': 'yesterday'}, {'started_ago_minutes': 5, 'at': future}):
            r = self.c.put('/api/card/t1', json=dict(body, column='doing'))
            self.assertEqual(r.status_code, 400, (body, r.data))
        r = self.c.put('/api/card/t1', json={'column': 'doing', 'started_ago_minutes': 10 ** 12})   # absurdly early
        self.assertEqual(r.status_code, 400, r.data)
        self.assertEqual(self.get('/api/card/t1')['column'], 'todo')            # nothing moved
        self.put('t1', column='doing')
        earlier = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M:%SZ')
        r = self.c.put('/api/card/t1', json={'column': 'done', 'at': earlier})  # before the move into doing
        self.assertEqual(r.status_code, 400, r.data)
        self.assertEqual(self.get('/api/card/t1')['column'], 'doing')
        self.assertEqual(len(self.get('/api/card/t1/history')['history']), 1)
        r = self.c.post('/api/card', json={'title': 'x', 'column': 'doing', 'at': future})
        self.assertEqual(r.status_code, 400)

    def test_back_dating_without_a_column_change_is_refused(self):
        r = self.c.put('/api/card/t1', json={'title': 'renamed', 'started_ago_minutes': 5})
        self.assertEqual(r.status_code, 400, r.data)

    def test_time_before_the_card_joined_the_sprint_is_not_in_the_burnup(self):
        # an existing sprint member moved to a working column: the join came first, so earlier time stays out
        self.c.put('/api/column/doing', json={'counts_as_work': True})
        with db.write() as conn:
            conn.execute("UPDATE sprints SET start_date = '2000-01-01' WHERE state = 'active'")
            sid = db.active_sprint(conn)
            conn.execute('UPDATE card_sprint_history SET at = ? WHERE card_id = ?',
                         ((datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=10)).strftime('%Y-%m-%dT%H:%M:%SZ'), 't1'))
        self.put('t1', column='doing', started_ago_minutes=60)
        with db.read() as conn:
            out = db.sprint_burnup(conn, sid)
        mine = next(c for c in out['cards'] if c['id'] == 't1')
        self.assertTrue(10 <= mine['minutes'] < 12, mine)         # only the 10 minutes since it joined
        self.assertIn(self.work_minutes('t1'), (60, 61))          # but all 60 are worked time on the card

    def test_a_card_created_back_dated_joins_the_sprint_at_the_back_dated_time(self):
        self.c.put('/api/column/doing', json={'counts_as_work': True})
        card = self.post(title='late', column='doing', started_ago_minutes=60)
        with db.write() as conn:
            conn.execute("UPDATE sprints SET start_date = '2000-01-01' WHERE state = 'active'")
            sid = db.active_sprint(conn)
            out = db.sprint_burnup(conn, sid)
        mine = next(c for c in out['cards'] if c['id'] == card['id'])
        self.assertTrue(60 <= mine['minutes'] < 62, mine)

    def test_backdate_moves_the_sprint_join_when_it_came_with_the_start(self):
        self.c.put('/api/column/doing', json={'counts_as_work': True})
        card = self.post(title='dummy', column='doing')            # created and joined the sprint just now
        self.assertEqual(self.c.post(f"/api/card/{card['id']}/backdate", json={'minutes': 180}).status_code, 200)
        with db.write() as conn:
            conn.execute("UPDATE sprints SET start_date = '2000-01-01' WHERE state = 'active'")
            sid = db.active_sprint(conn)
            out = db.sprint_burnup(conn, sid)
        mine = next(c for c in out['cards'] if c['id'] == card['id'])
        self.assertTrue(180 <= mine['minutes'] < 182, mine)

    def test_backdate_leaves_the_sprint_join_alone_when_the_card_was_in_the_sprint_before_its_start(self):
        self.c.put('/api/column/doing', json={'counts_as_work': True})
        self.put('t1', column='doing')                              # t1 joined the sprint in setUp, before this move
        with db.read() as conn:
            before = [r['at'] for r in conn.execute('SELECT at FROM card_sprint_history WHERE card_id = ?', ('t1',))]
        self.put('t1', column='doing')
        with db.write() as conn:
            conn.execute("UPDATE card_sprint_history SET at = '2026-01-01T00:00:00Z' WHERE card_id = 't1'")
            conn.execute("UPDATE card_history SET at = '2026-12-01T00:00:00Z' WHERE card_id = 't1'")
        self.assertEqual(self.c.post('/api/card/t1/backdate', json={'minutes': 30}).status_code, 200)
        with db.read() as conn:
            after = [r['at'] for r in conn.execute('SELECT at FROM card_sprint_history WHERE card_id = ?', ('t1',))]
        self.assertEqual(after, ['2026-01-01T00:00:00Z'])

    def test_time_after_the_card_joined_the_sprint_is_in_the_burnup(self):
        self.c.put('/api/column/doing', json={'counts_as_work': True})
        with db.write() as conn:
            conn.execute("UPDATE sprints SET start_date = '2000-01-01' WHERE state = 'active'")
            sid = db.active_sprint(conn)
            conn.execute('UPDATE card_sprint_history SET at = ? WHERE card_id = ?',
                         ((datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=3)).strftime('%Y-%m-%dT%H:%M:%SZ'), 't1'))
        self.put('t1', column='doing', started_ago_minutes=18)
        with db.read() as conn:
            out = db.sprint_burnup(conn, sid)
        mine = next(c for c in out['cards'] if c['id'] == 't1')
        self.assertTrue(18 <= mine['minutes'] < 20, mine)

    def test_the_original_estimate_still_locks_as_before(self):
        card = self.post(title='est', column='doing', started_ago_minutes=10, original_estimate=60)
        self.assertEqual(card['original_estimate'], 60)
        r = self.c.put(f"/api/card/{card['id']}", json={'original_estimate': 90})
        self.assertEqual(r.status_code, 409)

    def test_backdate_endpoint_shifts_the_start_of_the_current_stay(self):
        self.c.put('/api/column/doing', json={'counts_as_work': True})
        self.put('t1', column='doing')
        before = self.get('/api/card/t1/history')['history'][-1]['at']
        r = self.c.post('/api/card/t1/backdate', json={'minutes': 25})
        self.assertEqual(r.status_code, 200, r.data)
        hist = self.get('/api/card/t1/history')
        row = hist['history'][-1]
        self.assertEqual(row['source'], 'backdated')
        delta = datetime.datetime.strptime(before, '%Y-%m-%dT%H:%M:%SZ') - datetime.datetime.strptime(row['at'], '%Y-%m-%dT%H:%M:%SZ')
        self.assertEqual(delta.total_seconds(), 25 * 60)
        self.assertIn(hist['time_in_columns']['work_minutes'], (25, 26))
        self.assertEqual(len(hist['history']), 1)

    def test_backdate_endpoint_refuses_bad_input_and_going_before_the_previous_row(self):
        self.put('t1', column='doing')
        for body in ({}, {'minutes': 0}, {'minutes': -3}, {'minutes': 'x'}, {'minutes': True}, {'minutes': 10 ** 12}):
            self.assertEqual(self.c.post('/api/card/t1/backdate', json=body).status_code, 400, body)
        self.put('t1', column='done')
        # only seconds passed since the move into doing, so an hour back is before that row
        self.assertEqual(self.c.post('/api/card/t1/backdate', json={'minutes': 60}).status_code, 400)
        self.assertEqual(self.c.post('/api/card/nope/backdate', json={'minutes': 5}).status_code, 404)

    def test_backdate_endpoint_needs_a_history_row(self):
        self.assertEqual(self.c.post('/api/card/t1/backdate', json={'minutes': 5}).status_code, 409)

    def test_mcp_tools_accept_and_describe_the_argument(self):
        import mcp_server
        tools = {t[0]: t for t in mcp_server.TOOLS} if hasattr(mcp_server, 'TOOLS') else {}
        for name in ('create_card', 'update_card'):
            self.assertIn('started_ago_minutes', json.dumps(tools[name][2]))
        self.assertIn('minutes', tools['backdate_card'][2]['properties'])


class HistoryTests(InActiveSprint, Base):
    def test_create_records_history_but_no_dates(self):
        card = self.post(title='x', column='todo')
        self.assertNotIn('started_at', card)
        self.assertNotIn('completed_at', card)
        h = self.get(f"/api/card/{card['id']}/history")
        self.assertEqual([(e['from'], e['to']) for e in h['history']], [(None, 'todo')])

    def test_first_move_starts_and_move_into_done_completes(self):
        self.put('t1', column='doing')
        c = self.get('/api/cards?query=t1')['cards'][0]
        self.assertIn('started_at', c)
        self.assertNotIn('completed_at', c)
        moved = self.put('t1', column='done')
        self.assertIn('completed_at', moved)
        h = self.get('/api/card/t1/history')
        self.assertEqual([(e['from'], e['to']) for e in h['history']], [('todo', 'doing'), ('doing', 'done')])

    def test_move_between_done_columns_keeps_completion(self):
        with db.write() as conn:
            conn.execute("INSERT INTO columns (id,title,color,hidden,position,is_done) VALUES ('done2','Done 1','#1',1,9,1)")
        done = self.put('t1', column='done')['completed_at']
        db_rows = self.get('/api/card/t1/history')['history']
        again = self.put('t1', column='done2')
        self.assertEqual(again['completed_at'], done)
        self.assertEqual(len(self.get('/api/card/t1/history')['history']), len(db_rows) + 1)

    def test_moving_out_of_done_clears_completion_and_reentry_resets_it(self):
        self.put('t1', column='done')
        out = self.put('t1', column='doing')
        self.assertNotIn('completed_at', out)
        with db.write() as conn:   # make the re-entry distinguishable from the first one
            conn.execute("UPDATE card_history SET at = '2020-01-01T00:00:00Z'")
        again = self.put('t1', column='done')
        self.assertGreater(again['completed_at'], '2020-01-01T00:00:00Z')

    def test_plain_edit_records_nothing(self):
        self.put('t1', title='renamed')
        self.assertEqual(self.get('/api/card/t1/history')['history'], [])

    def test_source_header(self):
        r = self.c.put('/api/card/t1', json={'column': 'doing'}, headers={'X-Perkan-Source': 'ui'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.get('/api/card/t1/history')['history'][0]['source'], 'ui')

    def test_delete_column_move_to_records_moves(self):
        r = self.c.delete('/api/column/doing', json={'move_to': 'done'})
        self.assertEqual(r.status_code, 200)
        c = self.get('/api/cards?query=d1')['cards'][0]
        self.assertIn('completed_at', c)

    def test_history_of_unknown_card_is_404(self):
        self.assertEqual(self.c.get('/api/card/nope/history').status_code, 404)

    def test_column_is_done_flag(self):
        cols = {c['id']: c for c in self.get('/api/columns?include_hidden=true')['columns']}
        self.assertTrue(cols['done']['is_done'])          # title starts with "Done"
        self.assertFalse(cols['todo']['is_done'])
        r = self.c.put('/api/column/doing', json={'is_done': True})
        self.assertTrue(r.get_json()['is_done'])
        r = self.c.post('/api/column', json={'title': 'Shipped', 'is_done': True})
        self.assertTrue(r.get_json()['is_done'])

    def test_current_done_column(self):
        j = self.get('/api/columns?include_hidden=true')
        self.assertEqual(j['current_done']['id'], 'done')
        # marking another column moves the marker and implies is_done
        r = self.c.put('/api/column/doing', json={'is_current_done': True})
        self.assertTrue(r.get_json()['is_current_done'])
        self.assertTrue(r.get_json()['is_done'])
        cols = {c['id']: c for c in self.get('/api/columns?include_hidden=true')['columns']}
        self.assertFalse(cols['done']['is_current_done'])
        self.assertEqual(sum(c['is_current_done'] for c in cols.values()), 1)
        # "done" / "current_done" are aliases for it
        cid = self.c.post('/api/card', json={'title': 'A', 'column': 'current_done'}).get_json()['id']
        self.assertEqual(self.get('/api/card/' + cid + '/history')['history'][0]['to'], 'doing')
        # the alias wins even over a column whose id is literally "done" (here: no longer the current one)
        cid2 = self.c.post('/api/card', json={'title': 'B', 'column': 'done'}).get_json()['id']
        self.assertEqual(self.get('/api/card/' + cid2 + '/history')['history'][0]['to'], 'doing')
        # un-marking a done column clears the marker; alias then fails
        self.c.put('/api/column/doing', json={'is_done': False})
        self.assertIsNone(self.get('/api/columns')['current_done'])
        self.assertEqual(self.c.put('/api/card/' + cid, json={'column': 'current_done'}).status_code, 404)

    def test_backfill_from_description(self):
        b = board_fixture()
        b['columns'][2]['cards'] = [
            {'id': 'x1', 'title': 'X', 'description': 'work\nDONE 2026-11-04', 'order': 9e6},
            {'id': 'x2', 'title': 'Y', 'description': 'no date', 'order': 9.5e6}]
        with db.write() as conn:
            db.replace_board(conn, perkan._normalize_board(b))
        cards = {c['id']: c for c in self.get('/api/cards')['cards']}
        self.assertEqual(cards['x1']['completed_at'], '2026-11-04T00:00:00Z')
        self.assertNotIn('started_at', cards['x1'])
        self.assertNotIn('completed_at', cards['x2'])

    def test_merge_import_keeps_history(self):
        self.put('t1', column='done')
        r = self.c.post('/api/board/import', data={'mode': 'merge', 'file': (io.BytesIO(b'{"columns": []}'), 'b.json')},
                        content_type='multipart/form-data')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertIn('completed_at', self.get('/api/cards?query=t1')['cards'][0])

    def test_mcp_tool_lists_history(self):
        self.put('t1', column='doing')
        r = self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                      'params': {'name': 'get_card_history', 'arguments': {'id': 't1'}}})
        hist = r.get_json()['result']['structuredContent']['history']
        self.assertEqual([(e['to'], e['source']) for e in hist], [('doing', 'api')])


    def test_created_at_and_column_since(self):
        card = self.post(title='n', column='todo')
        self.assertEqual(card['created_at'], card['column_since'])
        h = self.get(f"/api/card/{card['id']}/history")
        self.assertEqual(h['history'][0]['at'], card['created_at'])
        with db.write() as conn:
            conn.execute("UPDATE card_history SET at='2026-01-01T00:00:00Z' WHERE card_id=?", (card['id'],))
        self.put(card['id'], title='renamed')                    # a plain edit does not reset anything
        c = self.get(f"/api/cards?query=renamed")['cards'][0]
        self.assertEqual(c['column_since'], '2026-01-01T00:00:00Z')
        moved = self.put(card['id'], column='doing')
        self.assertGreater(moved['column_since'], '2026-01-01T00:00:00Z')
        self.assertEqual(moved['created_at'], card['created_at'])  # moves never touch created_at

    def test_cards_from_before_history_have_no_dates(self):
        c = self.get('/api/cards?query=t2')['cards'][0]
        for key in ('created_at', 'started_at', 'completed_at', 'column_since'):
            self.assertNotIn(key, c)

    def test_stats_durations(self):
        a = self.post(title='A', column='todo', project='P')['id']
        b = self.post(title='B', column='todo')['id']
        self.put(a, column='doing')
        self.put(a, column='done')
        with db.write() as conn:
            conn.execute("UPDATE cards SET created_at='2026-01-01T00:00:00Z' WHERE id=?", (a,))
            ids = [r['id'] for r in conn.execute('SELECT id FROM card_history WHERE card_id=? ORDER BY id', (a,))]
            for hid, at in zip(ids, ['2026-01-01T00:00:00Z', '2026-01-04T00:00:00Z', '2026-01-06T12:00:00Z']):
                conn.execute('UPDATE card_history SET at=? WHERE id=?', (at, hid))
            conn.execute("UPDATE cards SET created_at='2026-01-10T00:00:00Z' WHERE id=?", (b,))
            conn.execute("UPDATE card_history SET at='2026-01-10T00:00:00Z' WHERE card_id=?", (b,))
            st = db.card_stats(conn, now='2026-01-12T12:00:00Z')
        rows = {r['id']: r for r in st['cards']}
        self.assertEqual((rows[a]['backlog_days'], rows[a]['work_days'], rows[a]['lead_days']), (3.0, 2.5, 5.5))
        self.assertNotIn('in_column_days', rows[a])                 # done cards are not "waiting"
        self.assertEqual(rows[b]['in_column_days'], 2.5)
        self.assertNotIn('backlog_days', rows[b])                   # not started yet
        self.assertEqual(st['summary']['lead_days']['n'], 1)
        self.assertEqual(st['summary']['completed'], 1)
        self.assertEqual(st['by_project']['P']['work_days']['avg'], 2.5)
        self.assertEqual(st['open_by_column']['todo']['max'], 2.5)

    def test_stats_endpoint_filters(self):
        a = self.post(title='A', column='todo', project='P')['id']
        self.post(title='B', column='todo')
        self.put(a, column='done')
        everything = self.get('/api/stats')
        self.assertEqual(len(everything['cards']), 2)             # fixture cards predate history, so they are left out
        only = self.get('/api/stats?project=P&cards=false')
        self.assertNotIn('cards', only)
        self.assertEqual(only['summary']['cards'], 1)
        self.assertEqual(self.get('/api/stats?completed_since=2999-01-01')['summary']['cards'], 0)
        self.assertEqual(self.c.get('/api/stats?created_since=yesterday').status_code, 400)

    def test_merge_import_keeps_created_at(self):
        card = self.post(title='keep', column='todo')
        r = self.c.post('/api/board/import', data={'mode': 'merge', 'file': (io.BytesIO(b'{"columns": []}'), 'b.json')},
                        content_type='multipart/form-data')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(self.get('/api/cards?query=keep')['cards'][0]['created_at'], card['created_at'])

    def test_mcp_stats_tool(self):
        self.post(title='A', column='todo')
        r = self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                      'params': {'name': 'get_card_stats', 'arguments': {'cards': False}}})
        out = r.get_json()['result']['structuredContent']
        self.assertNotIn('cards', out)
        self.assertEqual(out['summary']['cards'], 1)


class MigrationTests(unittest.TestCase):
    def test_v1_database_gets_one_global_order(self):
        """A v1 database (per-column order + array position) is renumbered into the order the
        list view shows today: visible cards by (order, column, position), hidden cards last."""
        import sqlite3
        import subprocess
        d = tempfile.mkdtemp(prefix='perkan-v1-')
        conn = sqlite3.connect(os.path.join(d, 'perkan.db'))
        conn.executescript("""
            CREATE TABLE columns (id TEXT PRIMARY KEY, title TEXT NOT NULL, color TEXT NOT NULL,
                                  hidden INTEGER NOT NULL DEFAULT 0, position INTEGER NOT NULL);
            CREATE TABLE projects (name TEXT PRIMARY KEY, color TEXT NOT NULL, position INTEGER NOT NULL);
            CREATE TABLE cards (id TEXT PRIMARY KEY, column_id TEXT NOT NULL REFERENCES columns(id) ON DELETE CASCADE,
                pos INTEGER NOT NULL, title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', project TEXT,
                assignee TEXT, color TEXT NOT NULL, ord REAL NOT NULL);
            CREATE INDEX idx_cards_column ON cards(column_id, pos);
            CREATE TABLE card_links (card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
                idx INTEGER NOT NULL, text TEXT NOT NULL, url TEXT NOT NULL, PRIMARY KEY (card_id, idx));
            INSERT INTO columns VALUES ('a','A','#111',0,0), ('b','B','#222',0,1), ('h','H','#333',1,2);
            -- ties at 1e6 (broken by column, then array position); array order differs from ord order
            INSERT INTO cards VALUES ('a1','a',0,'a1','',NULL,NULL,'#1',3000000),
                                     ('a2','a',1,'a2','',NULL,NULL,'#1',1000000),
                                     ('b1','b',0,'b1','',NULL,NULL,'#1',1000000),
                                     ('b2','b',1,'b2','',NULL,NULL,'#1',1000000),
                                     ('h1','h',0,'h1','',NULL,NULL,'#1',500000);
            INSERT INTO card_links VALUES ('a1',0,'x','http://x');
            PRAGMA user_version = 1;
        """)
        conn.commit()
        conn.close()
        code = ("import os; os.environ['PERKAN_DATA_DIR']=%r; import sys; sys.path.insert(0,%r); import app, db, json\n"
                "from app import app as a\n"
                "c=a.test_client(); r=c.get('/api/cards?include_hidden=true').get_json()['cards']\n"
                "print(json.dumps([[x['id'], x['order'], x['column']] for x in r]))\n"
                "print(json.dumps([k for col in c.get('/api/board?include_hidden=true').get_json()['columns'] for k in col['cards'] if k['id']=='a1'][0]['links']))\n"
                "print(db._connect().execute('PRAGMA user_version').fetchone()[0])\n"
                % (d, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
        out = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, check=True).stdout.split('\n')
        cards = json.loads(out[0])
        self.assertEqual([c[0] for c in cards], ['a2', 'b1', 'b2', 'a1', 'h1'])
        self.assertEqual([c[1] for c in cards], [1e6, 2e6, 3e6, 4e6, 5e6])
        self.assertEqual(json.loads(out[1]), [{'text': 'x', 'url': 'http://x'}])   # links survive the schema change
        self.assertEqual(out[2], str(db.SCHEMA_VERSION))

class FirstColumnGateTests(Base):
    def start_sprint(self):
        with db.write() as conn:
            sid = db.create_sprint(conn, '2999-01-01')
            db.start_sprint(conn, sid)
        return sid

    def try_put(self, card_id, **body):
        return self.c.put(f'/api/card/{card_id}', json=body)

    def test_card_outside_the_active_sprint_cannot_leave_the_first_column(self):
        self.assertEqual(self.try_put('t1', column='doing').status_code, 409)   # no active sprint at all
        self.start_sprint()
        r = self.try_put('t1', column='doing')                                  # backlog card
        self.assertEqual(r.status_code, 409, r.data)
        self.assertIn('active sprint', r.get_json()['error'])
        self.assertEqual(self.ids('doing'), ['d1', 'd2'])

    def test_card_in_another_sprint_cannot_leave_the_first_column(self):
        self.start_sprint()
        with db.write() as conn:
            other = db.create_sprint(conn, '2999-02-01')
        self.put('t1', sprint=other)
        self.assertEqual(self.try_put('t1', column='doing').status_code, 409)

    def test_card_in_the_active_sprint_can_move(self):
        self.start_sprint()
        self.put('t1', sprint='active')
        self.put('t1', column='doing')
        self.assertIn('t1', self.ids('doing'))

    def test_joining_the_sprint_and_moving_in_one_call_is_allowed(self):
        self.start_sprint()
        self.put('t2', sprint='active', column='doing')
        self.assertIn('t2', self.ids('doing'))

    def test_card_created_past_the_first_column_joins_the_active_sprint_mid_sprint(self):
        sid = self.start_sprint()
        with db.write() as conn:                                  # started long ago, so a new card is "mid-sprint"
            conn.execute("UPDATE sprints SET started_at = '2000-01-01T00:00:00Z' WHERE id = ?", (sid,))
        for col in ('doing', 'done'):
            card = self.post(title='walk-in ' + col, column=col)
            self.assertEqual(card['sprint'], sid)
            self.assertTrue(card['added_after_start'])
        self.assertNotIn('sprint', self.post(title='plain', column='todo'))                     # first column: backlog
        self.assertNotIn('sprint', self.post(title='explicit', column='doing', sprint='backlog'))  # explicit wins
        self.assertEqual(self.get('/api/sprints')['sprints'][0]['added'], 2)

    def test_card_created_past_the_first_column_without_an_active_sprint_stays_in_the_backlog(self):
        self.assertNotIn('sprint', self.post(title='no sprint', column='doing'))

    def test_the_rule_only_applies_to_leaving_the_first_column(self):
        self.start_sprint()
        self.put('d1', column='done')                 # backlog card already past the first column
        self.put('d1', column='todo')                 # moving back is fine
        self.put('t3', order=1.5)                     # reorder within the column is fine
        self.put('t3', title='renamed')


class SprintTests(Base):
    def mk(self, end=None, **kw):
        end = end or day(3)
        r = self.c.post('/api/sprint', json=dict(end_date=end, **kw))
        self.assertEqual(r.status_code, 201, r.get_json())
        return r.get_json()

    def card_sprint(self, cid):
        return self.get('/api/cards?include_hidden=true&include_closed=true&query=' + cid)['cards']

    def sprint_of(self, cid):
        return self.c.get('/api/card/' + cid + '/sprint-history').get_json()['sprint']

    def test_create_validates_and_names(self):
        self.assertEqual(self.c.post('/api/sprint', json={}).status_code, 400)
        self.assertEqual(self.c.post('/api/sprint', json={'end_date': '12/01'}).status_code, 400)
        self.assertEqual(self.c.post('/api/sprint', json={'end_date': '2026-02-30'}).status_code, 400)
        self.assertEqual(self.c.post('/api/sprint', json={'end_date': day(3), 'start_date': day(5)}).status_code, 400)   # starts after it ends
        sp = self.mk()
        self.assertEqual(sp['state'], 'planned')
        self.assertEqual(sp['name'], 'Sprint ' + day(3)[5:].replace('-', '/'))
        self.assertEqual(self.mk(name='Mine')['name'], 'Mine')

    def test_only_one_active_sprint(self):
        a, b = self.mk(day(3)), self.mk(day(10))
        self.assertEqual(self.c.post('/api/sprint/%s/start' % a['id']).get_json()['state'], 'active')
        r = self.c.post('/api/sprint/%s/start' % b['id'])
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.c.post('/api/sprint/%s/start' % a['id']).status_code, 400)   # already active
        self.assertEqual([s['id'] for s in self.get('/api/sprints')['sprints']], [a['id'], b['id']])

    def test_card_sprint_argument(self):
        a = self.mk()
        self.assertEqual(self.c.post('/api/card', json={'title': 'x', 'sprint': 'active'}).status_code, 400)  # none active
        self.c.post('/api/sprint/%s/start' % a['id'])
        cid = self.c.post('/api/card', json={'title': 'x', 'sprint': 'active'}).get_json()['id']
        self.assertEqual(self.sprint_of(cid), a['id'])
        self.assertEqual(self.c.put('/api/card/t1', json={'sprint': a['id']}).get_json()['sprint'], a['id'])
        self.assertNotIn('sprint', self.c.put('/api/card/t1', json={'sprint': 'backlog'}).get_json())
        self.assertEqual(self.c.put('/api/card/t1', json={'sprint': 'nope'}).status_code, 404)
        hist = self.c.get('/api/card/t1/sprint-history').get_json()['history']
        self.assertEqual([(h['from'], h['to']) for h in hist], [(None, a['id']), (a['id'], None)])

    def test_complete_carry_over(self):
        a = self.mk(day(3))
        for cid in ('t1', 'd1', 'd2'):       # joined before the start: committed, whatever the clock does between the calls
            self.c.put('/api/card/' + cid, json={'sprint': a['id']})
        self.c.post('/api/sprint/%s/start' % a['id'])
        self.c.put('/api/card/d2', json={'column': 'done'})
        r = self.c.post('/api/sprint/%s/complete' % a['id'], json={'next_end_date': day(10)})
        self.assertEqual(r.status_code, 200, r.get_json())
        j = r.get_json()
        self.assertEqual((j['committed'], j['completed'], j['unfinished']), (3, 1, 2))
        self.assertEqual(j['sprint']['state'], 'closed')
        self.assertEqual(j['sprint']['carried'], 2)
        nxt = j['next_sprint']
        self.assertEqual(nxt['state'], 'planned')
        self.assertEqual((nxt['start_date'], nxt['end_date']), (day(3), day(10)))      # the next sprint starts when this one ends
        cards = {c['id']: c for c in self.get('/api/cards?sprint=%s' % nxt['id'])['cards']}
        self.assertEqual(set(cards), {'t1', 'd1'})
        self.assertEqual(cards['d1']['column'], 'doing')               # status is kept
        self.assertEqual(self.sprint_of('d2'), a['id'])                # done card stays in the closed sprint
        # closed sprint's done cards are hidden from the board and card lists ...
        board = self.get('/api/board')
        self.assertNotIn('d2', [c['id'] for col in board['columns'] for c in col['cards']])
        self.assertNotIn('d2', [c['id'] for c in self.get('/api/cards')['cards']])
        # ... unless asked for
        self.assertIn('d2', [c['id'] for c in self.get('/api/cards?include_closed=true')['cards']])
        self.assertIn('d2', [c['id'] for c in self.get('/api/cards?sprint=%s' % a['id'])['cards']])
        self.assertEqual([s['id'] for s in self.get('/api/sprints')['sprints']], [nxt['id']])
        self.assertEqual(len(self.get('/api/sprints?include_closed=true')['sprints']), 2)
        # cards cannot be moved into the closed sprint
        self.assertEqual(self.c.put('/api/card/t2', json={'sprint': a['id']}).status_code, 400)

    def test_mid_sprint_additions(self):
        a = self.mk(day(3))
        self.c.put('/api/card/t1', json={'sprint': a['id']})            # planned before the start
        self.c.post('/api/sprint/%s/start' % a['id'])
        with db.write() as conn:                                        # pretend it started an hour ago
            conn.execute("UPDATE sprints SET started_at = '2000-01-01T00:00:00Z' WHERE id = ?", (a['id'],))
            conn.execute("UPDATE card_sprint_history SET at = '1999-12-31T00:00:00Z' WHERE card_id = 't1'")
        self.c.put('/api/card/d1', json={'sprint': a['id']})            # added after the start
        new = self.c.post('/api/card', json={'title': 'late', 'sprint': 'active'}).get_json()
        self.assertTrue(new['added_after_start'])
        cards = {c['id']: c for c in self.get('/api/cards?sprint=active')['cards']}
        self.assertNotIn('added_after_start', cards['t1'])
        self.assertTrue(cards['d1']['added_after_start'])
        board = {c['id']: c for col in self.get('/api/board')['columns'] for c in col['cards']}
        self.assertTrue(board['d1']['added_after_start'])
        self.assertNotIn('added_after_start', board['t1'])
        self.assertEqual(self.get('/api/sprints')['sprints'][0]['added'], 2)
        st = self.get('/api/stats')['by_sprint'][a['id']]
        self.assertEqual((st['committed'], st['added']), (1, 2))
        self.c.put('/api/card/d1', json={'sprint': 'backlog'})          # leaving drops the flag
        self.assertEqual(self.get('/api/sprints')['sprints'][0]['added'], 1)
        j = self.c.post('/api/sprint/%s/complete' % a['id'], json={'unfinished': 'backlog'}).get_json()
        self.assertEqual((j['committed'], j['added'], j['sprint']['added']), (1, 1, 1))

    def test_stats_by_sprint(self):
        a = self.mk(day(3))
        for cid in ('t1', 'd1'):             # joined before the start: committed, whatever the clock does between the calls
            self.c.put('/api/card/' + cid, json={'sprint': a['id']})
        self.c.post('/api/sprint/%s/start' % a['id'])
        self.c.put('/api/card/d1', json={'column': 'done'})
        st = self.get('/api/stats')
        self.assertEqual((st['by_sprint'][a['id']]['committed'], st['by_sprint'][a['id']]['completed']), (2, 1))
        self.c.post('/api/sprint/%s/complete' % a['id'], json={'unfinished': 'backlog'})
        st = self.get('/api/stats?sprint=%s' % a['id'])
        self.assertEqual(st['by_sprint'][a['id']]['committed'], 2)
        self.assertEqual(st['by_sprint'][a['id']]['carried'], 0)
        self.assertEqual([c['id'] for c in st['cards']], ['d1'])        # t1 went back to the backlog

    def test_complete_default_next_week_and_start_next(self):
        a = self.mk(day(3))
        self.c.post('/api/sprint/%s/start' % a['id'])
        self.c.put('/api/card/t1', json={'sprint': a['id']})
        j = self.c.post('/api/sprint/%s/complete' % a['id'], json={'start_next': True}).get_json()
        self.assertEqual((j['next_sprint']['start_date'], j['next_sprint']['end_date']), (day(3), day(10)))
        self.assertEqual(j['next_sprint']['state'], 'active')

    def test_complete_next_start_date_is_kept_when_started(self):
        a = self.mk(day(3))
        self.c.post('/api/sprint/%s/start' % a['id'])
        self.c.put('/api/card/t1', json={'sprint': a['id']})
        j = self.c.post('/api/sprint/%s/complete' % a['id'],
                        json={'next_end_date': day(14), 'next_start_date': day(8), 'start_next': True}).get_json()
        self.assertEqual(j['next_sprint']['start_date'], day(8))
        self.assertEqual(j['next_sprint']['end_date'], day(14))
        self.assertEqual(j['next_sprint']['state'], 'active')

    def test_planned_sprint_start_date_survives_start(self):
        a = self.c.post('/api/sprint', json={'end_date': day(14), 'start_date': day(7)}).get_json()
        self.assertEqual(a['start_date'], day(7))
        self.c.put('/api/sprint/%s' % a['id'], json={'start_date': day(8)})
        j = self.c.post('/api/sprint/%s/start' % a['id']).get_json()
        self.assertEqual(j['start_date'], day(8))

    def test_a_sprint_cannot_lose_its_start_date(self):
        a = self.mk(day(3))
        self.assertEqual(self.c.put('/api/sprint/%s' % a['id'], json={'start_date': ''}).status_code, 400)       # planned
        self.c.post('/api/sprint/%s/start' % a['id'])
        self.assertEqual(self.c.put('/api/sprint/%s' % a['id'], json={'start_date': ''}).status_code, 400)       # active
        self.assertEqual(self.get('/api/sprints')['sprints'][0]['start_date'], day(0))

    def test_start_date_defaults_to_today_or_to_the_end_of_the_active_sprint(self):
        a = self.mk(day(3))
        self.assertEqual(a['start_date'], day(0))                          # nothing active: today
        self.c.post('/api/sprint/%s/start' % a['id'])
        b = self.mk(day(10))
        self.assertEqual(b['start_date'], day(3))                          # a sprint is active: the day it ends
        self.assertEqual(self.mk(day(10), start_date=day(5))['start_date'], day(5))    # a given date is kept
        r = self.c.post('/api/sprint', json={'end_date': day(2)})          # would start on day(3), after it ends
        self.assertEqual(r.status_code, 400)
        self.assertIn('after end_date', r.get_json()['error'])
        self.assertIn('active sprint ends', r.get_json()['error'])
        self.assertEqual(self.c.post('/api/sprint', json={'end_date': day(-2)}).status_code, 400)     # today > a past end date

    def test_a_sprint_cannot_start_after_it_ends(self):
        a = self.mk(day(3))
        self.assertEqual(self.c.put('/api/sprint/%s' % a['id'], json={'start_date': day(4)}).status_code, 400)
        self.assertEqual(self.c.put('/api/sprint/%s' % a['id'], json={'end_date': day(-1)}).status_code, 400)   # ends before it starts (today)
        self.c.post('/api/sprint/%s/start' % a['id'])
        self.assertEqual(self.c.post('/api/sprint/%s/complete' % a['id'], json={'next_end_date': day(1), 'next_start_date': day(2)}).status_code, 400)
        self.assertEqual(self.get('/api/sprints')['sprints'][0]['state'], 'active')            # the refused completion changed nothing

    def test_complete_into_existing_planned_sprint(self):
        a, b = self.mk(day(3)), self.mk(day(10))
        self.c.post('/api/sprint/%s/start' % a['id'])
        self.c.put('/api/card/t1', json={'sprint': a['id']})
        j = self.c.post('/api/sprint/%s/complete' % a['id'], json={'next_sprint': b['id']}).get_json()
        self.assertEqual(j['next_sprint']['id'], b['id'])
        self.assertEqual(self.sprint_of('t1'), b['id'])
        self.assertEqual(len(self.get('/api/sprints?include_closed=true')['sprints']), 2)   # none created

    def test_complete_backlog_and_leave(self):
        for mode, expect in (('backlog', None), ('leave', 'A')):
            a = self.mk(day(3))
            self.c.post('/api/sprint/%s/start' % a['id'])
            self.c.put('/api/card/t1', json={'sprint': a['id']})
            j = self.c.post('/api/sprint/%s/complete' % a['id'], json={'unfinished': mode}).get_json()
            self.assertIsNone(j['next_sprint'])
            self.assertEqual(self.sprint_of('t1'), None if expect is None else a['id'])
            self.c.put('/api/card/t1', json={'sprint': 'backlog'})
        bad = self.mk()
        self.c.post('/api/sprint/%s/start' % bad['id'])
        r = self.c.post('/api/sprint/%s/complete' % bad['id'], json={'unfinished': 'backlog', 'start_next': True})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.c.post('/api/sprint/%s/complete' % bad['id'], json={'unfinished': 'x'}).status_code, 400)

    def test_complete_requires_active_and_overdue_marker(self):
        a = self.mk('2000-01-01', start_date='2000-01-01')
        self.assertEqual(self.c.post('/api/sprint/%s/complete' % a['id']).status_code, 400)   # still planned
        self.c.post('/api/sprint/%s/start' % a['id'], json={'start_date': '2000-01-01'})
        sp = self.get('/api/sprints')['sprints'][0]
        self.assertGreater(sp['overdue_days'], 0)
        self.assertEqual(sp['state'], 'active')                                              # no auto-close

    def test_update_and_delete(self):
        a = self.mk(day(3))
        self.c.put('/api/card/t1', json={'sprint': a['id']})
        r = self.c.put('/api/sprint/%s' % a['id'], json={'name': 'Renamed', 'end_date': day(1)})
        self.assertEqual((r.get_json()['name'], r.get_json()['end_date']), ('Renamed', day(1)))
        self.assertEqual(self.c.put('/api/sprint/%s' % a['id'], json={'start_date': day(60)}).status_code, 400)
        self.assertEqual(self.c.delete('/api/sprint/%s' % a['id']).status_code, 200)
        self.assertIsNone(self.sprint_of('t1'))
        self.assertEqual(self.c.delete('/api/sprint/%s' % a['id']).status_code, 404)

    def test_export_import_keeps_sprints(self):
        a = self.mk(day(3))
        self.c.put('/api/card/t1', json={'sprint': a['id']})
        exported = self.c.get('/api/board/export').get_json()
        import io
        r = self.c.post('/api/board/import', data={'mode': 'replace',
                        'file': (io.BytesIO(json.dumps(exported).encode()), 'kanban.json')},
                        content_type='multipart/form-data')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.sprint_of('t1'), a['id'])
        self.assertEqual([s['id'] for s in self.get('/api/sprints')['sprints']], [a['id']])


class SprintMigrationTests(Base):
    def test_weekly_done_columns_become_closed_sprints(self):
        b = board_fixture()
        b['columns'].insert(3, {'id': 'w1', 'title': 'Done 10/30', 'hidden': True, 'is_done': True,
                                'cards': [{'id': 'w1a', 'title': 'W', 'description': 'DONE 2026-10-29', 'order': 8e6}]})
        with db.write() as conn:
            db.replace_board(conn, perkan._normalize_board(b))
        with db.write() as conn:
            before = db.card_dates(conn, ['w1a'])['w1a']
            report = db.migrate_to_sprints(conn, today_str='2026-11-06')
            after = db.card_dates(conn, ['w1a'])['w1a']
        self.assertEqual(before[1], after[1])                          # completed_at untouched
        self.assertEqual(after[0], None)                               # and the move does not count as started
        self.assertEqual([x['from_column'] for x in report['closed_sprints']], ['Done 10/30'])
        self.assertIsNone(report['active_sprint'])                     # "Doing" is not an In Progress / Burn-In column
        card = self.get('/api/cards?include_closed=true&query=W')['cards'][0]
        self.assertEqual(card['column'], 'done')
        self.assertEqual(self.get('/api/sprints?include_closed=true')['sprints'][-1]['end_date'], '2026-10-30')
        self.assertNotIn('w1a', [c['id'] for col in self.get('/api/board')['columns'] for c in col['cards']])
        with db.write() as conn:
            with self.assertRaises(db.SprintError):
                db.migrate_to_sprints(conn)                            # refuses to run twice


class ProjectFieldTests(Base):
    def call(self, tool, **arguments):
        r = self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                       'params': {'name': tool, 'arguments': arguments}})
        result = r.get_json()['result']
        self.assertFalse(result['isError'], result)
        return result.get('structuredContent')

    def test_project_without_fields_shows_only_name_and_color(self):
        self.c.post('/api/project', json={'name': 'Plain', 'color': '#111111'})
        self.assertEqual(self.get('/api/projects')['projects'], [{'name': 'Plain', 'color': '#111111'}])

    def test_create_update_and_clear_fields(self):
        r = self.c.post('/api/project', json={'name': 'P', 'color': '#222222', 'repo_path': ' /src/p ',
                                              'links': [{'text': 'Docs', 'url': 'http://d'}, {'url': 'http://x'}, {'text': 'no url'}]})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.get_json()['repo_path'], '/src/p')
        self.assertEqual(r.get_json()['links'], [{'text': 'Docs', 'url': 'http://d'}, {'text': 'http://x', 'url': 'http://x'}])
        # a partial update leaves the other fields alone
        r = self.c.put('/api/project/0', json={'notes': 'run tests in a container', 'repo_url': 'https://g/p'})
        proj = r.get_json()
        self.assertEqual((proj['repo_path'], proj['repo_url'], proj['notes']), ('/src/p', 'https://g/p', 'run tests in a container'))
        self.assertEqual(len(proj['links']), 2)
        # shown by list_projects and get_board
        self.assertEqual(self.get('/api/projects')['projects'][0], proj)
        self.assertEqual(self.get('/api/board')['projects'][0], proj)
        # empty values clear
        proj = self.c.put('/api/project/0', json={'repo_path': '', 'links': []}).get_json()
        self.assertNotIn('repo_path', proj)
        self.assertNotIn('links', proj)
        self.assertEqual(proj['notes'], 'run tests in a container')

    def test_rename_and_recolor_keep_fields(self):
        self.c.post('/api/project', json={'name': 'Old', 'repo_path': '/old'})
        proj = self.c.put('/api/project/0', json={'name': 'New', 'color': '#333333'}).get_json()
        self.assertEqual((proj['name'], proj['repo_path']), ('New', '/old'))

    def test_export_import_round_trip_and_merge_never_blanks(self):
        self.c.post('/api/project', json={'name': 'P', 'repo_path': '/p', 'notes': 'n', 'links': [{'url': 'http://l'}]})
        exported = json.loads(self.c.get('/api/board/export').data)
        self.assertEqual(exported['projects'][0]['repo_path'], '/p')
        self.c.put('/api/project/0', json={'repo_path': '', 'notes': '', 'links': []})
        r = self.c.post('/api/board/import', data={'mode': 'merge', 'file': (io.BytesIO(json.dumps(exported).encode()), 'f.json')},
                        content_type='multipart/form-data')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(self.get('/api/projects')['projects'][0]['repo_path'], '/p')
        # an old export (no extras) merged over a project keeps what is there
        old = {'columns': [], 'projects': [{'name': 'P', 'color': '#444444'}]}
        self.c.post('/api/board/import', data={'mode': 'merge', 'file': (io.BytesIO(json.dumps(old).encode()), 'f.json')},
                    content_type='multipart/form-data')
        proj = self.get('/api/projects')['projects'][0]
        self.assertEqual((proj['color'], proj['repo_path'], proj['notes']), ('#444444', '/p', 'n'))
        # replace restores them from the export
        self.c.put('/api/project/0', json={'repo_path': ''})
        self.c.post('/api/board/import', data={'mode': 'replace', 'file': (io.BytesIO(json.dumps(exported).encode()), 'f.json')},
                    content_type='multipart/form-data')
        self.assertEqual(self.get('/api/projects')['projects'][0]['links'], [{'text': 'http://l', 'url': 'http://l'}])

    def test_mcp_tools_carry_the_fields(self):
        made = self.call('create_project', name='M', repo_path='/m', links=[{'text': 'T', 'url': 'http://t'}])
        self.assertEqual(made['repo_path'], '/m')
        upd = self.call('update_project', current_name='M', repo_url='https://g/m', notes='hello')
        self.assertEqual((upd['repo_path'], upd['repo_url'], upd['notes']), ('/m', 'https://g/m', 'hello'))
        listed = self.call('list_projects')['projects'][0]
        self.assertEqual(listed['links'], [{'text': 'T', 'url': 'http://t'}])
        self.assertEqual(self.call('get_board')['projects'][0]['repo_path'], '/m')
        self.assertNotIn('notes', self.call('update_project', current_name='M', notes=''))
        tools = {t['name']: t for t in self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}).get_json()['result']['tools']}
        for name in ('create_project', 'update_project'):
            self.assertTrue({'repo_path', 'repo_url', 'notes', 'links'} <= set(tools[name]['inputSchema']['properties']))

    def test_projects_are_alphabetical_and_have_no_position(self):
        for name in ('beta', 'Alpha', 'gamma', 'alpha2'):
            self.c.post('/api/project', json={'name': name, 'position': 0})      # position is ignored
        names = [p['name'] for p in self.get('/api/projects')['projects']]
        self.assertEqual(names, ['Alpha', 'alpha2', 'beta', 'gamma'])
        self.assertEqual([p['name'] for p in self.get('/api/board')['projects']], names)
        self.c.put('/api/project/1', json={'name': 'zeta', 'position': 0})       # renamed: sorts to the end
        self.assertEqual([p['name'] for p in self.get('/api/projects')['projects']], ['Alpha', 'beta', 'gamma', 'zeta'])
        self.assertEqual(self.c.delete('/api/project/0').status_code, 200)      # index = alphabetical position
        self.assertEqual([p['name'] for p in self.get('/api/projects')['projects']], ['beta', 'gamma', 'zeta'])
        with db.read() as conn:
            self.assertNotIn('position', [r['name'] for r in conn.execute('PRAGMA table_info(projects)')])
        tools = {t['name']: t for t in self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}).get_json()['result']['tools']}
        for name in ('create_project', 'update_project'):
            self.assertNotIn('position', tools[name]['inputSchema']['properties'])

    def test_v7_database_gains_the_columns(self):
        import sqlite3
        import subprocess
        d = tempfile.mkdtemp(prefix='perkan-v7-')
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        prefix = "import os; os.environ['PERKAN_DATA_DIR']=%r; import sys; sys.path.insert(0,%r); import app, db, json\n" % (d, root)
        subprocess.run([sys.executable, '-c', prefix + "app.app.test_client().post('/api/project', json={'name': 'Old'})"], check=True)
        conn = sqlite3.connect(os.path.join(d, 'perkan.db'))
        for col in ('repo_path', 'repo_url', 'notes', 'links'):
            conn.execute('ALTER TABLE projects DROP COLUMN %s' % col)
        conn.execute('ALTER TABLE projects ADD COLUMN position INTEGER NOT NULL DEFAULT 0')   # what v7 had
        conn.execute('ALTER TABLE columns DROP COLUMN stacked')                   # added in v10
        conn.execute('ALTER TABLE columns DROP COLUMN counts_as_work')            # added in v12
        conn.execute('PRAGMA user_version = 7')
        conn.commit()
        conn.close()
        out = subprocess.run([sys.executable, '-c', prefix + "c=app.app.test_client()\n"
                              "c.put('/api/project/0', json={'repo_path': '/after'})\n"
                              "print(json.dumps(c.get('/api/projects').get_json()['projects']))\n"
                              "print(db._connect().execute('PRAGMA user_version').fetchone()[0])"],
                             capture_output=True, text=True, check=True).stdout.split('\n')
        self.assertEqual(json.loads(out[0])[0]['repo_path'], '/after')
        self.assertEqual(out[1], str(db.SCHEMA_VERSION))


class BacklogAddCardTests(Base):
    """The sprints page adds backlog cards at the top or bottom: sprint='backlog' plus, for the top,
    an explicit order just below the first backlog card."""
    def backlog_ids(self):
        return [c['id'] for c in self.get('/api/cards?sprint=backlog')['cards']]

    def test_new_card_goes_to_top_or_bottom_of_backlog(self):
        before = self.backlog_ids()
        first = self.get('/api/cards?sprint=backlog')['cards'][0]['order']
        top = self.post(title='top', column='todo', sprint='backlog', order=first - 1, project='P', assignee='sam')
        bottom = self.post(title='bottom', column='todo', sprint='backlog')
        self.assertEqual(self.backlog_ids(), [top['id']] + before + [bottom['id']])
        self.assertEqual((top['project'], top['assignee']), ('P', 'sam'))
        self.assertIsNone(top.get('sprint'))
        self.assert_invariants()


class StackedColumnTests(Base):
    def call(self, tool, **arguments):
        r = self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                       'params': {'name': tool, 'arguments': arguments}})
        result = r.get_json()['result']
        self.assertFalse(result['isError'], result)
        return result.get('structuredContent')

    def stacked(self, url='/api/columns'):
        return {c['id']: c['stacked'] for c in self.get(url)['columns']}

    def test_default_off_set_and_clear_without_moving_cards(self):
        self.assertEqual(set(self.stacked().values()), {False})
        before = self.global_ids()
        r = self.c.put('/api/column/doing', json={'stacked': True})
        self.assertTrue(r.get_json()['stacked'])
        self.assertTrue(self.stacked()['doing'])
        self.assertTrue(next(c for c in self.get('/api/board')['columns'] if c['id'] == 'doing')['stacked'])
        self.c.put('/api/column/doing', json={'stacked': 'false'})     # clients send string booleans
        self.assertFalse(self.stacked()['doing'])
        self.assertEqual(self.global_ids(), before)
        self.assertEqual(self.ids('doing'), ['d1', 'd2'])

    def test_create_with_the_setting_and_through_mcp(self):
        r = self.c.post('/api/column', json={'title': 'Parked', 'stacked': True})
        self.assertTrue(r.get_json()['stacked'])
        self.assertTrue(self.stacked()['parked'])
        made = self.call('create_column', title='Waiting', stacked='true')
        self.assertEqual(self.call('list_columns')['columns'][-1]['stacked'], True)
        self.call('update_column', id=made['id'], stacked=False)
        self.assertFalse(self.stacked()[made['id']])
        tools = {t['name']: t for t in self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}).get_json()['result']['tools']}
        for name in ('create_column', 'update_column'):
            self.assertIn('stacked', tools[name]['inputSchema']['properties'])

    def test_setting_survives_export_import_and_hidden_columns_keep_it(self):
        self.c.put('/api/column/doing', json={'stacked': True})
        self.c.put('/api/column/archive', json={'stacked': True})
        exported = json.loads(self.c.get('/api/board/export').data)
        self.c.put('/api/column/doing', json={'stacked': False})
        r = self.c.post('/api/board/import', data={'mode': 'replace', 'file': (io.BytesIO(json.dumps(exported).encode()), 'f.json')},
                        content_type='multipart/form-data')
        self.assertEqual(r.status_code, 200, r.data)
        got = self.stacked('/api/columns?include_hidden=true')
        self.assertTrue(got['doing'] and got['archive'] and not got['todo'])

    def test_v9_database_gains_the_column(self):
        import sqlite3
        import subprocess
        d = tempfile.mkdtemp(prefix='perkan-v9-')
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        prefix = "import os; os.environ['PERKAN_DATA_DIR']=%r; import sys; sys.path.insert(0,%r); import app, db, json\n" % (d, root)
        subprocess.run([sys.executable, '-c', prefix + "pass"], check=True)
        conn = sqlite3.connect(os.path.join(d, 'perkan.db'))
        conn.execute('ALTER TABLE columns DROP COLUMN stacked')
        conn.execute('ALTER TABLE columns DROP COLUMN counts_as_work')
        conn.execute('PRAGMA user_version = 9')
        conn.commit()
        conn.close()
        out = subprocess.run([sys.executable, '-c', prefix + "c=app.app.test_client()\n"
                              "c.put('/api/column/inprogress', json={'stacked': True})\n"
                              "print(json.dumps({x['id']: x['stacked'] for x in c.get('/api/columns').get_json()['columns']}))\n"
                              "print(db._connect().execute('PRAGMA user_version').fetchone()[0])"],
                             capture_output=True, text=True, check=True).stdout.split('\n')
        self.assertEqual(json.loads(out[0]), {'todo': False, 'inprogress': True, 'blocked': False, 'done': False})
        self.assertEqual(out[1], str(db.SCHEMA_VERSION))

    def test_v10_database_renames_the_column(self):
        import sqlite3
        import subprocess
        d = tempfile.mkdtemp(prefix='perkan-v10-')
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        prefix = "import os; os.environ['PERKAN_DATA_DIR']=%r; import sys; sys.path.insert(0,%r); import app, db, json\n" % (d, root)
        subprocess.run([sys.executable, '-c', prefix + "app.app.test_client().put('/api/column/inprogress', json={'stacked': True})"], check=True)
        conn = sqlite3.connect(os.path.join(d, 'perkan.db'))
        conn.execute('ALTER TABLE columns RENAME COLUMN stacked TO stack_with_previous')    # what v10 called it
        conn.execute('ALTER TABLE columns DROP COLUMN counts_as_work')
        conn.execute('PRAGMA user_version = 10')
        conn.commit()
        conn.close()
        out = subprocess.run([sys.executable, '-c', prefix + "c=app.app.test_client()\n"
                              "print(json.dumps({x['id']: x['stacked'] for x in c.get('/api/columns').get_json()['columns']}))\n"
                              "print(db._connect().execute('PRAGMA user_version').fetchone()[0])"],
                             capture_output=True, text=True, check=True).stdout.split('\n')
        self.assertEqual(json.loads(out[0]), {'todo': False, 'inprogress': True, 'blocked': False, 'done': False})   # kept
        self.assertEqual(out[1], str(db.SCHEMA_VERSION))

    def groups(self, url='/api/columns'):
        return {c['id']: c['stack_group'] for c in self.get(url)['columns']}

    def test_stack_group_defaults_to_1_and_is_set_through_api_and_mcp(self):
        self.assertEqual(set(self.groups().values()), {1})
        r = self.c.put('/api/column/doing', json={'stack_group': '2'})            # clients send strings
        self.assertEqual(r.get_json()['stack_group'], 2)
        self.assertEqual(self.groups()['doing'], 2)
        self.assertEqual(next(c for c in self.get('/api/board')['columns'] if c['id'] == 'doing')['stack_group'], 2)
        self.c.put('/api/column/doing', json={'stack_group': 0})                  # not a valid group: ignored
        self.c.put('/api/column/doing', json={'stack_group': 'x'})
        self.assertEqual(self.groups()['doing'], 2)
        made = self.call('create_column', title='Other', stacked=True, stack_group=3)
        self.assertEqual(made['stack_group'], 3)
        self.call('update_column', id=made['id'], stack_group=4)
        self.assertEqual(self.groups()[made['id']], 4)
        self.assertEqual(self.call('list_columns')['columns'][-1]['stack_group'], 4)
        tools = {t['name']: t for t in self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}).get_json()['result']['tools']}
        for name in ('create_column', 'update_column'):
            self.assertIn('stack_group', tools[name]['inputSchema']['properties'])

    def test_stack_group_survives_export_import(self):
        self.c.put('/api/column/doing', json={'stacked': True, 'stack_group': 2})
        exported = json.loads(self.c.get('/api/board/export').data)
        self.c.put('/api/column/doing', json={'stack_group': 1})
        r = self.c.post('/api/board/import', data={'mode': 'replace', 'file': (io.BytesIO(json.dumps(exported).encode()), 'f.json')},
                        content_type='multipart/form-data')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(self.groups()['doing'], 2)

    def test_v16_database_gains_stack_group_and_keeps_existing_stacks(self):
        import sqlite3
        import subprocess
        d = tempfile.mkdtemp(prefix='perkan-v16-')
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        prefix = "import os; os.environ['PERKAN_DATA_DIR']=%r; import sys; sys.path.insert(0,%r); import app, db, json\n" % (d, root)
        subprocess.run([sys.executable, '-c', prefix + "app.app.test_client().put('/api/column/inprogress', json={'stacked': True})"], check=True)
        conn = sqlite3.connect(os.path.join(d, 'perkan.db'))
        conn.execute('ALTER TABLE columns DROP COLUMN stack_group')                # added in v17
        conn.execute('PRAGMA user_version = 16')
        conn.commit()
        conn.close()
        out = subprocess.run([sys.executable, '-c', prefix + "c=app.app.test_client()\n"
                              "print(json.dumps({x['id']: [x['stacked'], x['stack_group']] for x in c.get('/api/columns').get_json()['columns']}))\n"
                              "print(db._connect().execute('PRAGMA user_version').fetchone()[0])"],
                             capture_output=True, text=True, check=True).stdout.split('\n')
        self.assertEqual(json.loads(out[0])['inprogress'], [True, 1])             # still stacked, in the one old group
        self.assertEqual(out[1], str(db.SCHEMA_VERSION))

    def test_board_and_settings_pages_wire_the_stack(self):
        js = self.c.get('/static/app.js').data
        self.assertIn(b'column-stack', js)
        self.assertIn(b'stacked', js)
        self.assertIn(b'lastStacked', js)               # neighbouring stacked columns share a slot
        self.assertIn(b'lastGroup', js)                 # ... but only within the same stack group
        self.assertIn(b'.column-stack', self.c.get('/static/style.css').data)
        self.assertIn(b'col-stack', self.c.get('/static/settings.js').data)
        self.assertIn(b'col-stack-group', self.c.get('/static/settings.js').data)


class BurnupTests(Base):
    """Cumulative minutes spent per day, checked against a hand calculation (times are UTC; PERKAN_TZ is unset).

    Sprint S: 2026-11-02 .. 2026-11-06, "now" = 2026-11-04 12:00. Only the column 'doing' counts as work.
      A  in S from 11-01. doing 11-02 09:00-12:00 (180), back in doing 11-03 10:00 until now (1560)  -> 1740
      B  in S, sits in 'archive' (waiting, not work) since 11-02 09:00                                -> 0
      C  carried over: in doing since 11-02 20:00, joined S 11-03 08:00 -> counted from 08:00 (1680)  -> 1680
      D  only a backfill history row                                                                  -> unknown
      E  in S, no sprint history at all; doing 11-02 12:00-18:00, then done                           -> 360, flagged
      F  in S 11-02 00:00 to 11-03 00:00 (then moved to another sprint), doing since 11-02 12:00      -> 720 (12h)
    Cumulative at the end of 11-02 (11-03 00:00): A 180, C 0, E 360, F 720            -> 1260
    Cumulative at the end of 11-03 (11-04 00:00): A 1020, C 960, E 360, F 720          -> 3060
    Now (11-04 12:00):                            A 1740, C 1680, E 360, F 720         -> 4500
    """
    NOW = datetime.datetime(2026, 11, 4, 12, 0, tzinfo=datetime.timezone.utc)

    def make(self, title):
        return self.post(title=title, column='todo')['id']

    def history(self, cid, rows):
        """rows: [(column, 'YYYY-MM-DD HH:MM', source)] replaces the card's column history."""
        with db.write() as conn:
            conn.execute('DELETE FROM card_history WHERE card_id = ?', (cid,))
            prev = None
            for col, at, source in rows:
                conn.execute('INSERT INTO card_history (card_id, from_column, to_column, at, source) VALUES (?,?,?,?,?)',
                             (cid, prev, col, at.replace(' ', 'T') + ':00Z', source))
                prev = col

    def in_sprint(self, cid, sid, entered=None, left=None, other=None):
        with db.write() as conn:
            conn.execute('DELETE FROM card_sprint_history WHERE card_id = ?', (cid,))
            if entered:
                conn.execute('INSERT INTO card_sprint_history (card_id, from_sprint, to_sprint, at, source) VALUES (?,?,?,?,?)',
                             (cid, None, sid, entered.replace(' ', 'T') + ':00Z', 'api'))
            if left:
                conn.execute('INSERT INTO card_sprint_history (card_id, from_sprint, to_sprint, at, source) VALUES (?,?,?,?,?)',
                             (cid, sid, other, left.replace(' ', 'T') + ':00Z', 'api'))
            conn.execute('UPDATE cards SET sprint_id = ? WHERE id = ?', (other if left else sid, cid))

    def setUp(self):
        super().setUp()
        self.c.put('/api/column/doing', json={'counts_as_work': True})
        with db.write() as conn:
            self.sid = db.create_sprint(conn, '2026-11-06', name='S', start_date='2026-11-02')
            db.start_sprint(conn, self.sid, start_date='2026-11-02')
            self.other = db.create_sprint(conn, '2026-11-13', name='Next')
        ids = {n: self.make(n) for n in 'ABCDEF'}
        self.ids = ids
        P = 'api'
        self.history(ids['A'], [('todo', '2026-11-01 08:00', P), ('doing', '2026-11-02 09:00', P),
                                ('todo', '2026-11-02 12:00', P), ('doing', '2026-11-03 10:00', P)])
        self.in_sprint(ids['A'], self.sid, entered='2026-11-01 08:00')
        self.history(ids['B'], [('todo', '2026-11-01 08:00', P), ('archive', '2026-11-02 09:00', P)])
        self.in_sprint(ids['B'], self.sid, entered='2026-11-01 08:00')
        self.history(ids['C'], [('todo', '2026-11-01 08:00', P), ('doing', '2026-11-02 20:00', P)])
        self.in_sprint(ids['C'], self.sid, entered='2026-11-03 08:00')
        self.history(ids['D'], [('done', '2026-10-30 00:00', 'backfill')])
        self.in_sprint(ids['D'], self.sid, entered='2026-11-01 08:00')
        self.history(ids['E'], [('todo', '2026-11-01 08:00', P), ('doing', '2026-11-02 12:00', P), ('done', '2026-11-02 18:00', P)])
        self.in_sprint(ids['E'], self.sid)                      # no sprint history row at all
        with db.write() as conn:
            conn.execute('UPDATE cards SET sprint_id = ? WHERE id = ?', (self.sid, ids['E']))
        self.history(ids['F'], [('todo', '2026-11-01 08:00', P), ('doing', '2026-11-02 12:00', P)])
        self.in_sprint(ids['F'], self.sid, entered='2026-11-02 00:00', left='2026-11-03 00:00', other=self.other)

    def burnup(self):
        with db.read() as conn:
            return db.sprint_burnup(conn, self.sid, now=self.NOW)

    def test_points_match_the_hand_calculation(self):
        out = self.burnup()
        self.assertEqual(out['days'], ['2026-11-02', '2026-11-03', '2026-11-04', '2026-11-05', '2026-11-06'])
        self.assertEqual([(p['kind'], p['minutes']) for p in out['points']],
                         [('start', 0), ('day_end', 180 + 360 + 720),
                          ('day_end', (180 + 840) + 960 + 360 + 720),
                          ('now', 1740 + 1680 + 360 + 720)])
        self.assertEqual(out['points'][-1]['at'], '2026-11-04T12:00:00Z')      # future days are not plotted
        self.assertEqual(out['total_minutes'], 4500)
        self.assertEqual([w['id'] for w in out['work_columns']], ['doing'])

    def test_minutes_are_split_by_project(self):
        with db.write() as conn:
            conn.execute("INSERT OR REPLACE INTO projects (name, color) VALUES ('Alpha', '#112233')")
            conn.execute("UPDATE cards SET project = 'Alpha' WHERE id = ?", (self.ids['A'],))
        out = self.burnup()
        mins = {c['id']: c['minutes'] for c in out['cards']}
        self.assertTrue(all('project' in c for c in out['cards']))
        rows = {r['project']: r for r in out['by_project']}
        self.assertEqual(rows['Alpha']['minutes'], mins[self.ids['A']])
        self.assertEqual(rows['Alpha']['color'], '#112233')
        self.assertEqual(sum(r['minutes'] for r in out['by_project']), sum(mins.values()))
        self.assertEqual(out['by_project'][0]['minutes'], max(r['minutes'] for r in out['by_project']))   # biggest first

    def test_by_project_is_empty_for_a_sprint_with_no_time_yet(self):
        with db.write() as conn:
            sid = db.create_sprint(conn, day(14), name='Later', start_date=day(7))
        with db.read() as conn:
            self.assertEqual(db.sprint_burnup(conn, sid, now=self.NOW)['by_project'], [])

    def test_hourly_points_match_the_hand_calculation(self):
        with db.read() as conn:
            out = db.sprint_burnup(conn, self.sid, now=self.NOW, step='hour')
        pts = out['points']
        self.assertEqual(out['step'], 'hour')
        self.assertEqual(len(pts), 1 + 59 + 1)          # origin, 11-02 01:00 .. 11-04 11:00, and now
        by_at = {p['at']: p for p in pts}
        self.assertEqual(pts[0]['minutes'], 0)
        self.assertEqual(by_at['2026-11-02T08:00:00Z']['minutes'], 0)
        self.assertEqual(by_at['2026-11-02T12:00:00Z']['minutes'], 180)                   # A's first stay, ended 12:00
        self.assertEqual(by_at['2026-11-02T18:00:00Z']['minutes'], 180 + 360 + 360)       # + E 12-18, F 12-18
        self.assertEqual(by_at['2026-11-03T00:00:00Z']['minutes'], 1260)                  # = the daily point
        self.assertEqual(by_at['2026-11-03T09:00:00Z']['minutes'], 1260 + 60)             # C joins at 08:00: one hour
        self.assertEqual(by_at['2026-11-04T00:00:00Z']['minutes'], 3060)                  # = the daily point
        self.assertEqual((pts[-1]['kind'], pts[-1]['minutes']), ('now', 4500))
        mins = [p['minutes'] for p in pts]
        self.assertEqual(mins, sorted(mins))                                              # cumulative: never falls
        self.assertEqual(pts[1]['local'], '2026-11-02T01:00')
        self.assertEqual(out['tz'], 'UTC')
        self.assertEqual(out['day_edges'][0], '2026-11-02T00:00:00Z')
        self.assertEqual(len(out['day_edges']), 6)

    def test_hourly_points_follow_the_local_time_zone(self):
        os.environ['PERKAN_TZ'] = 'America/Denver'
        try:
            with db.read() as conn:
                out = db.sprint_burnup(conn, self.sid, now=self.NOW, step='hour')
        finally:
            del os.environ['PERKAN_TZ']
        self.assertEqual(out['tz'], 'America/Denver')
        self.assertEqual(out['points'][0]['at'], '2026-11-02T07:00:00Z')      # 11-02 00:00 local (MST, UTC-7: DST ended 11-01)
        self.assertEqual(out['points'][0]['local'], '2026-11-02T00:00')

    def test_per_card_minutes_unknown_cards_and_flags(self):
        out = self.burnup()
        mins = {c['title']: c['minutes'] for c in out['cards']}
        self.assertEqual(mins, {'A': 1740, 'C': 1680, 'E': 360, 'F': 720, 'B': 0})   # waiting time is not work
        self.assertEqual([c['title'] for c in out['cards']][:2], ['A', 'C'])           # biggest first
        self.assertEqual([u['title'] for u in out['unknown']], ['D'])                  # unknown, never 0
        e = next(c for c in out['cards'] if c['title'] == 'E')
        self.assertIn('no sprint history', e['note'])

    def test_minutes_split_into_planned_and_added_mid_sprint(self):
        # the sprint was started at the start of 11-02: only C came in after that (11-03 08:00)
        with db.write() as conn:
            conn.execute("UPDATE sprints SET started_at = '2026-11-02T00:00:00Z' WHERE id = ?", (self.sid,))
        out = self.burnup()
        self.assertEqual(out['total_minutes'], 4500)
        self.assertEqual((out['planned_minutes'], out['added_minutes']), (4500 - 1680, 1680))
        self.assertEqual([(p['planned_minutes'], p['added_minutes']) for p in out['points']],
                         [(0, 0), (1260, 0), (3060 - 960, 960), (4500 - 1680, 1680)])
        self.assertEqual({c['title']: c['added'] for c in out['cards']},
                         {'A': False, 'C': True, 'E': False, 'F': False, 'B': False})   # entered at started_at is planned
        self.assertEqual(out['additions'], [{'id': self.ids['C'], 'title': 'C', 'at': '2026-11-03T08:00:00Z'}])
        for kw in ({'step': 'day'}, {'step': 'hour'}, {'step': 'hour', 'hide_non_working': True}):
            with db.read() as conn:
                out = db.sprint_burnup(conn, self.sid, now=self.NOW, **kw)
            for p in out['points']:                                   # the two series always add up to the total line
                self.assertEqual(p['planned_minutes'] + p['added_minutes'], p['minutes'], kw)
            self.assertEqual(out['planned_minutes'] + out['added_minutes'], out['total_minutes'])
            self.assertEqual(out['added_minutes'], 1680)
            added = [p['added_minutes'] for p in out['points']]
            self.assertEqual(added, sorted(added))                    # cumulative: never falls
        api = self.get(f'/api/sprint/{self.sid}/burnup')          # the route uses the real clock, so only the shape is fixed
        self.assertEqual(api['planned_minutes'] + api['added_minutes'], api['total_minutes'])
        self.assertEqual([a['title'] for a in api['additions']], ['C'])

    def test_a_sprint_with_no_additions_is_all_planned(self):
        with db.write() as conn:
            conn.execute("UPDATE sprints SET started_at = '2026-11-03T09:00:00Z' WHERE id = ?", (self.sid,))   # after every entry
        out = self.burnup()
        self.assertEqual((out['planned_minutes'], out['added_minutes'], out['additions']), (out['total_minutes'], 0, []))
        self.assertGreater(out['total_minutes'], 0)
        self.assertTrue(all(p['added_minutes'] == 0 for p in out['points']))
        with db.write() as conn:
            conn.execute("UPDATE sprints SET started_at = NULL WHERE id = ?", (self.sid,))
        self.assertEqual(self.burnup()['added_minutes'], 0)        # no start moment: nothing can be "after" it

    def test_summary_for_the_header_thumbnail(self):
        full = self.burnup()
        with db.read() as conn:
            out = db.sprint_burnup_summary(conn, now=self.NOW)
        self.assertEqual(out['sprint'], {'id': self.sid, 'name': 'S', 'start_date': '2026-11-02', 'end_date': '2026-11-06'})
        self.assertEqual([m for _, m in out['points']], [p['minutes'] for p in full['points']])
        self.assertEqual([a for a, _ in out['points']], [p['at'] for p in full['points']])
        self.assertEqual(out['total_minutes'], 4500)
        self.assertEqual((out['day_minutes'], out['total_days']), (1440, round(4500 / 1440, 2)))   # no working week set: 24 h days, a float
        self.assertEqual(len(out['bands']), len(full['bands']))
        self.assertNotIn('cards', out)                                       # nothing per card: that is what makes it light

    def test_summary_days_are_working_days(self):
        week = [{'on': i < 5, 'start': '08:00', 'end': '16:30'} for i in range(7)]     # 8.5 h days, weekend off
        self.assertEqual(self.c.put('/api/settings/calendar', json={'week': week}).status_code, 200)
        with db.read() as conn:
            out = db.sprint_burnup_summary(conn, now=self.NOW)
        self.assertEqual(out['day_minutes'], 510)
        self.assertEqual(out['total_days'], round(out['total_minutes'] / 510, 2))
        self.assertGreater(out['total_days'], round(out['total_minutes'] / 1440, 2))

    def test_summary_days_can_use_an_hours_per_day_override(self):
        cal = self.c.put('/api/settings/calendar', json={'day_hours': '8'}).get_json()
        self.assertEqual(cal['day_hours'], 8.0)
        with db.read() as conn:
            out = db.sprint_burnup_summary(conn, now=self.NOW)
        self.assertEqual((out['day_minutes'], out['total_days']), (480, round(4500 / 480, 2)))
        self.assertEqual(self.c.put('/api/settings/calendar', json={'hide_non_working': True}).get_json()['day_hours'], 8.0)   # kept when not sent
        self.c.put('/api/settings/calendar', json={'hide_non_working': False})
        self.assertIsNone(self.c.put('/api/settings/calendar', json={'day_hours': ''}).get_json()['day_hours'])       # empty: back to the calculation
        with db.read() as conn:
            self.assertEqual(db.sprint_burnup_summary(conn, now=self.NOW)['day_minutes'], 1440)
        for bad in ('abc', 0, -1, 25, True):
            self.assertEqual(self.c.put('/api/settings/calendar', json={'day_hours': bad}).status_code, 400, bad)

    def test_summary_without_an_active_sprint_is_not_an_error(self):
        with db.write() as conn:
            conn.execute("UPDATE sprints SET state = 'closed', closed_at = '2026-11-05T00:00:00Z' WHERE id = ?", (self.sid,))
        out = self.get('/api/sprint/active/burnup/summary')
        self.assertEqual((out['sprint'], out['points'], out['total_minutes'], out['total_days']), (None, [], 0, 0.0))

    def test_summary_route_shape(self):
        out = self.get('/api/sprint/active/burnup/summary')
        self.assertEqual(out['sprint']['id'], self.sid)
        self.assertEqual(out['total_days'], round(out['total_minutes'] / out['day_minutes'], 2))

    def test_no_work_column_says_so(self):
        self.c.put('/api/column/doing', json={'counts_as_work': False})
        out = self.burnup()
        self.assertEqual(out['total_minutes'], 0)
        self.assertTrue(any('Counts as work' in n for n in out['notes']))

    def test_closed_sprint_stops_at_its_close_and_window_end(self):
        with db.write() as conn:
            conn.execute("UPDATE sprints SET state = 'closed', closed_at = '2026-11-03T12:00:00Z' WHERE id = ?", (self.sid,))
        with db.read() as conn:
            out = db.sprint_burnup(conn, self.sid, now=self.NOW)
        self.assertEqual(out['points'][-1]['kind'], 'closed')
        self.assertEqual(out['points'][-1]['at'], '2026-11-03T12:00:00Z')
        # A: 180 + 2h (10:00-12:00 on 11-03), C: 4h (08:00-12:00), E 360, F 720
        self.assertEqual(out['total_minutes'], 180 + 120 + 240 + 360 + 720)

    def test_time_zone_moves_the_day_boundaries(self):
        os.environ['PERKAN_TZ'] = 'America/Denver'          # UTC-7 in November: days end at 07:00 UTC
        try:
            out = self.burnup()
        finally:
            del os.environ['PERKAN_TZ']
        self.assertEqual(out['points'][1]['at'], '2026-11-03T07:00:00Z')

    def test_api_page_and_links(self):
        out = self.get(f'/api/sprint/{self.sid}/burnup')
        self.assertEqual(out['sprint']['name'], 'S')
        self.assertEqual(self.get('/api/sprint/active/burnup')['sprint']['id'], self.sid)
        self.assertEqual(self.c.get('/api/sprint/nope/burnup').status_code, 404)
        self.assertEqual(self.c.get(f'/api/sprint/{self.sid}/burnup?step=week').status_code, 400)
        self.assertEqual(self.get(f'/api/sprint/{self.sid}/burnup?step=hour')['step'], 'hour')
        with db.write() as conn:
            conn.execute("UPDATE sprints SET state = 'closed' WHERE id = ?", (self.sid,))
        r = self.c.get('/api/sprint/active/burnup')
        self.assertEqual(r.status_code, 404)
        self.assertIn('no active sprint', r.get_json()['error'])
        page = self.c.get('/burnup')
        self.assertEqual(page.status_code, 200)
        for needle in (b'id="buChart"', b'burnup.js', b'burnup.css', b'<select id="buTitle"', b'id="buSteps"', b'id="buLegend"', b'id="buSplit"'):
            self.assertIn(needle, page.data)
        for url in ('/', '/sprints', '/settings', '/burnup'):
            self.assertIn(b'href="/burnup"' if url != '/burnup' else b'Burn-up', self.c.get(url).data, url)
        self.assertIn(b'/api/sprint/', self.c.get('/static/burnup.js').data)


class WorkingCalendarTests(Base):
    """The working calendar (days, hours, holidays) and the burn-up with non-working time hidden (times are UTC).

    Sprint S runs Thu 2026-11-05 to Tue 2026-11-10 (so it holds a weekend); now is Tue 11-10 12:00.
    One card sat in a work column from Fri 11-06 20:00 to Mon 11-09 08:00:
      Fri 4 h + Sat 24 h + Sun 24 h + Mon 8 h = 240 + 1440 + 1440 + 480 = 3600 minutes, with or without hiding.
    """
    NOW = datetime.datetime(2026, 11, 10, 12, 0, tzinfo=datetime.timezone.utc)

    def setUp(self):
        super().setUp()
        self.c.put('/api/column/doing', json={'counts_as_work': True})
        with db.write() as conn:
            self.sid = db.create_sprint(conn, '2026-11-10', name='S', start_date='2026-11-05')
            db.start_sprint(conn, self.sid, start_date='2026-11-05')
        cid = self.post(title='X', column='todo')['id']
        with db.write() as conn:
            conn.execute('DELETE FROM card_history WHERE card_id = ?', (cid,))
            prev = None
            for col, at in (('todo', '2026-11-01T08:00:00Z'), ('doing', '2026-11-06T20:00:00Z'), ('todo', '2026-11-09T08:00:00Z')):
                conn.execute('INSERT INTO card_history (card_id, from_column, to_column, at, source) VALUES (?,?,?,?,?)',
                             (cid, prev, col, at, 'api'))
                prev = col
            conn.execute('DELETE FROM card_sprint_history WHERE card_id = ?', (cid,))
            conn.execute('INSERT INTO card_sprint_history (card_id, from_sprint, to_sprint, at, source) VALUES (?,?,?,?,?)',
                         (cid, None, self.sid, '2026-11-05T00:00:00Z', 'api'))
            conn.execute('UPDATE cards SET sprint_id = ? WHERE id = ?', (self.sid, cid))

    def burnup(self, **kw):
        with db.read() as conn:
            return db.sprint_burnup(conn, self.sid, now=self.NOW, **kw)

    def save_week(self, **hours):
        """Mon-Fri on with the given 'start'/'end' (default all day), Sat/Sun off."""
        week = [{'day': d, 'on': i < 5, 'start': hours.get('start', '00:00'), 'end': hours.get('end', '24:00')}
                for i, d in enumerate(db.WEEKDAYS)]
        r = self.c.put('/api/settings/calendar', json={'week': week})
        self.assertEqual(r.status_code, 200, r.data)

    # settings
    def test_defaults_change_nothing(self):
        cal = self.get('/api/settings/calendar')
        self.assertEqual([(d['day'], d['on'], d['start'], d['end']) for d in cal['week']],
                         [(d, i < 5, '00:00', '24:00') for i, d in enumerate(db.WEEKDAYS)])
        self.assertFalse(cal['hide_non_working'])
        self.assertEqual(cal['holidays'], [])
        out = self.burnup()
        self.assertEqual(out['days'], ['2026-11-0%d' % d if d < 10 else '2026-11-%d' % d for d in range(5, 11)])
        self.assertEqual(out['hidden_days'], 0)
        self.assertEqual(out['total_minutes'], 3600)

    def test_calendar_is_saved_and_validated(self):
        self.save_week(start='08:30', end='17:00')
        self.c.put('/api/settings/calendar', json={'hide_non_working': 'true'})       # string booleans from clients
        cal = self.get('/api/settings/calendar')
        self.assertTrue(cal['hide_non_working'])
        self.assertEqual((cal['week'][0]['start'], cal['week'][0]['end'], cal['week'][5]['on']), ('08:30', '17:00', False))
        for bad in ([], [{}] * 6, [dict(d, start='9am') for d in cal['week']], [dict(d, end='25:00') for d in cal['week']],
                    [dict(d, start='17:00', end='08:00') for d in cal['week']]):
            self.assertEqual(self.c.put('/api/settings/calendar', json={'week': bad}).status_code, 400, bad)
        self.assertEqual(self.get('/api/settings/calendar')['week'][0]['start'], '08:30')   # a bad save changes nothing

    def test_holidays_add_import_and_remove(self):
        r = self.c.post('/api/settings/holidays', json={'dates': ['2026-12-25'], 'label': 'Christmas'})
        self.assertEqual(r.status_code, 201)
        text = '# 2026\n\n2026-11-26 Thanksgiving\n2027-01-01,"New Year"\n2026-12-25\n'
        r = self.c.post('/api/settings/holidays', json={'text': text})
        self.assertEqual((r.status_code, r.get_json()['added']), (201, 3))
        got = {h['date']: h['label'] for h in self.get('/api/settings/calendar')['holidays']}
        self.assertEqual(got, {'2026-11-26': 'Thanksgiving', '2026-12-25': '', '2027-01-01': 'New Year'})
        self.assertEqual(list(got), sorted(got))
        self.assertEqual(self.c.delete('/api/settings/holidays/2026-11-26').status_code, 200)
        self.assertEqual(self.c.delete('/api/settings/holidays/2026-11-26').status_code, 404)
        self.assertEqual(len(self.get('/api/settings/calendar')['holidays']), 2)

    # MCP tools for the same settings
    def mcp(self, name, **arguments):
        r = self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                       'params': {'name': name, 'arguments': arguments}})
        return r.get_json()['result']

    def test_mcp_reads_the_working_calendar(self):
        out = self.mcp('get_working_time')
        self.assertFalse(out['isError'], out)
        cal = out['structuredContent']
        self.assertEqual(set(cal), {'week', 'hide_non_working', 'day_hours', 'holidays'})
        self.assertEqual((len(cal['week']), cal['hide_non_working'], cal['day_hours'], cal['holidays']), (7, False, None, []))

    def test_mcp_updates_only_what_it_sends(self):
        week = [{'on': i < 5, 'start': '08:00', 'end': '16:30'} for i in range(7)]
        cal = self.mcp('update_working_time', week=week, day_hours=8)['structuredContent']
        self.assertEqual((cal['week'][0]['start'], cal['week'][5]['on'], cal['day_hours'], cal['hide_non_working']), ('08:00', False, 8.0, False))
        cal = self.mcp('update_working_time', hide_non_working='true')['structuredContent']       # string booleans from clients
        self.assertTrue(cal['hide_non_working'])
        self.assertEqual((cal['week'][0]['end'], cal['day_hours']), ('16:30', 8.0))               # the rest is kept
        for clear in (None, ''):
            self.mcp('update_working_time', day_hours=7.5)
            self.assertIsNone(self.mcp('update_working_time', day_hours=clear)['structuredContent']['day_hours'], clear)
        self.assertEqual(self.get('/api/settings/calendar')['week'][0]['start'], '08:00')

    def test_mcp_passes_validation_errors_through(self):
        before = self.get('/api/settings/calendar')
        for args in ({'day_hours': 0}, {'day_hours': 25}, {'day_hours': 'lots'}, {'week': []}, {}):
            out = self.mcp('update_working_time', **args)
            self.assertTrue(out['isError'], args)
        self.assertIn('day_hours', json.dumps(self.mcp('update_working_time', day_hours=25)['content']))
        self.assertEqual(self.get('/api/settings/calendar'), before)

    def test_mcp_adds_and_removes_holidays(self):
        out = self.mcp('add_holidays', dates=['2026-12-25'], label='Christmas')['structuredContent']
        self.assertEqual(out['holidays'], [{'date': '2026-12-25', 'label': 'Christmas'}])
        out = self.mcp('add_holidays', start='2026-11-23', end='2026-11-25', label='Break')['structuredContent']
        self.assertEqual([h['date'] for h in out['holidays']], ['2026-11-23', '2026-11-24', '2026-11-25', '2026-12-25'])
        self.assertEqual(out['added'], 3)
        out = self.mcp('add_holidays', text='2027-01-01 New Year')['structuredContent']
        self.assertEqual(out['holidays'][-1], {'date': '2027-01-01', 'label': 'New Year'})
        self.assertTrue(self.mcp('add_holidays', dates=['2026-13-40'])['isError'])
        self.assertTrue(self.mcp('add_holidays')['isError'])
        left = self.mcp('remove_holiday', date='2026-12-25')['structuredContent']['holidays']
        self.assertNotIn('2026-12-25', [h['date'] for h in left])
        self.assertTrue(self.mcp('remove_holiday', date='2026-12-25')['isError'])                # already gone: 404

    def test_mcp_working_time_tools_say_what_day_hours_does(self):
        import mcp_server
        tools = {t[0]: t for t in mcp_server.TOOLS}
        text = tools['update_working_time'][1]
        self.assertIn('thumbnail', text)
        self.assertIn('lunch', text)
        for name in ('get_working_time', 'add_holidays', 'remove_holiday'):
            self.assertIn(name, tools)

    def test_holiday_ranges_include_both_ends_and_share_the_label(self):
        r = self.c.post('/api/settings/holidays', json={'start': '2026-11-23', 'end': '2026-11-27', 'label': 'Thanksgiving week'})
        self.assertEqual((r.status_code, r.get_json()['added']), (201, 5))
        got = self.get('/api/settings/calendar')['holidays']
        self.assertEqual([h['date'] for h in got], ['2026-11-23', '2026-11-24', '2026-11-25', '2026-11-26', '2026-11-27'])
        self.assertEqual({h['label'] for h in got}, {'Thanksgiving week'})
        # no end: just that day; same day twice is fine; ranges cross month ends
        self.c.post('/api/settings/holidays', json={'start': '2026-12-25', 'end': ''})
        self.c.post('/api/settings/holidays', json={'start': '2026-12-30', 'end': '2026-12-30'})
        self.c.post('/api/settings/holidays', json={'start': '2026-12-31', 'end': '2027-01-01'})
        self.assertEqual([h['date'] for h in self.get('/api/settings/calendar')['holidays']][5:],
                         ['2026-12-25', '2026-12-30', '2026-12-31', '2027-01-01'])

    def test_bad_holiday_ranges_are_rejected(self):
        for body in ({'start': '2026-11-27', 'end': '2026-11-23'}, {'end': '2026-11-27'},
                     {'start': '2026-01-01', 'end': '2028-01-01'}, {'start': 'soon'}):
            self.assertEqual(self.c.post('/api/settings/holidays', json=body).status_code, 400, body)
        self.assertEqual(self.get('/api/settings/calendar')['holidays'], [])

    def test_range_lines_in_an_imported_file_and_the_example_file(self):
        text = '2026-11-23..2026-11-25 Time off\n2026-12-01\n'
        self.assertEqual(self.c.post('/api/settings/holidays', json={'text': text}).get_json()['added'], 4)
        self.assertEqual(self.c.post('/api/settings/holidays', json={'text': '2026-11-25..2026-11-23'}).status_code, 400)
        r = self.c.get('/static/holidays-example.txt')
        self.assertEqual(r.status_code, 200)
        self.assertIn(b'yyyy-mm-dd..yyyy-mm-dd', r.data)
        self.assertEqual(db.parse_holiday_text(r.data.decode()), [])          # as shipped it adds nothing
        uncommented = '\n'.join(l[2:] for l in r.data.decode().splitlines() if l.startswith('# 20'))
        self.assertEqual(len(db.parse_holiday_text(uncommented)), 1 + 1 + 8 + 1)   # every example line is valid
        page = self.c.get('/settings').data
        self.assertIn(b'holidays-example.txt', page)
        self.assertIn(b'id="holidayEnd"', page)

    def test_a_bad_holiday_line_rejects_the_whole_import(self):
        r = self.c.post('/api/settings/holidays', json={'text': '2026-11-26\n11/27/2026\n2026-02-30\n'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('line 2', r.get_json()['error'])
        self.assertIn('line 3', r.get_json()['error'])
        self.assertEqual(self.get('/api/settings/calendar')['holidays'], [])
        self.assertEqual(self.c.post('/api/settings/holidays', json={}).status_code, 400)

    # burn-up
    def test_hiding_days_drops_the_weekend_but_not_the_time(self):
        self.save_week()
        shown = self.burnup(hide_non_working=False)
        hidden = self.burnup(hide_non_working=True)
        self.assertEqual(len(shown['days']), 6)
        self.assertEqual(hidden['days'], ['2026-11-05', '2026-11-06', '2026-11-09', '2026-11-10'])
        self.assertEqual(hidden['hidden_days'], 2)
        self.assertEqual([b['day'] for b in hidden['bands']], hidden['days'])
        self.assertEqual(hidden['day_edges'][-1], '2026-11-11T00:00:00Z')
        self.assertEqual(hidden['total_minutes'], shown['total_minutes'])
        self.assertEqual(hidden['cards'], shown['cards'])
        by_day = {p['day']: p['minutes'] for p in hidden['points'] if p['kind'] == 'day_end'}
        self.assertEqual(by_day, {'2026-11-05': 0, '2026-11-06': 240, '2026-11-09': 3600})   # weekend is in Monday's total
        self.assertEqual((hidden['points'][-1]['kind'], hidden['points'][-1]['minutes']), ('now', 3600))

    def test_shown_non_working_time_is_listed_for_shading(self):
        self.save_week(start='09:00', end='17:00')
        self.c.post('/api/settings/holidays', json={'dates': ['2026-11-09']})
        day = self.burnup(hide_non_working=False)                  # daily view: whole non-working days only
        self.assertEqual(day['non_working'], [{'start': '2026-11-07T00:00:00Z', 'end': '2026-11-10T00:00:00Z'}])   # Sat, Sun, holiday Mon
        hour = self.burnup(step='hour', hide_non_working=False)    # hourly: nights too, merged across days
        self.assertEqual(hour['non_working'][0], {'start': '2026-11-05T00:00:00Z', 'end': '2026-11-05T09:00:00Z'})
        self.assertEqual(hour['non_working'][1], {'start': '2026-11-05T17:00:00Z', 'end': '2026-11-06T09:00:00Z'})
        self.assertEqual(hour['non_working'][2], {'start': '2026-11-06T17:00:00Z', 'end': '2026-11-10T09:00:00Z'})
        self.assertEqual(hour['non_working'][-1], {'start': '2026-11-10T17:00:00Z', 'end': '2026-11-11T00:00:00Z'})
        self.assertEqual(self.burnup(step='hour', hide_non_working=True)['non_working'], [])   # hidden: nothing to shade

    def test_only_the_weekend_is_shaded_by_default_and_nothing_when_all_days_work(self):
        self.assertEqual(self.burnup(step='hour')['non_working'][:1], [{'start': '2026-11-07T00:00:00Z', 'end': '2026-11-09T00:00:00Z'}])
        self.save_week()
        self.c.put('/api/settings/calendar', json={'week': [dict(day=d, on=True) for d in db.WEEKDAYS]})
        self.assertEqual(self.burnup(step='hour')['non_working'], [])

    def test_holidays_are_hidden_like_weekends(self):
        self.save_week()
        self.c.post('/api/settings/holidays', json={'dates': ['2026-11-09']})
        out = self.burnup(hide_non_working=True)
        self.assertEqual(out['days'], ['2026-11-05', '2026-11-06', '2026-11-10'])
        self.assertEqual(out['total_minutes'], 3600)
        self.assertEqual(self.burnup(hide_non_working=False)['hidden_days'], 0)       # shown: nothing is dropped

    def test_hiding_hours_keeps_only_working_hours_in_the_hourly_view(self):
        self.save_week(start='09:00', end='17:00')
        out = self.burnup(step='hour', hide_non_working=True)
        self.assertEqual([(b['day'], b['start'], b['end']) for b in out['bands']],
                         [('2026-11-05', '2026-11-05T09:00:00Z', '2026-11-05T17:00:00Z'),
                          ('2026-11-06', '2026-11-06T09:00:00Z', '2026-11-06T17:00:00Z'),
                          ('2026-11-09', '2026-11-09T09:00:00Z', '2026-11-09T17:00:00Z'),
                          ('2026-11-10', '2026-11-10T09:00:00Z', '2026-11-10T17:00:00Z')])
        by_at = {p['at']: p['minutes'] for p in out['points']}
        self.assertEqual(out['points'][0]['at'], '2026-11-05T09:00:00Z')
        self.assertEqual(by_at['2026-11-06T17:00:00Z'], 0)                    # X starts at 20:00, after hours
        self.assertEqual(by_at['2026-11-09T09:00:00Z'], 3600)                 # the whole stretch lands here
        self.assertEqual(out['points'][-1]['at'], '2026-11-10T12:00:00Z')
        self.assertEqual(out['total_minutes'], 3600)
        for p in out['points']:                                               # nothing is plotted outside a band
            self.assertTrue(any(b['start'] <= p['at'] <= b['end'] for b in out['bands']), p)
        mins = [p['minutes'] for p in out['points']]
        self.assertEqual(mins, sorted(mins))
        full = self.burnup(step='hour', hide_non_working=False)
        self.assertEqual(full['total_minutes'], 3600)
        self.assertEqual(len(full['bands']), 6)

    def test_now_in_a_gap_is_still_plotted(self):
        self.save_week(start='09:00', end='17:00')
        self.NOW = datetime.datetime(2026, 11, 10, 20, 0, tzinfo=datetime.timezone.utc)   # after hours on the last day
        out = self.burnup(step='hour', hide_non_working=True)
        self.assertEqual((out['points'][-1]['kind'], out['points'][-1]['at']), ('now', '2026-11-10T20:00:00Z'))
        self.assertEqual(out['total_minutes'], 3600)

    def test_setting_is_the_default_and_the_query_overrides_it(self):
        self.save_week()
        self.c.put('/api/settings/calendar', json={'hide_non_working': True})
        url = f'/api/sprint/{self.sid}/burnup'
        self.assertEqual(len(self.get(url)['days']), 4)
        self.assertTrue(self.get(url)['hide_non_working'])
        self.assertEqual(len(self.get(url + '?hide_non_working=false')['days']), 6)
        self.c.put('/api/settings/calendar', json={'hide_non_working': False})
        self.assertEqual(len(self.get(url)['days']), 6)
        self.assertEqual(len(self.get(url + '?hide_non_working=true')['days']), 4)

    def test_all_days_off_falls_back_to_showing_everything(self):
        self.c.put('/api/settings/calendar', json={'week': [dict(day=d, on=False) for d in db.WEEKDAYS]})
        out = self.burnup(hide_non_working=True)
        self.assertEqual(len(out['days']), 6)
        self.assertFalse(out['hide_non_working'])
        self.assertTrue(any('non-working' in n for n in out['notes']))

    def test_pages_carry_the_controls_and_the_scripts_parse(self):
        self.assertIn(b'id="buHideBtn"', self.c.get('/burnup').data)
        page = self.c.get('/settings').data
        for needle in (b'data-tab="working"', b'id="workWeek"', b'id="holidayList"', b'id="holidayImportBtn"'):
            self.assertIn(needle, page)
        import shutil
        import subprocess
        node = shutil.which('node')
        if node:
            root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            for js in ('settings.js', 'burnup.js'):
                r = subprocess.run([node, '--check', os.path.join(root, 'static', js)], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr)

    def test_upgrade_from_v12_keeps_the_board(self):
        """A v12 database has no settings or holidays tables; opening it must add them and leave the board alone."""
        import subprocess
        d = tempfile.mkdtemp(prefix='perkan-v12-')
        code = ("import os, sys; os.environ['PERKAN_DATA_DIR']=%r; sys.path.insert(0,%r)\n"
                "import app, db\n"
                "c = db._connect()\n"
                "n = c.execute('SELECT COUNT(*) FROM cards').fetchone()[0]\n"
                "c.execute('DROP TABLE settings'); c.execute('DROP TABLE holidays'); c.execute('PRAGMA user_version = 12'); c.close()\n"
                "db.init(app._normalize_board, app.DEFAULT_BOARD)\n"
                "c = db._connect()\n"
                "print(c.execute('PRAGMA user_version').fetchone()[0], c.execute('SELECT COUNT(*) FROM holidays').fetchone()[0],"
                " c.execute('SELECT COUNT(*) FROM cards').fetchone()[0] == n)\n"
                % (d, os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
        proc = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = proc.stdout.split()
        self.assertEqual(out, [str(db.SCHEMA_VERSION), '0', 'True'])


class CardTimeTests(Base):
    """Total minutes per column from a card's history, checked by hand. now = 2026-11-03 18:00 UTC.
    Card A: created in todo 07:00; doing 07:46; archive (waiting) 12:14; doing again 13:00; done 15:30.
      todo 07:00-07:46 = 46, doing 07:46-12:14 = 268 and 13:00-15:30 = 150 -> 418 over 2 stays,
      archive 12:14-13:00 = 46, done 15:30-18:00 = 150 (the current column counts up to now).
    Only 'doing' counts as work, so work_minutes = 418 and none of the waiting time is in it."""
    NOW = datetime.datetime(2026, 11, 3, 18, 0, tzinfo=datetime.timezone.utc)

    def history(self, cid, rows):
        with db.write() as conn:
            conn.execute('DELETE FROM card_history WHERE card_id = ?', (cid,))
            prev = None
            for col, at, source in rows:
                conn.execute('INSERT INTO card_history (card_id, from_column, to_column, at, source) VALUES (?,?,?,?,?)',
                             (cid, prev, col, '2026-11-03T%s:00Z' % at, source))
                prev = col

    def t(self, cid, now=None):
        with db.read() as conn:
            return db.card_time_in_columns(conn, cid, now=now or self.NOW)

    def test_board_cards_carry_work_minutes(self):
        self.c.put('/api/column/doing', json={'counts_as_work': True})
        self.history('t1', [('todo', '07:00', 'api'), ('doing', '07:46', 'api'), ('archive', '12:14', 'api')])
        with db.read() as conn:
            board = db.load_board(conn)
        card = next(c for col in board['columns'] for c in col['cards'] if c['id'] == 't1')
        self.assertEqual(card['work_minutes'], 268)          # the waiting stay in Archive adds nothing

    def test_hand_calculation_repeated_stays_and_waiting_time(self):
        self.c.put('/api/column/doing', json={'counts_as_work': True})
        self.history('t1', [('todo', '07:00', 'api'), ('doing', '07:46', 'api'), ('archive', '12:14', 'api'),
                            ('doing', '13:00', 'api'), ('done', '15:30', 'api')])
        out = self.t('t1')
        self.assertTrue(out['known'])
        self.assertEqual([(c['id'], c['minutes'], c['stays'], c['counts_as_work']) for c in out['columns']],
                         [('todo', 46, 1, False), ('doing', 418, 2, True), ('done', 150, 1, False), ('archive', 46, 1, False)])
        self.assertEqual([c['title'] for c in out['columns']], ['To Do', 'Doing', 'Done', 'Archive'])   # board order
        self.assertEqual(out['work_minutes'], 418)
        # the card's own example: In Progress 07:46 -> Waiting 12:14 is 268 minutes and none of the waiting counts
        self.history('t2', [('todo', '07:00', 'api'), ('doing', '07:46', 'api'), ('archive', '12:14', 'api')])
        out = self.t('t2', now=datetime.datetime(2026, 11, 3, 12, 14, tzinfo=datetime.timezone.utc))
        self.assertEqual(next(c['minutes'] for c in out['columns'] if c['id'] == 'doing'), 268)
        self.assertEqual(out['work_minutes'], 268)
        later = self.t('t2', now=datetime.datetime(2026, 11, 3, 20, 0, tzinfo=datetime.timezone.utc))
        self.assertEqual(later['work_minutes'], 268)                         # waiting time keeps growing elsewhere
        self.assertEqual(next(c['minutes'] for c in later['columns'] if c['id'] == 'archive'), 466)

    def test_no_work_column_ticked_means_zero_work_minutes_but_columns_still_listed(self):
        self.history('t1', [('todo', '07:00', 'api'), ('doing', '08:00', 'api')])
        out = self.t('t1')
        self.assertEqual(out['work_minutes'], 0)
        self.assertEqual(next(c['minutes'] for c in out['columns'] if c['id'] == 'doing'), 600)

    def test_unknown_when_history_was_not_observed(self):
        self.history('t1', [('done', '00:00', 'backfill')])
        self.assertEqual(self.t('t1'), {'known': False, 'reason': 'no recorded column history'})
        self.history('t2', [])
        self.assertFalse(self.t('t2')['known'])                              # unknown, never zeros

    def test_deleted_column_is_listed_last_under_its_id(self):
        self.history('t1', [('todo', '07:00', 'api'), ('gone', '08:00', 'api')])
        out = self.t('t1')
        self.assertEqual([(c['id'], c['title'], c['counts_as_work']) for c in out['columns']],
                         [('todo', 'To Do', False), ('gone', 'gone', False)])

    def test_api_mcp_and_modal_carry_it(self):
        self.c.put('/api/column/doing', json={'counts_as_work': True})
        made = self.post(title='fresh', column='todo')
        h = self.get('/api/card/%s/history' % made['id'])
        self.assertTrue(h['time_in_columns']['known'])
        self.assertEqual(h['time_in_columns']['columns'][0]['id'], 'todo')
        r = self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                       'params': {'name': 'get_card_history', 'arguments': {'id': made['id']}}})
        self.assertIn('time_in_columns', r.get_json()['result']['structuredContent'])
        tools = {t['name']: t for t in self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}).get_json()['result']['tools']}
        self.assertIn('time_in_columns', tools['get_card_history']['description'])
        self.assertIn(b'renderTimes(box, h.time_in_columns)', self.c.get('/static/card.js').data)   # the card page shows it


class WorkColumnTests(Base):
    def call(self, tool, **arguments):
        r = self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                       'params': {'name': tool, 'arguments': arguments}})
        result = r.get_json()['result']
        self.assertFalse(result['isError'], result)
        return result.get('structuredContent')

    def flags(self, url='/api/columns'):
        return {c['id']: c['counts_as_work'] for c in self.get(url)['columns']}

    def test_default_off_set_clear_create_mcp_and_export(self):
        self.assertEqual(set(self.flags().values()), {False})
        self.assertTrue(self.c.put('/api/column/doing', json={'counts_as_work': True}).get_json()['counts_as_work'])
        self.assertTrue(self.flags()['doing'])
        self.c.put('/api/column/doing', json={'counts_as_work': 'false'})
        self.assertFalse(self.flags()['doing'])
        self.assertTrue(self.c.post('/api/column', json={'title': 'Working', 'counts_as_work': True}).get_json()['counts_as_work'])
        made = self.call('create_column', title='Reviewing', counts_as_work='true')
        self.assertTrue(self.flags()[made['id']])
        self.call('update_column', id=made['id'], counts_as_work=False)
        self.assertFalse(self.flags()[made['id']])
        self.assertIn('counts_as_work', self.call('list_columns')['columns'][0])
        tools = {t['name']: t for t in self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}).get_json()['result']['tools']}
        for name in ('create_column', 'update_column'):
            self.assertIn('counts_as_work', tools[name]['inputSchema']['properties'])
        self.c.put('/api/column/doing', json={'counts_as_work': True})
        exported = json.loads(self.c.get('/api/board/export').data)
        self.c.put('/api/column/doing', json={'counts_as_work': False})
        r = self.c.post('/api/board/import', data={'mode': 'replace', 'file': (io.BytesIO(json.dumps(exported).encode()), 'f.json')},
                        content_type='multipart/form-data')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertTrue(self.flags()['doing'])
        self.assertIn(b'col-work', self.c.get('/static/settings.js').data)

    def test_v11_database_gains_the_column(self):
        import sqlite3
        import subprocess
        d = tempfile.mkdtemp(prefix='perkan-v11-')
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        prefix = "import os; os.environ['PERKAN_DATA_DIR']=%r; import sys; sys.path.insert(0,%r); import app, db, json\n" % (d, root)
        subprocess.run([sys.executable, '-c', prefix + "pass"], check=True)
        conn = sqlite3.connect(os.path.join(d, 'perkan.db'))
        conn.execute('ALTER TABLE columns DROP COLUMN counts_as_work')
        conn.execute('PRAGMA user_version = 11')
        conn.commit()
        conn.close()
        out = subprocess.run([sys.executable, '-c', prefix + "c=app.app.test_client()\n"
                              "c.put('/api/column/inprogress', json={'counts_as_work': True})\n"
                              "print(json.dumps({x['id']: x['counts_as_work'] for x in c.get('/api/columns').get_json()['columns']}))\n"
                              "print(db._connect().execute('PRAGMA user_version').fetchone()[0])"],
                             capture_output=True, text=True, check=True).stdout.split('\n')
        self.assertEqual(json.loads(out[0]), {'todo': False, 'inprogress': True, 'blocked': False, 'done': False})
        self.assertEqual(out[1], str(db.SCHEMA_VERSION))


class PageTests(Base):
    def test_pages_render_and_settings_is_a_page_not_a_modal(self):
        for url in ('/', '/sprints', '/settings'):
            r = self.c.get(url)
            self.assertEqual(r.status_code, 200, url)
            self.assertIn(b'href="/settings"', r.data if url != '/settings' else b'href="/settings"')
        page = self.c.get('/settings').data
        self.assertIn(b'settings.js', page)
        self.assertIn(b'data-tab="projects"', page)
        self.assertIn(b'id="projectModal"', page)          # projects are added and edited in one modal
        self.assertIn(b'colors.js', page)
        self.assertNotIn(b'settingsModal', self.c.get('/static/app.js').data)

    def test_board_has_per_card_expand_toggle_and_header_icon(self):
        js = self.c.get('/static/app.js').data
        for needle in (b'class="card-toggle"', b'flippedCards', b'flippedCards.clear()', b'setTruncateBtnLabel'):
            self.assertIn(needle, js)
        self.assertIn(b'.card-toggle', self.c.get('/static/style.css').data)
        self.assertIn(b'id="truncateBtn"', self.c.get('/').data)

    def test_truncated_card_hides_description_entirely(self):
        css = self.c.get('/static/style.css').data
        self.assertIn(b'.card.card-truncated .card-desc{display:none}', css)
        self.assertNotIn(b'line-clamp', css)

    def test_actions_dialog_merge_panel_has_layout_rules(self):
        # index.html does not load card.css, so the board dialog needs its own copy
        css = self.c.get('/static/style.css').data
        self.assertIn(b'#cardActionsModal .card-page-merge-panel{display:flex', css)
        self.assertIn(b'#cardActionsModal .card-page-merge-panel[hidden]{display:none}', css)
        self.assertIn(b'#cardActionsModal .card-page-merge-panel input[type=search]{flex:1 1 100%}', css)
        self.assertIn(b'.card-page-merge-result.selected', css)

    def test_card_page_styles_number_and_search_inputs_and_checkbox_rows(self):
        card_css = self.c.get('/static/card.css').data
        self.assertIn(b'.card-page input[type=number]', card_css)
        self.assertIn(b'.card-page input[type=search]', card_css)
        self.assertIn(b'.card-page label.card-page-meeting{display:flex', card_css)
        self.assertIn(b'.card-page-merge-panel input[type=search]{box-sizing', self.c.get('/static/style.css').data)

    def test_card_has_no_dates_line_and_added_badge_sits_in_footer(self):
        js = self.c.get('/static/app.js').data.decode()
        self.assertNotIn('card-dates', js)
        footer = js[js.index('card-footer-left'):js.index('card-footer-center')]
        self.assertIn('card-added', footer)

    def test_sprints_page_has_the_backlog_add_card_dialog(self):
        page = self.c.get('/sprints').data
        for ident in (b'id="cardDialog"', b'id="ncTitle"', b'id="ncProject"', b'id="ncAssignee"', b'id="ncDescription"'):
            self.assertIn(ident, page)
        js = self.c.get('/static/sprints.js').data
        self.assertIn(b"openCardDialog('top')", js)
        self.assertIn(b"openCardDialog('bottom')", js)

    def test_every_page_has_the_flyout_menu_with_filters_and_settings(self):
        items = {'/': (b'sprintOnlyBtn', b'showMeetingsBtn', b'showRegularBtn', b'truncateBtn'),
                 '/sprints': (b'showClosedBtn', b'showDoneBtn', b'showMeetingsBtn', b'showRegularBtn'),
                 '/burnup': (), '/projectsummary': (), '/settings': ()}
        every = (b'sprintOnlyBtn', b'showClosedBtn', b'showDoneBtn', b'showMeetingsBtn', b'showRegularBtn', b'truncateBtn')
        for url, wanted in items.items():
            page = self.c.get(url).data
            head = page.split(b'</header>')[0]
            self.assertIn(b'id="menuBtn"', head, url)
            self.assertIn(b'/static/menu.js', head, url)
            self.assertNotIn(b'view-switcher', head, url)
            self.assertIn(b'id="settingsBtn"', head, url)
            # the page links are not in the right-hand flyout any more
            right = head.split(b'id="menuBtn"')[1]
            for href in (b'href="/"', b'href="/sprints"', b'href="/burnup"', b'href="/projectsummary"'):
                self.assertNotIn(href, right, url)
            for ident in every:
                self.assertEqual(b'id="%s"' % ident in head, ident in wanted, (url, ident))
        self.assertEqual(self.c.get('/static/menu.js').status_code, 200)

    def test_the_removed_list_page_redirects_to_sprints_keeping_the_query(self):
        r = self.c.get('/list')
        self.assertEqual((r.status_code, r.headers['Location'].split('?')[0]), (302, '/sprints'))
        r = self.c.get('/list?project=Alpha&keep=1')
        self.assertTrue(r.headers['Location'].endswith('/sprints?project=Alpha&keep=1'), r.headers['Location'])
        self.assertEqual(self.c.get('/static/list.js').status_code, 404)

    def test_every_page_has_the_page_navigation_button_on_the_left(self):
        labels = {'/': 'Board', '/sprints': 'Sprints', '/burnup': 'Burn-up',
                  '/projectsummary': 'Projects', '/settings': 'Settings', '/card/x': 'Card'}
        hrefs = ('href="/"', 'href="/sprints"', 'href="/burnup"', 'href="/projectsummary"')
        for url, label in labels.items():
            head = self.c.get(url).data.decode().split('</header>')[0]
            nav = head[head.index('id="navMenu"'):head.index('id="mainMenu"')].split('id="buMini"')[0]   # not the header thumbnail
            self.assertLess(head.index('id="navBtn"'), head.index('id="menuBtn"'), url)
            self.assertIn('<span class="nav-current">%s</span>' % label, nav, url)
            for href in hrefs:
                self.assertEqual(nav.count(href), 1, (url, href))
            self.assertEqual(nav.count('role="menuitem"'), 4, url)
            active = nav.count('menu-item active')
            self.assertEqual(active, 0 if label in ('Settings', 'Card') else 1, url)
            if active:
                self.assertRegex(nav, r'menu-item active"[^>]*aria-current="page"[^>]*><span class="mi-icon">[^<]*</span><span class="mi-text">%s</span>' % label)

    def test_every_page_header_has_the_burnup_thumbnail_linking_to_the_burnup_page(self):
        for url in ('/', '/sprints', '/burnup', '/projectsummary', '/settings', '/card/x'):
            head = self.c.get(url).data.decode().split('</header>')[0]
            self.assertRegex(head, r'<a id="buMini" class="bu-mini" href="/burnup" hidden>', url)       # hidden until there is data
            self.assertIn('/static/burnup-mini.js', head, url)
            self.assertLess(head.index('id="buMini"'), head.index('id="mainMenu"'), url)
        self.assertEqual(self.c.get('/static/burnup-mini.js').status_code, 200)

    def test_menu_filters_are_labelled_switches_on_the_right(self):
        # Behaviour (what on and off do) is tested in jsdom, tests/js/sprints.test.js; this checks the rendered markup.
        board = self.c.get('/').data.decode()
        for label in ('All Sprints', 'Meeting cards', 'Non-Meeting cards', 'Description'):
            self.assertIn('<span class="mi-text">%s</span><span class="mi-track"' % label, board)
        self.assertEqual(board.count('menu-switch'), 4)
        self.assertEqual(board.count('role="menuitemcheckbox"'), 4)
        self.assertNotIn('aria-pressed', board.split('</header>')[0])
        sprints = self.c.get('/sprints').data.decode()
        for label in ('Closed sprints', 'Done cards', 'Meeting cards', 'Non-Meeting cards'):
            self.assertIn('<span class="mi-text">%s</span>' % label, sprints)
        css = self.c.get('/static/style.css').data
        self.assertIn(b'.menu-switch.on .mi-track::after{transform:translateX(', css)

    def test_sprints_page_filters_are_toggle_buttons_including_meeting_cards(self):
        page = self.c.get('/sprints').data
        for ident in (b'id="showClosedBtn"', b'id="showDoneBtn"', b'id="showMeetingsBtn"', b'id="showRegularBtn"'):
            self.assertIn(ident, page)
        for gone in (b'id="showClosed"', b'id="hideDone"', b'type="checkbox"'):
            self.assertNotIn(gone, page.split(b'</header>')[0])
        js = self.c.get('/static/sprints.js').data
        self.assertIn(b'matchesType', js)

    def test_sprints_header_is_sticky(self):
        css = self.c.get('/static/sprints.css').data
        self.assertIn(b'body.sprints-page>header{position:sticky;top:0', css)
        self.assertIn(b'body.sprints-page{height:auto}', css)

    def test_new_sprint_button_sits_on_the_page_above_the_backlog_and_closed_sprints_come_first(self):
        page = self.c.get('/sprints').data
        self.assertNotIn(b'id="newSprintBtn"', page.split(b'</header>')[0])
        js = self.c.get('/static/sprints.js').data.decode()
        body = js[js.index('function renderSprints'):]
        self.assertLess(body.index('closed.forEach'), body.index('sectionFor(active'))
        self.assertLess(body.index('New sprint'), body.index('backlogSection()'))


class CardPageTests(Base):
    def test_card_page_found_and_not_found(self):
        r = self.c.get('/card/t1')
        self.assertEqual(r.status_code, 200)
        self.assertIn(b'data-card-id="t1"', r.data)
        self.assertIn(b'data-found="true"', r.data)
        self.assertIn(b'/static/card.js', r.data)
        for missing in ('nope', 'deleted-card-id'):
            r = self.c.get('/card/' + missing)
            self.assertEqual(r.status_code, 404)          # a clear page, not a server error
            self.assertIn(b'data-found="false"', r.data)
            self.assertIn(b'/static/card.js', r.data)

    def test_new_card_page_is_the_blank_form_and_the_board_has_no_field_dialog(self):
        r = self.c.get('/card/new')
        self.assertEqual(r.status_code, 200)
        self.assertIn(b'data-new="true"', r.data)
        self.assertIn(b'/static/card.js', r.data)
        self.assertNotIn(b'data-new="true"', self.c.get('/card/t1').data)       # an existing card is not in create mode
        app_js = self.c.get('/static/app.js').data.decode()
        self.assertIn("'/card/new?column='", app_js)                              # the column's + opens the blank page
        for gone in ('cardEditModal', 'editCardTitle', 'openCardEditModal', 'cardModal'):
            self.assertNotIn(gone, app_js)                                        # fields are edited on the card page only

    def test_card_page_for_a_deleted_card_shows_not_found(self):
        self.assertEqual(self.c.get('/card/d1').status_code, 200)
        self.assertEqual(self.c.delete('/api/card/d1').status_code, 200)
        self.assertEqual(self.c.get('/card/d1').status_code, 404)

    def test_get_single_card(self):
        card = self.get('/api/card/d1')
        self.assertEqual((card['id'], card['title'], card['column']), ('d1', 'D1', 'doing'))
        self.assertEqual(card['links'], [])
        r = self.c.get('/api/card/nope')
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.get_json(), {'error': 'card not found'})

    def test_edit_through_the_api_the_page_uses_shows_on_the_board(self):
        self.put('t1', title='Renamed', description='new text', project='Page', assignee='sam',
                 links=[{'url': 'https://example.com/x', 'text': 'x'}], meeting=True)
        card = self.get('/api/card/t1')
        self.assertEqual((card['title'], card['description'], card['project'], card['assignee']),
                         ('Renamed', 'new text', 'Page', 'sam'))
        self.assertTrue(card['meeting'])
        self.assertEqual(card['links'][0]['url'], 'https://example.com/x')
        listed = [c for c in self.get('/api/cards')['cards'] if c['id'] == 't1'][0]
        self.assertEqual(listed['title'], 'Renamed')

    def test_card_page_script_reads_and_saves_every_field(self):
        js = self.c.get('/static/card.js').data.decode()
        for needle in ("'/api/card/'", "'/history'", "send('PUT'", "/api/columns", "/api/sprints", "/api/projects",
                       'showMissing', 'copyLink', 'description', 'assignee', 'links', 'meeting', 'h.notes', 'h.history'):
            self.assertIn(needle, js)

    def test_card_page_puts_notes_in_a_scrolling_right_third(self):
        js = self.c.get('/static/card.js').data.decode()
        css = self.c.get('/static/card.css').data.decode()
        self.assertIn("'card-page-layout'", js)
        self.assertIn("'card-page-notes'", js)
        self.assertIn('buildNotesAside(notesAside)', js)
        self.assertIn('renderHistory(panes.historyAside, panes.columns, h)', js)    # history is an aside below the notes
        self.assertIn('#cpDesc{height:400px', css)
        self.assertIn('grid-template-columns:minmax(0,2fr) minmax(0,1fr)', css)       # left two thirds, right third
        self.assertIn('overflow-y:auto', css)                                          # the notes pane scrolls
        self.assertNotIn('.card-page{max-width', css)                                   # uses the full width

    def test_cards_link_to_their_page_from_board_sprints_and_actions_dialog(self):
        self.assertIn('class="card-open edit" href="/card/', self.c.get('/static/app.js').data.decode())
        self.assertIn('id="cardActionOpen"', self.c.get('/static/app.js').data.decode())
        self.assertIn('id="cardActionCopyLink"', self.c.get('/static/app.js').data.decode())
        self.assertIn('/card/${encodeURIComponent(card.id)}', self.c.get('/static/sprints.js').data.decode())

    def test_about_version_comes_from_the_version_file(self):
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'VERSION')) as f:
            version = f.read().strip()
        self.assertRegex(version, r'^\d+\.\d+$')
        self.assertIn(('Version ' + version).encode(), self.c.get('/settings').data)


class ProjectSummaryTests(Base):
    """Project summary on the burn-up page, checked against a hand calculation (times are UTC; PERKAN_TZ is unset).

    Project Alpha, 'doing' counts as work:
      A  doing 11-02 09:00-12:00 (180), then 11-03 22:00-11-04 02:00 (120 + 120)  -> 420
      B  doing 11-09 10:00-11:00 (60), then done                                  -> 60, completed
      D  only a backfill history row                                              -> unknown (None)
    Another project's card and a card with no project are never counted.
    """
    NOW = datetime.datetime(2026, 11, 20, 12, 0, tzinfo=datetime.timezone.utc)

    def history(self, cid, rows):
        with db.write() as conn:
            conn.execute('DELETE FROM card_history WHERE card_id = ?', (cid,))
            prev = None
            for col, at, source in rows:
                conn.execute('INSERT INTO card_history (card_id, from_column, to_column, at, source) VALUES (?,?,?,?,?)',
                             (cid, prev, col, at.replace(' ', 'T') + ':00Z', source))
                prev = col

    def card(self, title, project='Alpha', rows=()):
        cid = self.post(title=title, column='todo')['id']
        with db.write() as conn:
            conn.execute('UPDATE cards SET project = ? WHERE id = ?', (project, cid))
        if rows:
            self.history(cid, rows)
        return cid

    def summary(self, project='Alpha', **kw):
        with db.read() as conn:
            return db.project_summary(conn, project, now=self.NOW, **kw)

    def setUp(self):
        super().setUp()
        self.c.put('/api/column/doing', json={'counts_as_work': True})
        with db.write() as conn:
            conn.execute("INSERT OR REPLACE INTO projects (name, color) VALUES ('Alpha', '#112233')")
            conn.execute("INSERT OR REPLACE INTO projects (name, color) VALUES ('Beta', '#445566')")
        P = 'api'
        self.a = self.card('A', rows=[('todo', '2026-11-01 08:00', P), ('doing', '2026-11-02 09:00', P), ('todo', '2026-11-02 12:00', P),
                                      ('doing', '2026-11-03 22:00', P), ('todo', '2026-11-04 02:00', P)])
        self.b = self.card('B', rows=[('todo', '2026-11-01 08:00', P), ('doing', '2026-11-09 10:00', P), ('done', '2026-11-09 11:00', P)])
        self.d = self.card('D', rows=[('done', '2026-10-30 00:00', 'backfill')])
        self.card('Other project', project='Beta', rows=[('todo', '2026-11-01 08:00', P), ('doing', '2026-11-05 09:00', P), ('done', '2026-11-05 10:00', P)])
        self.card('No project', project=None, rows=[('todo', '2026-11-01 08:00', P), ('doing', '2026-11-05 09:00', P), ('done', '2026-11-05 10:00', P)])

    def test_daily_buckets_run_from_first_to_last_work_without_gaps(self):
        out = self.summary()
        self.assertEqual((out['first'], out['last']), ('2026-11-02', '2026-11-09'))
        self.assertEqual([(b['start'], b['minutes']) for b in out['buckets']],
                         [('2026-11-02', 180), ('2026-11-03', 120), ('2026-11-04', 120), ('2026-11-05', 0), ('2026-11-06', 0),
                          ('2026-11-07', 0), ('2026-11-08', 0), ('2026-11-09', 60)])
        self.assertEqual(out['total_minutes'], 480)
        self.assertEqual(out['total_minutes'], sum(b['minutes'] for b in out['buckets']))

    def test_week_and_month_buckets(self):
        self.assertEqual([(b['start'], b['minutes']) for b in self.summary(bucket='week')['buckets']],
                         [('2026-11-02', 420), ('2026-11-09', 60)])      # weeks start on Monday
        self.assertEqual([(b['label'], b['minutes']) for b in self.summary(bucket='month')['buckets']], [('2026-11', 480)])

    def test_cards_carry_their_minutes_and_unknown_is_not_zero(self):
        cards = {c['title']: c for c in self.summary()['cards']}
        self.assertEqual(set(cards), {'A', 'B', 'D'})
        self.assertEqual((cards['A']['minutes'], cards['B']['minutes']), (420, 60))
        self.assertIsNone(cards['D']['minutes'])
        with db.write() as conn:
            conn.execute("UPDATE cards SET column_id = 'done' WHERE id = ?", (self.b,))
            done_title = conn.execute("SELECT title FROM columns WHERE id = 'done'").fetchone()['title']
        self.assertEqual({c['title']: c for c in self.summary()['cards']}['B']['column'], done_title)
        self.assertEqual(cards['A']['column'], 'To Do')
        self.assertEqual(cards['B']['completed_at'], '2026-11-09T11:00:00Z')
        self.assertIsNone(cards['A']['completed_at'])
        with db.read() as conn:     # the same number the card page shows
            self.assertEqual(cards['A']['minutes'], db.card_time_in_columns(conn, self.a, now=self.NOW)['work_minutes'])

    def estimate(self, **by_card):
        with db.write() as conn:
            for cid, (orig, final) in by_card.items():
                conn.execute('UPDATE cards SET original_estimate = ?, final_estimate = ? WHERE id = ?', (orig, final, cid))

    def test_estimates_sit_beside_the_minutes_and_unestimated_cards_stay_out_of_the_ratios(self):
        # A: 420 worked, original 300, final 600; B: 60 worked, final 30 only; D: time unknown, original 100
        self.estimate(**{self.a: (300, 600), self.b: (None, 30), self.d: (100, None)})
        out = self.summary()
        cards = {c['title']: c for c in out['cards']}
        self.assertEqual((cards['A']['original_estimate'], cards['A']['final_estimate']), (300, 600))
        self.assertEqual((cards['A']['original_error'], cards['A']['final_error']), (1.4, 0.7))
        self.assertEqual((cards['B']['original_error'], cards['B']['final_error']), (None, 2.0))
        self.assertEqual((cards['D']['original_error'], cards['D']['final_error']), (None, None))   # unknown time: no ratio
        self.assertEqual(out['estimates']['original'],
                         {'cards': 1, 'estimated_minutes': 300, 'worked_minutes': 420, 'ratio': 1.4})
        self.assertEqual(out['estimates']['final'],
                         {'cards': 2, 'estimated_minutes': 630, 'worked_minutes': 480, 'ratio': 0.76})

    def test_no_estimates_means_no_ratio_not_zero(self):
        self.assertEqual(self.summary()['estimates']['final'],
                         {'cards': 0, 'estimated_minutes': 0, 'worked_minutes': 0, 'ratio': None})

    def test_card_history_reports_the_same_worked_minutes_as_the_project_summary(self):
        self.estimate(**{self.a: (300, 600)})
        listed = {c['title']: c for c in self.summary()['cards']}['A']
        est = self.c.get(f'/api/card/{self.a}/history').get_json()['estimates']
        self.assertEqual(est['work_minutes'], listed['minutes'])
        self.assertEqual((est['original_estimate'], est['final_estimate'], est['estimate']), (300, 600, 600))
        self.assertEqual((est['original_error'], est['final_error']), (1.4, 0.7))
        bare = self.c.get(f'/api/card/{self.b}/history').get_json()['estimates']
        self.assertEqual((bare['original_error'], bare['final_error']), (None, None))

    def test_stats_return_estimate_error_overall_and_per_project(self):
        self.estimate(**{self.a: (300, 600), self.b: (None, 30)})
        with db.read() as conn:
            stats = db.card_stats(conn, now='2026-11-20T12:00:00Z')
        a = next(r for r in stats['cards'] if r['id'] == self.a)
        self.assertEqual((a['work_minutes'], a['original_error'], a['final_error']), (420, 1.4, 0.7))
        self.assertNotIn('original_error', next(r for r in stats['cards'] if r['id'] == self.d))
        self.assertEqual(stats['summary']['estimate_error']['final']['ratio'], 0.76)
        alpha = stats['by_project']['Alpha']['estimate_error']
        self.assertEqual(alpha['original']['ratio'], 1.4)
        self.assertEqual(stats['by_project']['Beta']['estimate_error']['final']['cards'], 0)

    def test_stats_cards_carry_work_minutes_with_or_without_an_estimate(self):
        self.estimate(**{self.a: (300, 600)})
        with db.read() as conn:
            stats = db.card_stats(conn, now='2026-11-20T12:00:00Z')
            plain = [r for r in stats['cards'] if 'original_estimate' not in r and 'final_estimate' not in r]
            self.assertTrue(plain)
            for r in stats['cards']:
                worked = db.card_time_in_columns(conn, r['id'])
                self.assertEqual(r.get('work_minutes'), worked['work_minutes'] if worked['known'] else None, r['id'])
        self.assertTrue(any('work_minutes' in r for r in plain))           # an unestimated card carries it too
        self.assertNotIn('original_error', plain[0])

    def test_stats_estimate_summaries_ignore_the_extra_work_minutes(self):
        self.estimate(**{self.a: (300, 600), self.b: (None, 30)})
        with db.read() as conn:
            full = db.card_stats(conn, now='2026-11-20T12:00:00Z')
        self.assertEqual(full['summary']['estimate_error']['final'],
                         {'cards': 2, 'estimated_minutes': 630, 'worked_minutes': 480, 'ratio': 0.76})
        self.assertEqual(full['summary']['estimate_error']['original'],
                         {'cards': 1, 'estimated_minutes': 300, 'worked_minutes': 420, 'ratio': 1.4})

    def test_stats_fields_trim_each_card_but_not_the_summaries(self):
        self.estimate(**{self.a: (300, 600)})
        with db.read() as conn:
            full = db.card_stats(conn, now='2026-11-20T12:00:00Z')
            slim = db.card_stats(conn, now='2026-11-20T12:00:00Z', fields=['title', 'work_minutes'])
        self.assertTrue(all(set(c) <= {'id', 'title', 'work_minutes'} for c in slim['cards']))
        self.assertEqual([c['id'] for c in slim['cards']], [c['id'] for c in full['cards']])
        self.assertEqual({c['id']: c.get('work_minutes') for c in slim['cards']}, {c['id']: c.get('work_minutes') for c in full['cards']})
        self.assertEqual(slim['summary'], full['summary'])
        self.assertEqual(slim['by_project'], full['by_project'])
        rest = self.get('/api/stats?fields=title,%20work_minutes')['cards']           # REST: comma separated
        self.assertTrue(all(set(c) <= {'id', 'title', 'work_minutes'} for c in rest))
        mcp = self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                        'params': {'name': 'get_card_stats', 'arguments': {'fields': ['title']}}})
        got = mcp.get_json()['result']
        self.assertFalse(got['isError'], got)
        self.assertTrue(all(set(c) <= {'id', 'title'} for c in got['structuredContent']['cards']))
        import mcp_server
        schema = next(t for t in mcp_server.TOOLS if t[0] == 'get_card_stats')[2]
        self.assertEqual(schema['properties']['fields']['type'], 'array')

    def test_stats_compact_returns_columnar_rows_without_summaries(self):
        self.estimate(**{self.a: (300, 600)})
        out = self.get('/api/stats?compact=true')
        self.assertEqual(set(out), {'as_of', 'fields', 'rows'})
        self.assertEqual(out['fields'], ['id', 'project', 'completed_at', 'work_minutes', 'original_estimate', 'final_estimate'])
        row = next(r for r in out['rows'] if r[0] == self.a)
        self.assertEqual(row[3:], [420, 300, 600])
        self.assertTrue(all(len(r) == len(out['fields']) for r in out['rows']))
        own = self.get('/api/stats?compact=true&fields=title,final_estimate')
        self.assertEqual(own['fields'], ['id', 'title', 'final_estimate'])
        self.assertEqual(self.get('/api/stats?compact=true&cards=false').keys() & {'rows', 'fields'}, set())   # cards=false still wins
        r = self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                      'params': {'name': 'get_card_stats', 'arguments': {'compact': True}}})
        self.assertEqual(r.get_json()['result']['structuredContent']['fields'][0], 'id')

    def test_outlier_cards_stay_out_of_the_estimate_ratios_and_are_counted(self):
        self.estimate(**{self.a: (300, 600), self.b: (None, 30)})
        self.c.put(f'/api/card/{self.a}', json={'outlier': 'true'})
        with db.read() as conn:
            stats = db.card_stats(conn, now='2026-11-20T12:00:00Z')
        self.assertTrue(next(r for r in stats['cards'] if r['id'] == self.a)['outlier'])
        final = stats['summary']['estimate_error']
        self.assertEqual(final['final'], {'cards': 1, 'estimated_minutes': 30, 'worked_minutes': 60, 'ratio': 2.0})
        self.assertEqual(final['original']['cards'], 0)
        self.assertEqual(final['excluded_outliers'], 1)
        self.assertEqual(stats['by_project']['Alpha']['estimate_error']['excluded_outliers'], 1)
        self.assertEqual(self.summary()['estimates']['final']['cards'], 1)   # the project summary skips it too
        self.c.put(f'/api/card/{self.a}', json={'outlier': False})
        with db.read() as conn:
            back = db.card_stats(conn, now='2026-11-20T12:00:00Z')['summary']['estimate_error']
        self.assertEqual((back['final']['ratio'], back['excluded_outliers']), (0.76, 0))

    def test_estimate_error_over_the_api(self):
        self.estimate(**{self.a: (300, 600)})
        body = self.c.get('/api/stats?project=Alpha').get_json()
        self.assertEqual(body['summary']['estimate_error']['original']['cards'], 1)

    def test_top_cards_are_capped_at_25_with_the_rest_as_other(self):
        for i in range(27):
            self.card(f'X{i:02d}', rows=[('todo', '2026-11-10 08:00', 'api'), ('doing', '2026-11-10 09:00', 'api'), ('todo', '2026-11-10 09:01', 'api')])
        top = self.summary()['top']
        self.assertEqual(len(top), 26)
        self.assertEqual([t['title'] for t in top[:2]], ['A', 'B'])
        self.assertEqual((top[-1]['title'], top[-1]['id'], top[-1]['minutes'], top[-1]['cards']), ('Other', None, 4, 4))
        self.assertEqual(sum(t['minutes'] for t in top), self.summary()['total_minutes'])

    def test_hiding_empty_buckets_keeps_every_minute(self):
        shown = self.summary()
        self.assertEqual((len(shown['buckets']), shown['hide_empty'], shown['hidden_buckets']), (8, False, 0))
        hidden = self.summary(hide_empty=True)
        got = [(b['start'], b['minutes']) for b in hidden['buckets']]
        self.assertEqual(got, [('2026-11-02', 180), ('2026-11-03', 120), ('2026-11-04', 120), ('2026-11-09', 60)])   # 11-05..11-08 are empty
        self.assertEqual((hidden['hide_empty'], hidden['hidden_buckets']), (True, 4))
        self.assertEqual(sum(m for _, m in got), hidden['total_minutes'])        # nothing is moved or dropped
        by = {s['title']: s['minutes'] for s in hidden['series']}
        self.assertEqual((by['A'], by['B']), ([180, 120, 120, 0], [0, 0, 0, 60]))   # the stacks drop the same buckets

    def test_a_day_with_only_seconds_of_work_counts_as_empty_when_hiding(self):
        cid = self.card('Blip', rows=[('todo', '2026-11-01 08:00', 'api')])
        with db.write() as conn:       # 13 seconds in 'doing' on 11-06: rounds to 0 min, so the bar would be invisible
            for col, at in (('doing', '2026-11-06T19:01:37Z'), ('done', '2026-11-06T19:01:50Z')):
                conn.execute('INSERT INTO card_history (card_id, from_column, to_column, at, source) VALUES (?,?,?,?,?)', (cid, None, col, at, 'api'))
        shown = {b['start']: b['minutes'] for b in self.summary()['buckets']}
        self.assertEqual(shown['2026-11-06'], 0)                                   # visible when empties are shown
        hidden = self.summary(hide_empty=True)
        self.assertNotIn('2026-11-06', [b['start'] for b in hidden['buckets']])
        self.assertEqual(hidden['hidden_buckets'], 4)                              # 11-05..11-08, the blip day included

    def test_empty_weeks_and_months_are_hidden_too(self):
        self.card('Old', rows=[('todo', '2026-10-01 08:00', 'api'), ('doing', '2026-10-12 09:00', 'api'), ('todo', '2026-10-12 10:00', 'api')])
        weeks = self.summary(bucket='week')
        self.assertEqual([b['start'] for b in weeks['buckets']], ['2026-10-12', '2026-10-19', '2026-10-26', '2026-11-02', '2026-11-09'])
        weeks = self.summary(bucket='week', hide_empty=True)
        self.assertEqual([(b['start'], b['minutes']) for b in weeks['buckets']], [('2026-10-12', 60), ('2026-11-02', 420), ('2026-11-09', 60)])
        self.assertEqual(weeks['hidden_buckets'], 2)
        months = self.summary(bucket='month', hide_empty=True)
        self.assertEqual([(b['label'], b['minutes']) for b in months['buckets']], [('2026-10', 60), ('2026-11', 480)])
        self.assertEqual(months['hidden_buckets'], 0)
        out = self.get('/api/project-summary?project=Alpha&bucket=week&hide_empty=true')
        self.assertEqual((out['hide_empty'], out['hidden_buckets']), (True, 2))
        self.assertNotIn('hide_non_working', out)               # the working-hours setting plays no part

    def test_series_stack_each_card_into_the_bar_height(self):
        out = self.summary()
        by = {s['title']: s['minutes'] for s in out['series']}
        self.assertEqual([s['title'] for s in out['series']], ['A', 'B'])        # the donut's cards, biggest first; D has no time
        self.assertEqual(by['A'], [180, 120, 120, 0, 0, 0, 0, 0])
        self.assertEqual(by['B'], [0, 0, 0, 0, 0, 0, 0, 60])
        self.assertEqual([a + b for a, b in zip(by['A'], by['B'])], [b['minutes'] for b in out['buckets']])
        week = {s['title']: s['minutes'] for s in self.summary(bucket='week')['series']}
        self.assertEqual((week['A'], week['B']), ([420, 0], [0, 60]))

    def test_series_beyond_the_top_25_are_one_other_series_and_survive_hiding_empty_days(self):
        for i in range(27):
            self.card(f'X{i:02d}', rows=[('todo', '2026-11-07 08:00', 'api'), ('doing', '2026-11-07 09:00', 'api'), ('todo', '2026-11-07 09:01', 'api')])
        out = self.summary(hide_empty=True)
        self.assertEqual([b['start'] for b in out['buckets']], ['2026-11-02', '2026-11-03', '2026-11-04', '2026-11-07', '2026-11-09'])
        self.assertEqual(len(out['series']), 26)
        other = out['series'][-1]
        self.assertEqual((other['title'], other['id']), ('Other', None))
        self.assertEqual(other['minutes'], [0, 0, 0, 4, 0])   # 29 cards in all minus 25 shown, worked on 11-07
        for i, b in enumerate(out['buckets']):
            self.assertAlmostEqual(sum(s['minutes'][i] for s in out['series']), b['minutes'], delta=3)   # rounding only
        self.assertEqual(sum(sum(s['minutes']) for s in out['series']), out['total_minutes'])

    def sprints_with_work(self):
        """Two closed sprints: C1 (10-26..10-30) holds a new Alpha card G (doing 10-27 09:00-11:00, 120 min); C2
        (11-02..11-06) holds A (420 min). B (11-09) and the Beta card are in no sprint."""
        with db.write() as conn:
            for sid, name, start, end, closed in (('c1', 'Early', '2026-10-26', '2026-10-30', '2026-10-31T00:00:00Z'),
                                                  ('c2', 'Later', '2026-11-02', '2026-11-06', '2026-11-07T00:00:00Z')):
                conn.execute("INSERT INTO sprints (id, name, start_date, end_date, state, started_at, closed_at) VALUES (?,?,?,?,'closed',?,?)",
                             (sid, name, start, end, start + 'T00:00:00Z', closed))
        self.g = self.card('G', rows=[('todo', '2026-10-26 08:00', 'api'), ('doing', '2026-10-27 09:00', 'api'), ('todo', '2026-10-27 11:00', 'api')])
        with db.write() as conn:
            for cid, sid, at in ((self.g, 'c1', '2026-10-26T08:00:00Z'), (self.a, 'c2', '2026-11-01T08:00:00Z')):
                conn.execute('INSERT INTO card_sprint_history (card_id, from_sprint, to_sprint, at, source) VALUES (?,?,?,?,?)', (cid, None, sid, at, 'api'))
                conn.execute('UPDATE cards SET sprint_id = ? WHERE id = ?', (sid, cid))

    def test_cards_carry_their_sprint_and_the_sprints_come_in_the_order_they_are_worked(self):
        self.sprints_with_work()
        out = self.summary()
        cards = {c['title']: c for c in out['cards']}
        self.assertEqual((cards['A']['sprint'], cards['A']['sprint_id']), ('Later', 'c2'))
        self.assertEqual((cards['G']['sprint'], cards['G']['sprint_id']), ('Early', 'c1'))
        self.assertIsNone(cards['B']['sprint_id'])
        self.assertEqual([(s['id'], s['name'], s['state']) for s in out['sprints']], [('c2', 'Later', 'closed'), ('c1', 'Early', 'closed')])   # closed: newest first

    def test_all_sprints_time_by_project_is_the_sum_of_the_sprints(self):
        self.sprints_with_work()
        with db.read() as conn:
            per = {s: {r['project']: r['minutes'] for r in db.sprint_burnup(conn, s, now=self.NOW)['by_project']} for s in ('c1', 'c2')}
            allsp = db.time_by_project_all_sprints(conn, now=self.NOW)
        self.assertEqual(per, {'c1': {'Alpha': 120}, 'c2': {'Alpha': 420}})
        self.assertEqual(allsp['sprints'], 2)
        self.assertEqual([(r['project'], r['minutes'], r['color']) for r in allsp['by_project']], [('Alpha', 540, '#112233')])   # B and Beta were in no sprint
        self.assertEqual(self.get('/api/sprints/time-by-project')['by_project'][0]['minutes'], 540)

    def test_hours_by_sprint_are_each_sprints_total_and_add_up_to_the_all_sprints_total(self):
        self.sprints_with_work()
        with db.write() as conn:       # a started sprint that tracked nothing, and a planned one that has not started
            conn.execute("INSERT INTO sprints (id, name, start_date, end_date, state, started_at) VALUES ('c0','Before','2026-10-19','2026-10-23','closed','2026-10-19T00:00:00Z')")
            conn.execute("INSERT INTO sprints (id, name, end_date, state) VALUES ('p1','Planned','2026-12-31','planned')")
        with db.read() as conn:
            out = db.hours_by_sprint(conn, now=self.NOW)
            per = {s: db.sprint_burnup(conn, s, now=self.NOW)['total_minutes'] for s in ('c0', 'c1', 'c2')}
            allsp = db.time_by_project_all_sprints(conn, now=self.NOW)
        self.assertEqual([(r['id'], r['minutes']) for r in out['sprints']], [('c0', 0), ('c1', 120), ('c2', 420)])   # oldest first; zero is listed
        self.assertEqual(per, {'c0': 0, 'c1': 120, 'c2': 420})
        self.assertEqual(out['total_minutes'], sum(r['minutes'] for r in allsp['by_project']))
        by = {r['id']: r for r in out['sprints']}
        self.assertEqual((by['c1']['name'], by['c1']['state'], by['c1']['start_date']), ('Early', 'closed', '2026-10-26'))
        self.assertEqual((by['c1']['cards'], by['c1']['done_cards']), (1, 0))      # G is in To Do now
        self.assertEqual((by['c0']['cards'], by['c0']['done_cards']), (0, 0))
        api = self.get('/api/sprints/hours')
        self.assertEqual([r['id'] for r in api['sprints']], ['c0', 'c1', 'c2'])
        self.assertEqual(api['total_minutes'], 540)
        self.assertEqual([(p['project'], p['minutes']) for p in by['c2']['by_project']], [('Alpha', 420)])   # the stack, per project
        self.assertEqual(by['c0']['by_project'], [])
        self.assertNotIn('p1', [r['id'] for r in out['sprints']])      # a planned sprint is not a bar

    def test_burnup_page_has_the_sprint_hours_chart_below_the_cumulative_one(self):
        html = self.c.get('/burnup').data
        self.assertIn(b'id="buBars"', html)
        self.assertLess(html.index(b'id="buChart"'), html.index(b'id="buBars"'))
        self.assertLess(html.index(b'id="buBars"'), html.index(b'<aside class="bu-summary"'))

    def test_a_card_moved_between_sprints_is_not_counted_twice(self):
        self.sprints_with_work()
        with db.write() as conn:       # G moves from C1 to C2 on 10-28: its 10-27 work stays in C1, nothing is added in C2
            conn.execute('INSERT INTO card_sprint_history (card_id, from_sprint, to_sprint, at, source) VALUES (?,?,?,?,?)',
                         (self.g, 'c1', 'c2', '2026-10-28T08:00:00Z', 'api'))
            conn.execute("UPDATE cards SET sprint_id = 'c2' WHERE id = ?", (self.g,))
        with db.read() as conn:
            self.assertEqual(db.time_by_project_all_sprints(conn, now=self.NOW)['by_project'][0]['minutes'], 540)

    def test_a_project_without_work_has_no_buckets(self):
        out = self.summary(project='Nothing here')
        self.assertEqual((out['first'], out['buckets'], out['top'], out['cards'], out['total_minutes']), (None, [], [], [], 0))

    def test_endpoint(self):
        out = self.get('/api/project-summary?project=Alpha&bucket=week')
        self.assertEqual((out['project'], out['color'], out['bucket']), ('Alpha', '#112233', 'week'))
        self.assertEqual(self.c.get('/api/project-summary').status_code, 400)
        self.assertEqual(self.c.get('/api/project-summary?project=Alpha&bucket=year').status_code, 400)

    def test_page_has_the_project_section(self):
        html = self.c.get('/projectsummary').data
        self.assertIn(b'id="buProjSel"', html)
        self.assertIn(b'data-bucket="week"', html)
        self.assertIn(b'id="buPie"', html)                          # the sprint's time-by-project donut lives here too
        self.assertIn(b'id="psAll"', html)                          # "Show data from all sprints"
        self.assertIn(b'Show data from all sprints', html)
        burnup = self.c.get('/burnup').data
        self.assertNotIn(b'buProjSel', burnup)
        self.assertNotIn(b'id="buPie"', burnup)
        self.assertLess(burnup.index(b'id="buChart"'), burnup.index(b'id="buCardsSection"'))   # time per card sits to the right
        self.assertIn(b'<aside class="bu-summary" aria-label="Time per card">', burnup)
        for page in ('/', '/sprints', '/burnup', '/projectsummary', '/settings'):
            self.assertIn(b'href="/projectsummary"' if page != '/projectsummary' else b'Projects', self.c.get(page).data)
        js = self.c.get('/static/projectsummary.js').get_data(as_text=True)
        self.assertIn('onClick: (_e, els) => { if (els.length) pickProject(', js)        # donut slices select the project
        self.assertIn('onClick: (_e, item) => pickProject(', js)                         # so do legend items
        self.assertIn("a.href = `/card/${encodeURIComponent(c.id)}`", js)                 # each card title links to its page
        self.assertIn("label: 'Status'", js)                                              # was "Column"
        self.assertIn("label: 'Work hours'", js)                                          # right of Work minutes
        self.assertLess(js.index("label: 'Work minutes'"), js.index("label: 'Work hours'"))
        self.assertIn("function renderProjTable()", js)
        self.assertIn("'bu-group-btn'", js)                                               # the card table folds by sprint
        self.assertIn("$('psSprint').disabled = all", js)                                 # all sprints disables the dropdown
        self.assertIn("Hours worked", js)                                                 # hours axis on the right of the bars
        self.assertIn("position: 'right'", js)
        self.assertIn("stacked: true", js)                                                # bars stack the cards
        self.assertIn("localStorage.setItem(DONUT_KEY", js)                               # the hide-donut choice is kept
        self.assertIn(b'id="buProjDonutBtn"', html)
        self.assertIn("projSort = { key: 'completed', dir: 'desc' }", js)      # the card table sorts, newest completion first


class CardTagTests(Base):
    def call(self, name, **arguments):
        r = self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                       'params': {'name': name, 'arguments': arguments}})
        result = r.get_json()['result']
        self.assertFalse(result['isError'], result)
        return result.get('structuredContent')

    def test_cards_start_with_no_tags(self):
        self.assertEqual(self.get('/api/card/t1')['tags'], [])
        self.assertTrue(all(c['tags'] == [] for c in self.get('/api/cards')['cards']))

    def test_tags_are_cleaned_lower_cased_and_deduplicated(self):
        card = self.put('t1', tags=['  Bug ', 'bug', 'Estimate  Pilot', '', 'BUG', 'x' * 60])
        self.assertEqual(card['tags'], ['bug', 'estimate pilot', 'x' * 40])
        self.assertEqual(self.put('t1', tags='a, B ,a')['tags'], ['a', 'b'])      # a comma-separated string works too
        self.assertEqual(len(self.put('t1', tags=['t%d' % i for i in range(30)])['tags']), 20)

    def test_a_json_array_string_is_read_as_the_array(self):
        self.assertEqual(perkan._clean_tags('["estimate-pilot"]'), ['estimate-pilot'])
        self.assertEqual(perkan._clean_tags(' ["a", "B", "a"] '), ['a', 'b'])
        self.assertEqual(perkan._clean_tags('a, b'), ['a', 'b'])
        self.assertEqual(perkan._clean_tags('[broken'), ['[broken'])            # not valid JSON: plain text, one tag
        self.assertEqual(perkan._clean_tags('[]'), [])
        self.assertEqual(perkan._clean_tags('{"a": 1}'), ['{"a": 1}'])          # only arrays are unpacked
        card = self.post(title='x', tags='["estimate-pilot"]')                   # through the API, as the MCP client sent it
        self.assertEqual(card['tags'], ['estimate-pilot'])
        self.assertEqual(self.put(card['id'], tags='["x", "y"]')['tags'], ['x', 'y'])

    def test_mcp_create_card_accepts_tags_sent_as_a_string(self):
        self.assertEqual(self.call('create_card', title='m', tags='["x"]')['tags'], ['x'])

    def test_update_without_tags_keeps_them_and_empty_list_clears(self):
        self.put('t1', tags=['keep'])
        self.assertEqual(self.put('t1', title='Renamed')['tags'], ['keep'])
        self.assertEqual(self.put('t1', tags=[])['tags'], [])

    def test_create_card_with_tags_and_board_shows_them(self):
        card = self.post(title='tagged', tags=['Spike', 'customer-facing'])
        self.assertEqual(card['tags'], ['spike', 'customer-facing'])
        on_board = [c for col in self.get('/api/board')['columns'] for c in col['cards'] if c['id'] == card['id']][0]
        self.assertEqual(on_board['tags'], ['spike', 'customer-facing'])

    def test_list_cards_filters_by_tag_case_insensitively(self):
        self.put('t1', tags=['bug', 'a'])
        self.put('d1', tags=['bug'])
        self.put('t2', tags=['other'])
        self.assertEqual([c['id'] for c in self.get('/api/cards?tag=BUG')['cards']], ['t1', 'd1'])
        self.assertEqual(self.get('/api/cards?tag=bug&column=todo')['total'], 1)
        self.assertEqual(self.get('/api/cards?tag=nothing')['cards'], [])

    def test_mcp_tools_carry_tags(self):
        card = self.call('create_card', title='via mcp', tags=['Pilot'])
        self.assertEqual(card['tags'], ['pilot'])
        self.call('update_card', id='t1', tags=['pilot', 'x'])
        self.assertEqual(sorted(c['id'] for c in self.call('list_cards', tag='pilot')['cards']),
                         sorted([card['id'], 't1']))
        self.assertEqual([c['id'] for c in self.call('list_cards', tag='x')['cards']], ['t1'])
        tools = {t['name']: t for t in self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
                 .get_json()['result']['tools']}
        for name in ('create_card', 'update_card'):
            self.assertIn('tags', tools[name]['inputSchema']['properties'])
        self.assertIn('tag', tools['list_cards']['inputSchema']['properties'])

    def test_tags_survive_export_import_merge_and_delete(self):
        self.put('t1', tags=['keep', 'me'])
        exported = self.c.get('/api/board/export').data
        self.assertEqual([c for col in json.loads(exported)['columns'] for c in col['cards'] if c['id'] == 't1'][0]['tags'],
                         ['keep', 'me'])
        self.put('t1', tags=[])
        r = self.c.post('/api/board/import', data={'file': (io.BytesIO(exported), 'f.json'), 'mode': 'replace'},
                        content_type='multipart/form-data')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(self.get('/api/card/t1')['tags'], ['keep', 'me'])
        r = self.c.post('/api/board/import', data={'mode': 'merge', 'file': (io.BytesIO(b'{"columns": []}'), 'b.json')},
                        content_type='multipart/form-data')
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(self.get('/api/card/t1')['tags'], ['keep', 'me'])
        self.assertEqual(self.c.delete('/api/card/t1').status_code, 200)
        with db.read() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM card_tags WHERE card_id = 't1'").fetchone()[0], 0)

    def test_v17_database_gains_tags_and_keeps_its_cards(self):
        import sqlite3
        import subprocess
        d = tempfile.mkdtemp(prefix='perkan-v17-')
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        prefix = "import os; os.environ['PERKAN_DATA_DIR']=%r; import sys; sys.path.insert(0,%r); import app, db, json\n" % (d, root)
        subprocess.run([sys.executable, '-c', prefix + "c=app.app.test_client(); c.post('/api/card', json={'title': 'old card'})"],
                       check=True)
        conn = sqlite3.connect(os.path.join(d, 'perkan.db'))
        conn.execute('DROP TABLE card_tags')                                      # added in v18
        conn.execute('PRAGMA user_version = 17')
        conn.commit()
        conn.close()
        out = subprocess.run([sys.executable, '-c', prefix + "c=app.app.test_client()\n"
                              "print(json.dumps([[x['title'], x['tags']] for x in c.get('/api/cards').get_json()['cards']]))\n"
                              "print(db._connect().execute('PRAGMA user_version').fetchone()[0])"],
                             capture_output=True, text=True, check=True).stdout.split('\n')
        self.assertEqual(json.loads(out[0]), [['old card', []]])                  # card kept, no tags
        self.assertEqual(out[1], str(db.SCHEMA_VERSION))

    def test_migration_backs_up_the_database_first_and_only_then(self):
        import glob
        import sqlite3
        import subprocess
        d = tempfile.mkdtemp(prefix='perkan-backup-')
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        prefix = "import os; os.environ['PERKAN_DATA_DIR']=%r; import sys; sys.path.insert(0,%r); import app, db, json\n" % (d, root)
        run = lambda code: subprocess.run([sys.executable, '-c', prefix + code], capture_output=True, text=True, check=True)
        run("app.app.test_client().post('/api/card', json={'title': 'kept'})")        # a current-version database
        self.assertEqual(glob.glob(os.path.join(d, 'perkan.db.before-*')), [])         # no migration, no backup
        run("app.app.test_client().get('/api/cards')")                                  # a second start: still none
        self.assertEqual(glob.glob(os.path.join(d, 'perkan.db.before-*')), [])
        conn = sqlite3.connect(os.path.join(d, 'perkan.db'))
        conn.execute('DROP TABLE card_tags')                                           # make it a v17 database
        conn.execute('PRAGMA user_version = 17')
        conn.commit()
        conn.close()
        run("app.app.test_client().get('/api/cards')")                                  # this start migrates
        backups = glob.glob(os.path.join(d, 'perkan.db.before-v17-*'))
        self.assertEqual(len(backups), 1)
        old = sqlite3.connect(backups[0])                                               # the copy is the pre-migration file
        self.assertEqual(old.execute('PRAGMA user_version').fetchone()[0], 17)
        self.assertEqual(old.execute("SELECT COUNT(*) FROM cards WHERE title = 'kept'").fetchone()[0], 1)
        self.assertEqual(old.execute("SELECT COUNT(*) FROM sqlite_master WHERE name = 'card_tags'").fetchone()[0], 0)
        old.close()
        migrated = sqlite3.connect(os.path.join(d, 'perkan.db'))
        self.assertEqual(migrated.execute('PRAGMA user_version').fetchone()[0], db.SCHEMA_VERSION)
        migrated.close()
        run("app.app.test_client().get('/api/cards')")                                  # and not again afterwards
        self.assertEqual(len(glob.glob(os.path.join(d, 'perkan.db.before-*'))), 1)

    def test_sprints_page_refreshes_itself_and_leaves_open_dialogs_alone(self):
        # Smoke check only: the behaviour (repaint on change, skip while busy, keep the scroll) is tested in
        # jsdom by tests/js/sprints.test.js. This just proves the timer and the board rule it mirrors are wired.
        js = self.c.get('/static/sprints.js').data.decode()
        self.assertIn('setInterval(autoRefresh, AUTO_REFRESH_INTERVAL_MS)', js)
        self.assertIn('AUTO_REFRESH_INTERVAL_MS = 15000', js)                      # the board's interval
        self.assertIn("document.addEventListener('visibilitychange'", js)         # catch up when it shows again
        app_js = self.c.get('/static/app.js').data.decode()
        self.assertIn('.modal:not(.hidden), .split-modal:not(.hidden)', app_js)   # the board's rule this mirrors

    def test_project_filter_lives_in_the_url_on_board_list_and_sprints(self):
        # Smoke checks only, kept on purpose: the behaviour on the board and sprints pages (read on load, write on
        # pick, remove on un-pick, drop an unknown project) is tested in jsdom by tests/js/{board,list,sprints}.test.js.
        app_js = self.c.get('/static/app.js').data.decode()
        self.assertIn("new URLSearchParams(location.search).get('project')", app_js)   # read on load
        self.assertIn("params.set('project', name)", app_js)                            # written on pick
        self.assertIn("params.delete('project')", app_js)                               # and removed on un-pick
        self.assertIn('history.replaceState(null', app_js)                              # Back is not flooded
        self.assertIn('location.pathname + (query', app_js)                             # other parameters are kept
        self.assertIn('let activeProjectFilter = readProjectParam();', app_js)          # board starts from the URL
        self.assertIn('writeProjectParam(activeProjectFilter);', app_js)                # board pick
        self.assertIn('activeProjectFilter = null;\n    writeProjectParam(null);', app_js)  # unknown name dropped
        for page in ('/', '/sprints'):                                         # each page loads app.js first
            html = self.c.get(page).data.decode()
            self.assertIn('/static/app.js', html, page)

    def test_pages_show_and_edit_tags(self):
        self.assertIn(b'tag-chip', self.c.get('/static/style.css').data)
        app_js = self.c.get('/static/app.js').data.decode()
        self.assertIn('tagChipsHtml(card.tags)', app_js)                           # board card chips
        shared = self.c.get('/static/cardshared.js').data.decode()
        self.assertGreaterEqual(shared.count('parseTags('), 3)                     # saved and duplicated, from the shared module
        self.assertIn('tags: tags.value', self.c.get('/static/card.js').data.decode())
        self.assertIn("'tag-chip'", self.c.get('/static/sprints.js').data.decode())
        card_js = self.c.get('/static/card.js').data.decode()
        self.assertIn("'cpTags'", card_js)


class CardEstimateTests(Base):
    def mcp_raw(self, name, **arguments):
        r = self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                       'params': {'name': name, 'arguments': arguments}})
        return r.get_json()['result']

    def call(self, name, **arguments):
        result = self.mcp_raw(name, **arguments)
        self.assertFalse(result['isError'], result)
        return result.get('structuredContent')

    def try_put(self, card_id, **body):
        return self.c.put(f'/api/card/{card_id}', json=body)

    def start_sprint_with(self, *card_ids):
        with db.write() as conn:
            sid = db.create_sprint(conn, '2999-01-01')
            for cid in card_ids:
                db.set_card_sprint(conn, cid, sid)
            return sid

    def start(self, sid):
        with db.write() as conn:
            db.start_sprint(conn, sid)

    def test_cards_start_with_no_estimates(self):
        card = self.get('/api/card/t1')
        for key in ('original_estimate', 'final_estimate', 'estimate_source', 'estimate', 'original_locked'):
            self.assertNotIn(key, card)

    def test_backlog_card_takes_both_estimates_and_the_final_defaults_to_human(self):
        card = self.put('t1', original_estimate=60, final_estimate=90)
        self.assertEqual((card['original_estimate'], card['final_estimate'], card['estimate_source']), (60, 90, 'human'))
        self.assertEqual(self.put('t1', original_estimate=45)['original_estimate'], 45)   # still editable
        self.assertNotIn('original_locked', self.get('/api/card/t1'))

    def test_working_figure_is_the_final_estimate_else_the_original(self):
        self.assertEqual(self.put('t1', original_estimate=60)['estimate'], 60)
        self.assertEqual(self.put('t1', final_estimate=90)['estimate'], 90)
        card = self.put('t1', final_estimate=None)
        self.assertEqual((card['estimate'], card['original_estimate']), (60, 60))
        self.assertNotIn('final_estimate', card)
        self.assertNotIn('estimate_source', card)
        self.assertEqual(self.get('/api/cards')['cards'][0]['estimate'], 60)            # list_cards carries it too

    def test_estimates_are_whole_non_negative_minutes(self):
        for bad in (-1, 1.5, 'abc', True, '2.5'):
            r = self.try_put('t1', original_estimate=bad)
            self.assertEqual(r.status_code, 400, (bad, r.data))
            r = self.try_put('t1', final_estimate=bad)
            self.assertEqual(r.status_code, 400, (bad, r.data))
        self.assertEqual(self.put('t1', original_estimate='30')['original_estimate'], 30)   # strings from clients
        self.assertEqual(self.put('t1', original_estimate=0)['original_estimate'], 0)       # zero is an estimate
        self.assertNotIn('original_estimate', self.put('t1', original_estimate=''))         # empty clears
        self.assertEqual(self.try_put('t1', final_estimate=5, estimate_source='robot').status_code, 400)
        self.assertEqual(self.try_put('t1', estimate_source='laya').status_code, 400)       # no final to attribute

    def test_estimate_source_is_stored_with_the_final_estimate(self):
        card = self.put('t1', final_estimate=30, estimate_source='laya')
        self.assertEqual(card['estimate_source'], 'laya')
        card = self.put('t1', estimate_source='human')                                      # change who set it
        self.assertEqual((card['final_estimate'], card['estimate_source']), (30, 'human'))
        self.assertEqual(self.put('t1', title='renamed')['estimate_source'], 'human')       # other edits keep it
        self.assertEqual(self.put('t1', final_estimate=40)['estimate_source'], 'human')     # a new value without a source

    def test_card_history_names_who_set_the_final_estimate(self):
        def history(card_id):
            return self.get(f'/api/card/{card_id}/history')['estimates']
        self.assertNotIn('estimate_source', history('t1'))                                  # no final estimate, no source
        for source in ('ai', 'laya', 'human'):
            self.put('t1', final_estimate=30, estimate_source=source)
            self.assertEqual(history('t1')['estimate_source'], source)
            self.assertEqual(self.call('get_card_history', id='t1')['estimates']['estimate_source'], source)
        self.put('t1', final_estimate=None)
        self.assertNotIn('estimate_source', history('t1'))
        import mcp_server
        self.assertIn('estimate_source', next(t for t in mcp_server.TOOLS if t[0] == 'get_card_history')[1])

    def test_estimate_source_ai_sits_beside_human_and_laya(self):
        self.put('t1', final_estimate=30, estimate_source='ai')
        self.put('t2', final_estimate=45)                                                   # by hand: still human
        self.assertEqual(self.get('/api/card/t1')['estimate_source'], 'ai')
        self.assertEqual(self.get('/api/card/t2')['estimate_source'], 'human')
        cards = {c['id']: c for c in self.get('/api/cards')['cards']}
        self.assertEqual((cards['t1']['estimate_source'], cards['t2']['estimate_source']), ('ai', 'human'))
        r = self.try_put('t3', final_estimate=5, estimate_source='robot')
        self.assertIn('human, laya or ai', r.get_json()['error'])
        card = self.put('t1', final_estimate=None)                                          # cleared with the final estimate
        self.assertNotIn('estimate_source', card)
        self.assertEqual(self.post(title='new', final_estimate=20, estimate_source='ai')['estimate_source'], 'ai')
        self.assertEqual(self.call('update_card', id='t3', final_estimate=15, estimate_source='ai')['estimate_source'], 'ai')
        with db.write() as conn:
            conn.execute("UPDATE cards SET estimate_source = 'ai' WHERE id = 't3'")
        exported = self.c.get('/api/board/export').data
        with db.write() as conn:
            conn.execute("UPDATE cards SET final_estimate = NULL, estimate_source = NULL WHERE id = 't3'")
        r = self.c.post('/api/board/import', data={'file': (io.BytesIO(exported), 'f.json'), 'mode': 'replace'},
                        content_type='multipart/form-data')
        self.assertEqual(r.status_code, 200, r.data)
        card = self.get('/api/card/t3')
        self.assertEqual((card['final_estimate'], card['estimate_source']), (15, 'ai'))

    def test_planned_sprint_card_is_still_editable(self):
        sid = self.start_sprint_with('t1')
        self.assertEqual(self.put('t1', original_estimate=60)['original_estimate'], 60)
        self.assertEqual(self.put('t1', original_estimate=80)['original_estimate'], 80)
        self.assertNotIn('original_locked', self.get('/api/card/t1'))
        self.assertTrue(sid)

    def test_starting_the_sprint_locks_every_card_in_it(self):
        sid = self.start_sprint_with('t1', 't2')
        self.put('t1', original_estimate=60)
        self.start(sid)
        for cid in ('t1', 't2'):
            self.assertTrue(self.get(f'/api/card/{cid}')['original_locked'], cid)
        self.assertFalse(self.get('/api/card/t3').get('original_locked'))                  # not in the sprint
        r = self.try_put('t1', original_estimate=90)
        self.assertEqual(r.status_code, 409, r.data)
        self.assertIn('locked', r.get_json()['error'])
        r = self.try_put('t2', original_estimate=15)                                        # locked while still empty
        self.assertEqual(r.status_code, 409, r.data)
        self.assertEqual(self.get('/api/card/t1')['original_estimate'], 60)

    def test_adding_a_card_to_the_active_sprint_locks_it_even_after_it_leaves(self):
        sid = self.start_sprint_with()
        self.start(sid)
        self.put('t1', original_estimate=60)
        self.put('t1', sprint='active')
        self.assertTrue(self.get('/api/card/t1')['original_locked'])
        self.assertEqual(self.try_put('t1', original_estimate=70).status_code, 409)
        self.put('t1', sprint='backlog')                                                    # moved out afterwards
        card = self.get('/api/card/t1')
        self.assertNotIn('sprint', card)
        self.assertTrue(card['original_locked'])
        self.assertEqual(self.try_put('t1', original_estimate=70).status_code, 409)
        self.assertEqual(self.try_put('t1', original_estimate=None).status_code, 409)       # clearing is a change too
        self.assertEqual(self.get('/api/card/t1')['original_estimate'], 60)

    def test_a_locked_original_survives_the_sprint_closing(self):
        sid = self.start_sprint_with('t1')
        self.put('t1', original_estimate=60)
        self.start(sid)
        with db.write() as conn:
            db.complete_sprint(conn, sid, unfinished='backlog')
        self.assertEqual(self.try_put('t1', original_estimate=5).status_code, 409)

    def test_final_estimate_stays_editable_when_the_original_is_locked(self):
        sid = self.start_sprint_with('t1')
        self.start(sid)
        self.assertEqual(self.put('t1', final_estimate=120)['final_estimate'], 120)
        self.assertEqual(self.put('t1', final_estimate=30, estimate_source='laya')['estimate_source'], 'laya')

    def test_resending_the_unchanged_original_on_a_locked_card_is_fine(self):
        sid = self.start_sprint_with('t1')
        self.put('t1', original_estimate=60)
        self.start(sid)
        self.assertEqual(self.put('t1', original_estimate=60, title='same')['title'], 'same')   # what the pages send

    def test_create_card_takes_estimates_and_locks_in_the_active_sprint(self):
        card = self.post(title='new', original_estimate=45, final_estimate=60)
        self.assertEqual((card['original_estimate'], card['final_estimate']), (45, 60))
        self.assertNotIn('original_locked', card)
        self.assertEqual(self.c.post('/api/card', json={'title': 'bad', 'original_estimate': -5}).status_code, 400)
        self.start(self.start_sprint_with())
        card = self.post(title='in sprint', sprint='active', original_estimate=20)
        self.assertEqual(card['original_estimate'], 20)
        self.assertTrue(card['original_locked'])

    def test_change_sprint_and_original_in_one_call_applies_the_original_first(self):
        self.start(self.start_sprint_with())
        card = self.put('t1', sprint='active', original_estimate=25)
        self.assertEqual(card['original_estimate'], 25)
        self.assertTrue(card['original_locked'])

    def test_board_carries_the_estimates(self):
        self.put('t1', original_estimate=60, final_estimate=90)
        board = self.get('/api/board')
        card = next(c for col in board['columns'] for c in col['cards'] if c['id'] == 't1')
        self.assertEqual((card['original_estimate'], card['final_estimate'], card['estimate']), (60, 90, 90))

    def test_estimates_and_lock_survive_export_import_and_merge(self):
        sid = self.start_sprint_with('t1')
        self.put('t1', original_estimate=60, final_estimate=30, estimate_source='laya')
        self.start(sid)
        exported = self.c.get('/api/board/export').data
        t1 = [c for col in json.loads(exported)['columns'] for c in col['cards'] if c['id'] == 't1'][0]
        self.assertEqual((t1['original_estimate'], t1['final_estimate'], t1['estimate_source'], t1['original_locked']),
                         (60, 30, 'laya', True))
        with db.write() as conn:
            conn.execute("UPDATE cards SET original_estimate = NULL, final_estimate = NULL, estimate_source = NULL, "
                         "original_locked = 0 WHERE id = 't1'")
        for mode in ('replace', 'merge'):
            r = self.c.post('/api/board/import', data={'file': (io.BytesIO(exported), 'f.json'), 'mode': mode},
                            content_type='multipart/form-data')
            self.assertEqual(r.status_code, 200, r.data)
            card = self.get('/api/card/t1')
            self.assertEqual((card['original_estimate'], card['final_estimate'], card['estimate_source'],
                              card['original_locked']), (60, 30, 'laya', True), mode)

    def test_mcp_tools_carry_estimates_and_report_the_lock(self):
        tools = {t['name']: t for t in self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
                 .get_json()['result']['tools']}
        for name in ('create_card', 'update_card'):
            props = tools[name]['inputSchema']['properties']
            for key in ('original_estimate', 'final_estimate', 'estimate_source'):
                self.assertIn(key, props, (name, key))
        for name in ('get_board', 'list_cards', 'create_card', 'update_card'):
            self.assertIn('estimate', tools[name]['description'], name)
        card = self.call('create_card', title='via mcp', original_estimate=30)
        self.assertEqual(self.call('update_card', id=card['id'], final_estimate=45)['estimate'], 45)
        self.start(self.start_sprint_with(card['id']))
        result = self.mcp_raw('update_card', id=card['id'], original_estimate=99)
        self.assertTrue(result['isError'], result)
        self.assertIn('locked', json.dumps(result))
        self.assertEqual(self.call('list_cards', query='via mcp')['cards'][0]['original_estimate'], 30)

    def test_v18_database_gains_the_estimate_columns_and_keeps_its_cards(self):
        import sqlite3
        import subprocess
        d = tempfile.mkdtemp(prefix='perkan-v18-')
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        prefix = "import os; os.environ['PERKAN_DATA_DIR']=%r; import sys; sys.path.insert(0,%r); import app, db, json\n" % (d, root)
        subprocess.run([sys.executable, '-c', prefix + "c=app.app.test_client(); c.post('/api/card', json={'title': 'old card'})"],
                       check=True)
        conn = sqlite3.connect(os.path.join(d, 'perkan.db'))
        for col in ('original_estimate', 'final_estimate', 'estimate_source', 'original_locked'):
            conn.execute('ALTER TABLE cards DROP COLUMN %s' % col)                  # added in v19
        conn.execute('PRAGMA user_version = 18')
        conn.commit()
        conn.close()
        out = subprocess.run([sys.executable, '-c', prefix + "c=app.app.test_client()\n"
                              "print(json.dumps([[x['title'], sorted(k for k in x if 'estimate' in k or 'locked' in k)] "
                              "for x in c.get('/api/cards').get_json()['cards']]))\n"
                              "print(db._connect().execute('PRAGMA user_version').fetchone()[0])\n"
                              "r=c.put('/api/card/' + c.get('/api/cards').get_json()['cards'][0]['id'], json={'original_estimate': 15})\n"
                              "print(r.status_code, r.get_json()['original_estimate'])"],
                             capture_output=True, text=True, check=True).stdout.split('\n')
        self.assertEqual(json.loads(out[0]), [['old card', []]])                    # card kept, no estimates
        self.assertEqual(out[1], str(db.SCHEMA_VERSION))
        self.assertEqual(out[2], '200 15')                                           # and the new columns work

    def test_pages_show_and_edit_both_estimates(self):
        card_js = self.c.get('/static/card.js').data.decode()
        for needle in ("'cpOriginalEstimate'", "'cpFinalEstimate'", 'orig.disabled = true', 'Locked:', 'PerkanCard.saveBody'):
            self.assertIn(needle, card_js)
        shared = self.c.get('/static/cardshared.js').data.decode()
        for needle in ('body.original_estimate', 'body.final_estimate', 'originalLocked'):
            self.assertIn(needle, shared)


class MergeCardsTests(InActiveSprint, Base):
    def merge(self, source, target, confirm=True):
        return self.c.post('/api/merge-cards', json={'source': source, 'target': target, 'confirm': confirm})

    def add_note(self, card_id, text, at):
        with db.write() as conn:
            conn.execute('INSERT INTO card_notes (card_id, at, text, source) VALUES (?,?,?,?)', (card_id, at, text, 'api'))

    def mcp(self, name, **arguments):
        r = self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                       'params': {'name': name, 'arguments': arguments}})
        return r.get_json()['result']

    def snapshot(self):
        board = self.get('/api/board?include_hidden=true')
        return [(c['id'], c['title'], c['description'], c['column_id'] if 'column_id' in c else col['id'],
                 c.get('links'), c.get('tags')) for col in board['columns'] for c in col['cards']]

    def test_description_appended_under_separator(self):
        self.put('t2', description='source text')
        self.put('t1', description='target text')
        out = self.merge('t2', 't1').get_json()
        self.assertTrue(out['merged'])
        desc = self.get('/api/card/t1')['description']
        self.assertEqual(desc, 'target text\n\n---\nMerged from: T2 (t2)\n\nsource text')

    def test_empty_target_description_and_empty_source_description(self):
        self.put('t1', description='')
        self.put('t2', description='only source')
        self.merge('t2', 't1')
        self.assertEqual(self.get('/api/card/t1')['description'], '---\nMerged from: T2 (t2)\n\nonly source')
        self.put('t3', description='keep me')
        self.put('d1', description='')
        self.merge('d1', 't3')
        self.assertEqual(self.get('/api/card/t3')['description'], 'keep me')

    def test_notes_keep_original_time_and_come_out_chronological(self):
        self.add_note('t1', 'target early', '2026-01-01T00:00:00Z')
        self.add_note('t1', 'target late', '2026-03-01T00:00:00Z')
        self.add_note('t2', 'source middle', '2026-02-01T00:00:00Z')
        self.merge('t2', 't1')
        notes = self.get('/api/card/t1/history')['notes']
        self.assertEqual([n['text'] for n in notes][:3], ['target early', 'source middle', 'target late'])
        self.assertEqual(notes[1]['at'], '2026-02-01T00:00:00Z')
        self.assertTrue(any(n['text'].startswith('Merged card T2 (t2)') for n in notes))

    def test_links_union_drops_exact_duplicate_urls(self):
        self.put('t1', links=[{'text': 'A', 'url': 'http://a'}])
        self.put('t2', links=[{'text': 'A again', 'url': 'http://a'}, {'text': 'B', 'url': 'http://b'}])
        self.merge('t2', 't1')
        self.assertEqual(self.get('/api/card/t1')['links'],
                         [{'text': 'A', 'url': 'http://a'}, {'text': 'B', 'url': 'http://b'}])

    def test_tags_union_and_cap(self):
        self.put('t1', tags=['x', 'y'])
        self.put('t2', tags=['y', 'z'])
        out = self.merge('t2', 't1').get_json()
        self.assertEqual(sorted(self.get('/api/card/t1')['tags']), ['x', 'y', 'z'])
        self.assertEqual((out['tags_added'], out['tags_dropped']), (1, []))
        self.put('t3', tags=[f'a{i}' for i in range(19)], column='doing')
        self.put('d1', tags=['b1', 'b2', 'b3'])
        out = self.merge('d1', 't3').get_json()
        self.assertEqual(len(self.get('/api/card/t3')['tags']), 20)
        self.assertEqual(out['tags_dropped'], ['b2', 'b3'])

    def test_activity_kept_with_original_timestamps_and_native_history_unchanged(self):
        self.put('t2', column='doing')
        self.put('t1', column='doing')
        before = self.get('/api/card/t1/history')
        self.merge('t2', 't1')
        after = self.get('/api/card/t1/history')
        self.assertEqual(after['history'], before['history'])           # the target's own moves and dates are untouched
        self.assertEqual((after['started_at'], after['completed_at']), (before['started_at'], before['completed_at']))
        merged = after['merged_activity']
        self.assertTrue(any(m['kind'] == 'column' and m['to'] == 'doing' and m['merged_from']['id'] == 't2'
                            for m in merged))
        self.assertEqual([m['at'] for m in merged], sorted(m['at'] for m in merged))
        self.assertNotIn('merged_activity', self.get('/api/card/t3/history'))

    def test_estimates_kept_and_source_estimates_noted(self):
        with db.write() as conn:
            conn.execute('UPDATE cards SET original_estimate = 60 WHERE id = ?', ('t1',))
            conn.execute('UPDATE cards SET original_estimate = 120, final_estimate = 150 WHERE id = ?', ('t2',))
        self.merge('t2', 't1')
        card = self.get('/api/card/t1')
        self.assertEqual((card['original_estimate'], card.get('final_estimate')), (60, None))
        notes = [n['text'] for n in self.get('/api/card/t1/history')['notes']]
        self.assertTrue(any('original estimate 120 min' in n and 'final estimate 150 min' in n for n in notes))

    def test_target_own_data_unchanged(self):
        self.put('t1', title='Keep this title')
        before = self.get('/api/card/t1')
        self.merge('t2', 't1')
        after = self.get('/api/card/t1')
        for key in ('title', 'column', 'sprint', 'order', 'project', 'original_estimate'):
            self.assertEqual(after.get(key), before.get(key), key)

    def test_source_gone_everywhere_and_counts_consistent(self):
        total = self.get('/api/cards?include_hidden=true')['total']
        self.merge('t2', 't1')
        self.assertEqual(self.c.get('/api/card/t2').status_code, 404)
        self.assertNotIn('t2', self.global_ids())
        self.assertNotIn('t2', self.ids('todo'))
        self.assertEqual(self.get('/api/cards?include_hidden=true')['total'], total - 1)
        with db.read() as conn:
            for table in ('card_notes', 'card_history', 'card_sprint_history', 'card_merged_activity'):
                self.assertEqual(conn.execute(f'SELECT COUNT(*) FROM {table} WHERE card_id = ?', ('t2',)).fetchone()[0], 0)
        self.assert_invariants()

    def test_preview_changes_nothing(self):
        before = self.snapshot()
        r = self.merge('t2', 't1', confirm=False)
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        self.assertFalse(body['merged'])
        self.assertTrue(body['confirmation_required'])
        self.assertEqual(body['preview']['source']['id'], 't2')
        self.assertEqual(self.snapshot(), before)
        r = self.c.post('/api/merge-cards', json={'source': 't2', 'target': 't1'})   # confirm left out
        self.assertFalse(r.get_json()['merged'])
        self.assertEqual(self.snapshot(), before)

    def test_failures_change_nothing(self):
        before = self.snapshot()
        cases = [(('t1', 't1'), 400), (('t1', 'd1'), 409), (('nope', 't1'), 404), (('t1', 'nope'), 404), ((None, 't1'), 400), (('t1', ''), 400)]
        for (src, tgt), status in cases:
            r = self.merge(src, tgt)
            self.assertEqual(r.status_code, status, (src, tgt, r.data))
            self.assertIn('error', r.get_json())
            r = self.merge(src, tgt, confirm=False)                  # a preview fails the same way
            self.assertEqual(r.status_code, status)
        self.assertEqual(self.c.post('/api/merge-cards', data='x').status_code, 400)
        self.assertEqual(self.snapshot(), before)

    def test_error_mid_merge_rolls_everything_back(self):
        before = self.snapshot()
        real = db.add_card_note
        def boom(*a, **k):
            raise RuntimeError('boom')
        db.add_card_note = boom
        try:
            with self.assertRaises(RuntimeError):
                with db.write() as conn:
                    db.merge_cards(conn, 't2', 't1')
        finally:
            db.add_card_note = real
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.get('/api/card/t1/history')['notes'], [])

    def test_merging_a_merged_target_again_carries_activity(self):
        self.put('t3', column='doing')
        self.merge('d1', 't3')
        self.put('t2', column='doing')
        self.merge('t3', 't2')
        self.put('t1', column='doing')
        self.merge('t2', 't1')
        merged = self.get('/api/card/t1/history')['merged_activity']
        self.assertTrue(any(m['merged_from']['id'] == 't3' for m in merged))
        self.assertTrue(any(m['merged_from']['id'] == 't2' for m in merged))

    def test_merged_activity_survives_board_replace(self):
        self.merge('t2', 't1')
        board = self.get('/api/board?include_hidden=true')
        with db.write() as conn:
            db.replace_board(conn, perkan._normalize_board(board))
        self.assertTrue(self.get('/api/card/t1/history')['merged_activity'])

    def test_mcp_tool(self):
        tool = next(t for t in self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
                    .get_json()['result']['tools'] if t['name'] == 'merge_cards')
        self.assertEqual(tool['inputSchema']['required'], ['source', 'target'])
        self.assertIn('DELETED', tool['description'])
        preview = self.mcp('merge_cards', source='t2', target='t1')
        self.assertFalse(preview['isError'])
        self.assertFalse(preview['structuredContent']['merged'])
        self.assertEqual(self.c.get('/api/card/t2').status_code, 200)
        done = self.mcp('merge_cards', source='t2', target='t1', confirm='true')   # string boolean from a client
        self.assertTrue(done['structuredContent']['merged'])
        self.assertEqual(self.c.get('/api/card/t2').status_code, 404)
        bad = self.mcp('merge_cards', source='t1', target='t1', confirm=True)
        self.assertTrue(bad['isError'])


class MergeUiTests(Base):
    def test_card_page_has_merge_action_and_interleaves_merged_activity(self):
        js = self.c.get('/static/card.js').data.decode()
        for needle in ("'Merge into…'", 'PerkanMerge.buildMergePanel', 'h.merged_activity', "'tl-merged'"):
            self.assertIn(needle, js)

    def test_merge_panel_is_shared_and_limits_targets_to_the_cards_column(self):
        merge_js = self.c.get('/static/merge.js').data.decode()
        for needle in ("'/api/merge-cards'", 'confirm: confirmed', '&column=', 'getColumn()'):
            self.assertIn(needle, merge_js)
        for path in ('/', '/sprints', '/card/x'):      # every page that carries the card modal or the card page
            html = self.c.get(path).data.decode()
            self.assertLess(html.index('/static/merge.js'), html.index('/static/app.js' if path != '/card/x' else '/static/card.js'), path)
        app_js = self.c.get('/static/app.js').data.decode()
        for needle in ('cardActionMerge', 'PerkanMerge.buildMergePanel', 'getColumn: actionsColumn'):
            self.assertIn(needle, app_js)


class MergeMigrationTests(unittest.TestCase):
    def test_schema_version_and_table(self):
        self.assertGreaterEqual(db.SCHEMA_VERSION, 20)
        with db.read() as conn:
            self.assertEqual(conn.execute('PRAGMA user_version').fetchone()[0], db.SCHEMA_VERSION)
            conn.execute('SELECT * FROM card_merged_activity LIMIT 1')


class ScheduledCloseTests(InActiveSprint, Base):
    def setUp(self):
        super().setUp()
        self.c.put('/api/column/doing', json={'counts_as_work': True})

    def iso(self, minutes):
        when = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0) + datetime.timedelta(minutes=minutes)
        return when.strftime('%Y-%m-%dT%H:%M:%SZ')

    def rows(self, cid):
        return self.get(f'/api/card/{cid}/history')['history']

    def start_in_doing(self, minutes_ago=60):
        card = self.post(title='meeting', column='doing', started_ago_minutes=minutes_ago)
        return card['id']

    def test_a_card_can_be_created_with_close_after_minutes_or_close_at(self):
        a = self.post(title='timed', column='doing', close_after_minutes=30)
        self.assertIn('close_at', a)
        self.assertEqual(self.get(f"/api/card/{a['id']}")['close_at'], a['close_at'])
        at = self.iso(45)
        b = self.post(title='timed at', column='doing', close_at=at)
        self.assertEqual(b['close_at'], at)

    def test_create_with_a_close_in_the_past_closes_it_at_once(self):
        card = self.post(title='late', column='doing', started_ago_minutes=60, close_at=self.iso(-20))
        self.assertNotIn('close_at', card)
        self.assertEqual(self.get(f"/api/card/{card['id']}")['column'], 'done')

    def test_create_refuses_a_bad_close(self):
        for extra in ({'close_after_minutes': 0}, {'close_after_minutes': 'x'}, {'close_at': 'soon'},
                      {'close_at': self.iso(5), 'close_after_minutes': 5}):
            r = self.c.post('/api/card', json={'title': 'bad', 'column': 'doing', **extra})
            self.assertEqual(r.status_code, 400, extra)
        r = self.c.post('/api/card', json={'title': 'done', 'column': 'done', 'close_after_minutes': 5})
        self.assertEqual(r.status_code, 400)
        r = self.c.post('/api/card', json={'title': 'first', 'column': 'todo', 'sprint': 'backlog', 'close_after_minutes': 5})
        self.assertEqual(r.status_code, 409)

    def test_a_past_close_at_lands_in_done_on_the_next_read_stamped_at_close_at(self):
        cid = self.start_in_doing(60)
        close_at = self.iso(-20)
        with db.write() as conn:        # scheduled earlier, now due
            conn.execute('UPDATE cards SET close_at = ? WHERE id = ?', (close_at, cid))
        card = self.get(f'/api/card/{cid}')
        self.assertEqual(card['column'], 'done')
        self.assertNotIn('close_at', card)
        last = self.rows(cid)[-1]
        self.assertEqual((last['from'], last['to'], last['at'], last['source']), ('doing', 'done', close_at, 'scheduled'))
        self.assertEqual(card['completed_at'], close_at)
        self.assertIn(self.get(f'/api/card/{cid}/history')['time_in_columns']['work_minutes'], (39, 40, 41))

    def test_burnup_minutes_end_at_close_at(self):
        cid = self.start_in_doing(60)
        self.assertEqual(self.c.put(f'/api/card/{cid}', json={'close_at': self.iso(-30)}).status_code, 200)
        with db.write() as conn:
            conn.execute("UPDATE sprints SET start_date = '2000-01-01' WHERE state = 'active'")
            out = db.sprint_burnup(conn, db.active_sprint(conn))
        mine = next(c for c in out['cards'] if c['id'] == cid)
        self.assertTrue(29 <= mine['minutes'] <= 31, mine)

    def test_close_after_minutes_sets_close_at_and_it_shows_on_the_card(self):
        cid = self.start_in_doing(0)
        r = self.c.put(f'/api/card/{cid}', json={'close_after_minutes': 90})
        self.assertEqual(r.status_code, 200, r.data)
        card = r.get_json()
        want = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=90)
        got = datetime.datetime.strptime(card['close_at'], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=datetime.timezone.utc)
        self.assertLess(abs((got - want).total_seconds()), 5)
        self.assertEqual(self.get(f'/api/card/{cid}')['column'], 'doing')     # not due yet
        board = self.get('/api/board')
        self.assertEqual(next(k for col in board['columns'] for k in col['cards'] if k['id'] == cid)['close_at'], card['close_at'])

    def test_the_close_is_stored_so_a_restart_cannot_lose_it(self):
        cid = self.start_in_doing(0)
        self.c.put(f'/api/card/{cid}', json={'close_after_minutes': 10})
        with db.read() as conn:
            stored = conn.execute('SELECT close_at FROM cards WHERE id = ?', (cid,)).fetchone()['close_at']
        self.assertIsNotNone(stored)
        with db.write() as conn:        # ten minutes pass while the server is down; a fresh client reads
            conn.execute('UPDATE cards SET close_at = ? WHERE id = ?', (self.iso(-1), cid))
        self.assertEqual(perkan.app.test_client().get(f'/api/card/{cid}').get_json()['column'], 'done')

    def test_workers_applying_the_same_close_write_one_history_row(self):
        cid = self.start_in_doing(30)
        with db.write() as conn:
            conn.execute('UPDATE cards SET close_at = ? WHERE id = ?', (self.iso(-5), cid))
        results = []
        import threading
        threads = [threading.Thread(target=lambda: results.append(perkan.close_due_cards())) for _ in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(sum(results), 1)
        self.assertEqual(len([r for r in self.rows(cid) if r['to'] == 'done']), 1)
        with db.write() as conn:
            self.assertEqual(db.close_due(conn), 0)

    def test_a_manual_move_before_close_at_clears_it(self):
        cid = self.start_in_doing(0)
        self.c.put(f'/api/card/{cid}', json={'close_after_minutes': 30})
        card = self.put(cid, column='todo')
        self.assertNotIn('close_at', card)
        self.assertNotIn('close_at', self.get(f'/api/card/{cid}'))

    def test_a_move_can_schedule_a_new_close_in_the_same_request(self):
        cid = self.start_in_doing(0)
        self.c.put(f'/api/card/{cid}', json={'close_after_minutes': 30})
        card = self.put(cid, column='todo', close_after_minutes=5)
        self.assertIn('close_at', card)
        self.assertEqual(self.get(f'/api/card/{cid}')['column'], 'todo')

    def test_a_reorder_in_the_same_column_keeps_the_schedule(self):
        cid = self.start_in_doing(0)
        self.c.put(f'/api/card/{cid}', json={'close_after_minutes': 30})
        card = self.put(cid, position=0)
        self.assertIn('close_at', card)

    def test_null_cancels(self):
        cid = self.start_in_doing(0)
        self.c.put(f'/api/card/{cid}', json={'close_after_minutes': 30})
        self.assertNotIn('close_at', self.put(cid, close_at=None))
        self.c.put(f'/api/card/{cid}', json={'close_after_minutes': 30})
        self.assertNotIn('close_at', self.put(cid, close_after_minutes=''))

    def test_bad_input_is_refused(self):
        cid = self.start_in_doing(0)
        for body in ({'close_after_minutes': 0}, {'close_after_minutes': -5}, {'close_after_minutes': 'soon'},
                     {'close_after_minutes': True}, {'close_at': 'tomorrow'}, {'close_at': '2026-12-15 14:30'},
                     {'close_at': self.iso(10), 'close_after_minutes': 10},
                     {'close_at': '2000-01-01T00:00:00Z'}):       # before the card's previous column change
            r = self.c.put(f'/api/card/{cid}', json=body)
            self.assertEqual(r.status_code, 400, (body, r.data))
        self.assertNotIn('close_at', self.get(f'/api/card/{cid}'))

    def test_a_done_card_cannot_be_scheduled(self):
        cid = self.start_in_doing(0)
        self.put(cid, column='done')
        self.assertEqual(self.c.put(f'/api/card/{cid}', json={'close_after_minutes': 5}).status_code, 400)

    def test_a_backlog_card_in_the_first_column_cannot_be_scheduled(self):
        self.put('t1', sprint='backlog')
        r = self.c.put('/api/card/t1', json={'close_after_minutes': 5})
        self.assertEqual(r.status_code, 409, r.data)

    def test_a_schedule_that_can_no_longer_be_applied_is_dropped_with_a_note(self):
        cid = self.post(title='x', column='todo')['id']                         # in the active sprint
        self.assertEqual(self.c.put(f'/api/card/{cid}', json={'close_after_minutes': 5}).status_code, 200)
        with db.write() as conn:
            conn.execute("UPDATE cards SET sprint_id = NULL, close_at = ? WHERE id = ?", (self.iso(-1), cid))
        card = self.get(f'/api/card/{cid}')
        self.assertEqual(card['column'], 'todo')
        self.assertNotIn('close_at', card)
        self.assertIn('scheduled close', self.get(f'/api/card/{cid}/history')['notes'][-1]['text'])

    def test_mcp_update_card_accepts_the_close_arguments(self):
        import mcp_server
        names = next(t for t in mcp_server.TOOLS if t[0] == 'update_card')
        self.assertIn('close_at', json.dumps(names[2]))
        self.assertIn('close_after_minutes', json.dumps(names[2]))

    def test_the_card_survives_a_board_backup_round_trip_with_its_schedule(self):
        cid = self.start_in_doing(0)
        self.c.put(f'/api/card/{cid}', json={'close_after_minutes': 30})
        card = self.get(f'/api/card/{cid}')
        sanitized = perkan._sanitize_card(card)
        self.assertEqual(sanitized['close_at'], card['close_at'])


if __name__ == '__main__':
    unittest.main()


class SimilarCardsTests(Base):
    """similar_cards: ranking and exclusions on a small fixture. Finished cards get history rows by hand so their
    work minutes are known: 'doing' counts as work, a stay of N minutes there is N work minutes."""

    def make(self, cid, title, project='', desc='', done=True, minutes=30, outlier=False, created='2026-11-01T08:00:00Z',
             finished='2026-11-02T09:00:00Z'):
        with db.write() as conn:
            conn.execute('INSERT INTO cards (id, column_id, title, description, project, color, ord, created_at, outlier) '
                         'VALUES (?,?,?,?,?,?,?,?,?)',
                         (cid, 'done' if done else 'todo', title, desc, project, '#000', 9e6 + len(cid), created, 1 if outlier else 0))
            if done:
                start = datetime.datetime.strptime(finished, '%Y-%m-%dT%H:%M:%SZ') - datetime.timedelta(minutes=minutes)
                rows = [('todo', None, created), ('doing', 'todo', start.strftime('%Y-%m-%dT%H:%M:%SZ')), ('done', 'doing', finished)]
                for to, frm, at in rows:
                    conn.execute('INSERT INTO card_history (card_id, from_column, to_column, at, source) VALUES (?,?,?,?,?)',
                                 (cid, frm, to, at, 'api'))

    def setUp(self):
        super().setUp()
        self.c.put('/api/column/doing', json={'counts_as_work': True})
        self.c.put('/api/column/done', json={'is_done': True})
        self.make('a', 'Add LogicMonitor location audit dashboard', 'LM MCP', 'dashboard of locations', minutes=40)
        self.make('b', 'Roles can be created and deleted', 'LM MCP', 'role tools', minutes=15)
        self.make('c', 'Fix perkan sprint chart colours', 'Perkan', 'chart colours', minutes=20)
        self.make('stuck', 'Location audit dashboard timer', 'LM MCP', 'dashboard of locations', minutes=548, outlier=True)
        self.make('zero', 'Location audit dashboard zero', 'LM MCP', 'dashboard of locations', minutes=0)
        self.make('open', 'Location audit dashboard open work', 'LM MCP', 'dashboard of locations', done=False)

    def sim(self, cid, **q):
        return self.get('/api/card/%s/similar%s' % (cid, ('?' + '&'.join('%s=%s' % kv for kv in q.items())) if q else ''))

    def test_ranking_exclusions_and_counts(self):
        self.make('new', 'Location audit dashboard for a customer', 'LM MCP', 'dashboard of locations', done=False)
        out = self.sim('new')
        ids = [n['id'] for n in out['neighbours']]
        self.assertEqual(ids[0], 'a')                                  # closest match first
        self.assertNotIn('stuck', ids)                                 # outlier skipped, and counted
        self.assertEqual(out['skipped_outliers'], 1)
        self.assertNotIn('zero', ids)                                  # no work minutes
        self.assertNotIn('open', ids)                                  # not finished
        self.assertNotIn('new', ids)                                   # never its own neighbour
        self.assertEqual(out['candidates'], 3)
        self.assertEqual(set(out['neighbours'][0]), {'id', 'title', 'project', 'work_minutes', 'similarity'})
        self.assertIn(out['neighbours'][0]['work_minutes'], (40,))
        sims = [n['similarity'] for n in out['neighbours']]
        self.assertEqual(sims, sorted(sims, reverse=True))

    def test_limit_and_errors(self):
        self.assertEqual(len(self.sim('open', limit=2)['neighbours']), 2)
        self.assertEqual(len(self.sim('open', limit='1')['neighbours']), 1)
        for bad in ('0', '16', 'x'):
            self.assertEqual(self.c.get('/api/card/open/similar?limit=' + bad).status_code, 400, bad)
        self.assertEqual(self.c.get('/api/card/nope/similar').status_code, 404)

    def test_done_card_does_not_see_cards_finished_after_it_was_created(self):
        self.make('early', 'Location dashboard early', 'LM MCP', 'dashboard of locations', minutes=10,
                  created='2026-10-01T08:00:00Z', finished='2026-10-02T09:00:00Z')
        self.make('late', 'Location dashboard late', 'LM MCP', 'dashboard of locations', minutes=10,
                  created='2026-12-01T08:00:00Z', finished='2026-12-02T09:00:00Z')
        out = self.sim('early')
        ids = [n['id'] for n in out['neighbours']]
        self.assertNotIn('early', ids)
        self.assertNotIn('late', ids)
        self.assertEqual(out['skipped_finished_later'], 4)             # a, b, c and late all finished after it was created
        self.assertEqual(ids, [])
        self.assertIn('late', [n['id'] for n in self.sim('open')['neighbours']])

    def test_title_is_cut_and_tool_is_listed(self):
        self.make('long', 'x' * 120, 'LM MCP', done=True, minutes=5)
        t = next(n for n in self.sim('open', limit=15)['neighbours'] if n['id'] == 'long')['title']
        self.assertEqual(len(t), 80)
        r = self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
        tool = next(t for t in r.get_json()['result']['tools'] if t['name'] == 'similar_cards')
        self.assertEqual(tool['inputSchema']['required'], ['id'])
        self.assertIn('15', tool['description'])

    def test_over_mcp(self):
        r = self.c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                      'params': {'name': 'similar_cards', 'arguments': {'id': 'open', 'limit': '2'}}})
        out = r.get_json()['result']['structuredContent']
        self.assertEqual(len(out['neighbours']), 2)
