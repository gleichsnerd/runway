"""Offline coordinator admission; no live scheduler or worker invocation."""
import unittest
from unittest.mock import patch

import runway as api
import test_portfolio_reviews as fixtures


class Engineering(unittest.TestCase):
    card = fixtures.Portfolio.card
    persist = fixtures.Portfolio.persist
    register = fixtures.Portfolio.register
    ready = fixtures.Portfolio.ready
    admit = fixtures.Portfolio.admit

    def setUp(self):
        fixtures.Portfolio.setUp(self)
        self.policy = self.cfg['managed_ready']
        self.policy['implementation_cost'] = {'cpu': 1}
        self.persist()

    def stage(self, board, writes, reads=(), key=None):
        key = key or self.key
        self.card(board, key)
        with self.boards[board] as db:
            db.execute("UPDATE tasks SET title='[runway] implement' WHERE id=?", (key,))
        api.reserve(self.cfg, self.root, board, key, implementation=self.sha,
                    writes=list(writes), reads=list(reads))

    def test_same_engineer_same_task_ids_different_boards(self):
        self.stage('one', ['api'], ['schema'])
        self.stage('three', ['ui'], ['schema'])
        self.assertEqual(set(self.admit()), {'one', 'three'})
        self.cfg = api.load(self.root)
        self.assertEqual(self.admit(), [])
        claims = api.read(self.root / api.ready_gate.JOURNAL)
        self.assertEqual(len(claims), 2)
        self.assertEqual(len({c['pin']['snapshot'] for c in claims.values()}), 2)
        self.assertEqual({c['pin']['owner'] for c in claims.values()}, {'dev'})

    def test_conflict_waits_while_independent_task_proceeds(self):
        self.stage('one', ['api'], ['schema'])
        self.assertEqual(self.admit(), ['one'])
        self.stage('three', ['api'])
        self.stage('four', ['worker'])
        self.assertEqual(self.admit(), ['four'])
        with self.one:
            self.one.execute("UPDATE tasks SET status='done'")
        self.assertEqual(self.admit(), ['three'])

    def test_reader_writer_both_orders(self):
        self.register('one')
        self.assertEqual(self.admit(), ['one'])
        self.stage('three', ['archive'])
        self.assertEqual(self.admit(), [])
        with self.one:
            self.one.execute("UPDATE tasks SET status='done'")
        self.assertEqual(self.admit(), ['three'])
        self.register('four')
        self.assertEqual(self.admit(), [])

    def test_serial_and_budget(self):
        self.cfg['execution_mode'] = 'serial'
        self.persist()
        self.stage('one', ['a'])
        self.stage('three', ['b'])
        self.assertEqual(len(self.admit()), 1)
        self.cfg['execution_mode'] = 'parallel'
        self.policy['limits']['cpu'] = 1
        self.persist()
        self.assertEqual(self.admit(), [])

    def test_observe_only_and_managed_read_only_never_issue_writes(self):
        with self.assertRaises(ValueError):
            self.stage('two', ['api'])
        self.policy.pop('exclusive')
        self.policy['authority'] = 'managed-reviews'
        self.persist()
        with self.assertRaises(ValueError):
            self.stage('one', ['api'])
        self.assertFalse(api.read(self.root / 'reserves.json'))

    def test_invalid_claims(self):
        for i, (writes, reads) in enumerate([([], []), (['api'], ['api']),
                                             (['api', 'api'], []), (['../x'], [])]):
            with self.subTest(i=i), self.assertRaises(ValueError):
                self.stage('one', writes, reads, 't_%08x' % i)

    def test_unrelated_work_cannot_reuse_same_scratch(self):
        self.stage('one', ['a'])
        self.assertEqual(self.admit(), ['one'])
        key = 't_bbbbbbbb'
        self.card('one', key)
        with self.one:
            self.one.execute('UPDATE tasks SET workspace_path=(SELECT workspace_path FROM tasks WHERE id=?)',
                             (self.key,))
        api.reserve(self.cfg, self.root, 'one', key, implementation=self.sha, writes=['b'])
        self.assertEqual(self.admit(), [])

    def test_changed_cost_invalidates_approval(self):
        self.stage('one', ['a'])
        self.policy['implementation_cost']['cpu'] = 2
        self.persist()
        self.assertEqual(self.admit(), [])

    def test_worker_cannot_issue_engineering_reserve(self):
        with patch.dict(api.os.environ, {'HERMES_KANBAN_TASK': 'worker'}):
            with self.assertRaises(ValueError):
                self.stage('one', ['api'])

    def test_existing_running_engineer_does_not_block_disjoint_reserve(self):
        self.stage('one', ['api'])
        self.assertEqual(self.admit(), ['one'])
        with self.one:
            self.one.execute("INSERT INTO task_runs VALUES(1,?,'dev','running',NULL)", (self.key,))
            self.one.execute("UPDATE tasks SET status='running', current_run_id=1")
        self.stage('three', ['ui'])
        self.stage('four', ['worker'], ['api'])
        self.assertEqual(self.admit(), ['three'])
        self.assertEqual(self.admit(), [])

    def test_untracked_occupancy_waits_even_with_disjoint_envelope(self):
        self.policy['occupancy'] = {'four': dict(project='project-four', owner='dev',
            resources={'other': 'read'}, cost={'cpu': 1})}
        self.persist()
        self.card('four', external=True)
        self.ready('four')
        self.stage('one', ['api'])
        self.assertEqual(self.admit(), [])

    def test_claim_is_not_reused_after_policy_removed(self):
        self.stage('one', ['api'])
        self.policy.pop('implementation_cost')
        self.persist()
        self.assertEqual(self.admit(), [])

    def test_waiting_writer_cannot_change_board_identity(self):
        self.stage('one', ['api'])
        self.cfg['boards']['one']['release'] = False
        self.persist()
        self.assertEqual(self.admit(), [])

    def test_same_engineer_two_distinct_snapshots_on_one_board(self):
        self.stage('one', ['api'])
        self.stage('one', ['ui'], key='t_bbbbbbbb')
        self.assertEqual(self.admit(), ['one', 'one'])

    def test_uncertain_unblock_stays_charged(self):
        self.stage('one', ['api'])
        with patch.object(api, 'release', side_effect=TimeoutError), api.locked(self.root):
            with self.assertRaises(TimeoutError):
                api.admit(self.cfg, self.root)
        self.assertEqual(len(api.read(self.root / api.ready_gate.JOURNAL)), 1)
        self.assertEqual(self.admit(), [])

    def test_reject_mixed_review_or_recovery_flags(self):
        self.card('one')
        for options in (dict(review=(self.sha, 'author')), dict(recover_from=('other', '1'))):
            with self.assertRaises(ValueError):
                api.reserve(self.cfg, self.root, 'one', self.key, implementation=self.sha,
                            writes=['api'], **options)

    def test_task_drift_or_input_change_blocks_reserve(self):
        self.stage('one', ['api'])
        with self.one:
            self.one.execute("UPDATE tasks SET body='different scope'")
        self.assertEqual(self.admit(), [])
        self.stage('three', ['ui'])
        from pathlib import Path
        path = Path(self.boards['three'].execute('SELECT workspace_path FROM tasks').fetchone()[0])
        (path / 'input').chmod(0o600)
        self.assertEqual(self.admit(), [])
