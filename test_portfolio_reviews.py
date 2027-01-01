"""A shared read-only admission budget; no live boards or dispatch."""
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

import runway as api
import test_ready_gate as fixtures


class Portfolio(unittest.TestCase):
    def setUp(self):
        fixtures.Gate.setUp(self)
        self.boards = {'one': self.one, 'two': self.two}
        for name in ('three', 'four'):
            path = self.root / (name + '.db')
            conn = sqlite3.connect(path)
            self.addCleanup(conn.close)
            self.one.backup(conn)
            self.boards[name] = conn
            self.cfg['boards'][name] = dict(self.cfg['boards']['one'], db=str(path))
        for name, spec in self.cfg['boards'].items():
            spec['project'] = 'project-' + name
        self.cfg['managed_ready'] = dict(boards=list(self.boards), snapshot_reviews=True, epoch='pilot', until=500,
            exclusive=True, limits={'slots': 3, 'cpu': 3}, permits={},
            review_template=dict(resources={'archive':'read'}, cost={'cpu':1}))
        self.persist()
        clock = patch.object(api.time, 'time', return_value=100)
        clock.start()
        self.addCleanup(clock.stop)
        self.key = 't_aaaaaaaa'
        import hashlib
        self.artifact = self.root / 'test-input.zip'
        self.artifact.write_bytes(b'public release fixture')
        self.sha = hashlib.sha256(self.artifact.read_bytes()).hexdigest()

    def persist(self):
        api.save(self.root / 'config.json', self.cfg)

    def card(self, board, key=None, external=False):
        workspace = str(self.root) if external else api.prepare_review(
            self.root, board, self.artifact, self.sha)['workspace']
        db = self.boards[board]
        key = key or self.key
        with db:
            db.execute("INSERT INTO tasks(id,status,assignee,project_id,workspace_path,title) "
                       "VALUES(?,'blocked','dev',?,?,'[runway] review')",
                       (key, 'project-' + board, workspace))
            for kind in ('created', 'blocked'):
                db.execute('INSERT INTO task_events(task_id,kind) VALUES(?,?)', (key, kind))

    def register(self, board):
        self.card(board)
        api.reserve(self.cfg, self.root, board, self.key, review=(self.sha, 'author'))

    def ready(self, board, key=None):
        with self.boards[board] as db:
            db.execute("UPDATE tasks SET status='ready' WHERE id=?", (key or self.key,))

    def admit(self):
        sent = []
        def release(cfg, pin):
            self.assertTrue(cfg['boards'][pin['board']]['release'])
            self.ready(pin['board'], pin['task'])
            sent.append(pin['board'])
        with patch.object(api, 'release', side_effect=release), api.locked(self.root):
            api.admit(self.cfg, self.root)
        return sent

    def claim(self):
        return api.hold_review(self.root, 'two', self.key, self.sha, 'author')

    def test_cross_board_same_card_id_and_observe_only(self):
        self.card('two')
        with self.assertRaises(ValueError):
            api.reserve(self.cfg, self.root, 'two', self.key, review=(self.sha, 'author'))
        self.register('one')
        self.assertEqual(self.admit(), ['one'])
        with patch.object(api, 'release') as send:
            self.claim()
            send.assert_not_called()
        self.assertEqual(self.two.execute('SELECT status FROM tasks').fetchone()[0], 'blocked')
        self.assertFalse(api.read(self.root / 'reserves.json'))
        self.ready('two')  # Separate coordinator action, not a Runway release.
        self.register('three')
        self.register('four')
        slot = self.admit()
        self.assertEqual(len(slot), 1)
        self.assertIn(slot[0], ('three', 'four'))
        self.cfg = api.load(self.root)
        self.assertEqual(self.admit(), [])
        self.assertEqual(len(api.read(self.root / api.ready_gate.JOURNAL)), 3)
        with self.two:
            self.two.execute("UPDATE tasks SET status='done'")
        self.assertEqual(self.admit(), ['three' if slot[0] == 'four' else 'four'])

    def test_serial_override_and_untracked_work(self):
        self.cfg['execution_mode'] = 'serial'
        self.persist()
        self.register('one')
        self.register('three')
        self.assertEqual(self.admit(), ['one'])
        self.card('two')
        with self.assertRaises(ValueError):
            self.claim()
        self.ready('two')
        self.cfg['execution_mode'] = 'parallel'
        self.persist()
        self.assertEqual(self.admit(), [])
        self.assertEqual(api.report(self.cfg, self.root)['execution']['effective'], 'blocked')

    def test_pending_coordinator_claim_cannot_be_replayed_or_ignored(self):
        self.card('two')
        self.claim()
        with self.assertRaises(ValueError):
            self.claim()
        self.register('one')
        self.assertEqual(self.admit(), [])
        self.assertEqual(len(api.read(self.root / api.ready_gate.JOURNAL)), 1)

    def test_completed_predecessor_is_not_an_unresolved_hold(self):
        self.card('two')
        with self.two:
            self.two.execute("INSERT INTO tasks(id,status,assignee,project_id) VALUES('previous','done','dev','project-two')")
            self.two.execute("INSERT INTO task_links VALUES('previous',?)", (self.key,))
        self.assertTrue(self.claim()['capacity_recorded'])

    def test_unmet_parent_and_self_review_never_get_a_claim(self):
        self.card('two')
        with self.assertRaises(ValueError):
            api.hold_review(self.root, 'two', self.key, self.sha, 'dev')
        with self.two:
            self.two.execute("INSERT INTO task_links VALUES('missing',?)", (self.key,))
        with self.assertRaises(ValueError):
            self.claim()
        self.assertFalse((self.root / api.ready_gate.JOURNAL).exists())

    def test_no_policy_or_incomplete_scope_cannot_be_an_authorization(self):
        self.card('two')
        self.cfg['managed_ready']['boards'].remove('four')
        self.persist()
        with self.assertRaises(ValueError):
            self.claim()
        del self.cfg['managed_ready']
        self.persist()
        with self.assertRaises(ValueError):
            self.claim()

    def test_shared_final_slot_is_atomic_between_coordinators(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        self.cfg['managed_ready']['limits']['slots'] = 1
        self.cfg['boards']['three']['release'] = False
        self.persist()
        self.card('two')
        self.card('three')
        barrier = Barrier(2)
        def attempt(board):
            barrier.wait(timeout=10)
            try:
                api.hold_review(self.root, board, self.key, self.sha, 'author')
                return 1
            except ValueError:
                return 0
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(attempt, ['two', 'three'])), 1)
        self.assertEqual(len(api.read(self.root / api.ready_gate.JOURNAL)), 1)

    def test_revoked_board_and_changed_artifact_stop_admission(self):
        self.register('one')
        self.assertEqual(self.admit(), ['one'])
        self.card('two')
        with self.one:
            self.one.execute("UPDATE tasks SET body='changed'")
        with self.assertRaises(ValueError):
            self.claim()
        self.assertEqual(len(api.read(self.root / api.ready_gate.JOURNAL)), 1)

    def test_worker_cannot_make_coordinator_hold(self):
        self.card('two')
        with patch.dict(api.os.environ, {'HERMES_KANBAN_TASK':'worker'}):
            with self.assertRaises(ValueError):
                self.claim()
        self.assertFalse((self.root / api.ready_gate.JOURNAL).exists())
