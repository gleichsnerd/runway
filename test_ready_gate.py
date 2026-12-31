"""Test the Runway release path on disposable boards; never run a live tick."""
import unittest
from unittest.mock import patch

import runway as r
import test_runway as fixtures


class Gate(unittest.TestCase):
    def setUp(self):
        fixtures.Tests.setUp(self)
        for db in (self.one, self.two):
            db.executescript('''ALTER TABLE tasks ADD COLUMN current_run_id INTEGER;
                CREATE TABLE task_runs(id INTEGER PRIMARY KEY,task_id,profile,status,ended_at);''')

    def test_unreliable_occupancy_preserves_reserve(self):
        self.stage('t_aaaaaaaa')
        before = (self.root / 'reserves.json').read_bytes()
        self.add('other', 'unknown', self.two)
        for sql in ('SELECT 1', "UPDATE tasks SET status=NULL",
                    "UPDATE tasks SET status='blocked',current_run_id=1",
                    "INSERT INTO task_runs VALUES(1,'other','dev','running',NULL)",
                    "UPDATE tasks SET current_run_id=NULL",
                    "UPDATE tasks SET status='done'", 'DROP TABLE task_runs'):
            with self.subTest(sql=sql):
                with self.two:
                    self.two.execute(sql)
                self.assertEqual(self.cycle(), [])
                self.assertEqual((self.root / 'reserves.json').read_bytes(), before)
                self.assertFalse((self.root / 'ready-claims.json').exists())

    add = fixtures.Tests.add

    def stage(self, key, name='artifact', mode='read', owner='dev'):
        self.add(key, 'blocked', owner=owner)
        with self.one:
            self.one.execute("UPDATE tasks SET title='[runway] work' WHERE id=?", (key,))
            for kind in ('created', 'blocked'):
                self.one.execute('INSERT INTO task_events(task_id,kind) VALUES(?,?)', (key, kind))
        r.reserve(self.cfg, self.root, 'one', key)
        pin = r.fingerprint(self.cfg, 'one', key)
        policy = self.cfg.setdefault('managed_ready', dict(
            board='one', epoch='e1', until=200, exclusive=True, limits={'slots': 4, 'cpu': 4},
            permits={}))
        policy['permits'][pin['digest']] = dict(
            task=key, owner=owner, context=key, resources={name: mode}, cost={'cpu': 1},
            kind='review' if mode == 'read' else 'implementation',
            author='producer' if mode == 'read' else None,
            artifact='a' * 64 if mode == 'read' else None)
        return policy['permits'][pin['digest']]

    def promote(self, cfg, pin):
        with self.one:
            self.one.execute("UPDATE tasks SET status='ready' WHERE id=?", (pin['task'],))

    def cycle(self, side_effect=None):
        with patch.object(r, 'release', side_effect=side_effect or self.promote) as send, \
             patch.object(r.time, 'time', return_value=100):
            with r.locked(self.root):
                r.admit(self.cfg, self.root)
            return [call.args[1]['task'] for call in send.call_args_list]

    def test_projected_inventory_boundary(self):
        keys = ['t_%08x' % i for i in range(257)]
        ledger = {}
        gate = r.ready_gate
        for key in keys[:255]:
            permit = self.stage(key)
            policy = self.cfg['managed_ready']
            pin = r.fingerprint(self.cfg, 'one', key)
            ledger[key] = dict(pin=pin, permit=gate._digest(permit),
                               identity=gate._identity(r, self.cfg['boards']['one'], key),
                               scope=gate._digest([self.cfg['boards'], self.cfg['coordinator'],
                                                   policy['epoch']]))
            self.promote(self.cfg, pin)
        policy['limits'] = {'slots': 300, 'cpu': 300}
        r.save(self.root / gate.JOURNAL, ledger)
        reserves = self.root / 'reserves.json'
        r.save(reserves, {})
        for key in keys[255:]:
            self.stage(key)
        last = r.fingerprint(self.cfg, 'one', keys[-1])
        self.assertEqual(self.report_status(), 'queued')
        self.assertEqual(self.cycle(), [keys[255]])
        self.assertEqual(set(r.read(self.root / gate.JOURNAL)), set(keys[:256]))
        self.assertEqual(r.read(reserves), {'one:' + keys[-1]: last})
        self.assertEqual(self.cycle(), [])
        self.assertEqual(r.fingerprint(self.cfg, 'one', keys[-1]), last)
        self.assertEqual(self.one.execute('SELECT count(*) FROM task_runs').fetchone()[0], 0)
        self.assertEqual(self.report_status(), 'queued')

    def test_portfolio_slots_not_owner_count(self):
        keys = ['t_' + char * 8 for char in 'abcde']
        for key in keys:
            self.stage(key)
        self.cfg['managed_ready']['limits']['cpu'] = 8
        self.assertEqual(self.cycle(), keys[:4])
        self.assertEqual(self.cycle(), [])
        self.assertEqual(self.report_status(), 'queued')
        self.assertEqual(r.report(self.cfg, self.root)['staff']['dev']['next'], 0)
        with self.one:
            self.one.execute("UPDATE tasks SET status='running',current_run_id=rowid WHERE status='ready'")
            self.one.execute("INSERT INTO task_runs SELECT current_run_id,id,assignee,'running',NULL FROM tasks WHERE status='running'")
        self.assertEqual(self.report_status(), 'parallel')
        self.cfg['managed_ready']['limits']['slots'] = 5
        self.assertEqual(self.cycle(), keys[4:])
        self.assertEqual(self.report_status(), 'parallel')

    def test_overlapping_writer_waits_but_next_disjoint_candidate_proceeds(self):
        keys = ['t_' + char * 8 for char in 'abcde']
        for key, resource in zip(keys, ('left', 'right', 'left', 'extra', 'last')):
            self.stage(key, resource, 'write')
        self.cfg['managed_ready']['limits']['cpu'] = 3
        self.assertEqual(self.cycle(), [keys[0], keys[1], keys[3]])
        self.assertEqual(self.cycle(), [])

    def test_disjoint_and_cross_owner_conflict(self):
        self.cfg['staff'].append('ops')
        self.stage('t_aaaaaaaa', 'left', 'write')
        self.stage('t_bbbbbbbb', 'left', 'write', 'ops')
        self.stage('t_cccccccc', 'right', 'write')
        self.assertEqual(self.cycle(), ['t_aaaaaaaa', 't_cccccccc'])
        self.assertEqual(self.cycle(), [])
        self.assertEqual(self.report_status(), 'queued')
        with self.one:
            self.one.execute("UPDATE tasks SET status='running',current_run_id=rowid WHERE status='ready'")
            self.one.execute("INSERT INTO task_runs SELECT current_run_id,id,assignee,'running',NULL FROM tasks WHERE status='running'")
        self.assertEqual(self.report_status(), 'parallel')
        with self.one:
            self.one.execute("UPDATE task_runs SET profile='another'")
        self.assertEqual(self.report_status(), 'conflict')

    def report_status(self):
        with patch.object(r.time, 'time', return_value=100):
            return r.report(self.cfg, self.root)['staff']['dev']['status']

    def test_stale_or_unmanaged_occupancy(self):
        self.stage('t_aaaaaaaa')
        self.cfg['managed_ready']['until'] = 100
        self.assertEqual(self.cycle(), [])
        self.cfg['managed_ready']['until'] = 200
        self.add('foreign', 'ready', self.two, owner='another')
        self.assertEqual(self.cycle(), [])

    def test_approval_bound_to_owner_and_scope(self):
        permit = self.stage('t_aaaaaaaa')
        permit['author'] = 'dev'
        self.assertEqual(self.cycle(), [])
        permit['author'] = 'producer'
        self.cfg['managed_ready']['exclusive'] = False
        self.assertEqual(self.cycle(), [])
        self.cfg['managed_ready']['exclusive'] = True
        with self.one:
            self.one.execute("UPDATE tasks SET body='changed'")
        self.assertEqual(self.cycle(), [])

    def test_pending_before_unblock_is_not_retried(self):
        self.stage('t_aaaaaaaa')
        self.stage('t_bbbbbbbb')
        with self.assertRaises(TimeoutError):
            self.cycle(TimeoutError())
        self.assertEqual(self.cycle(), [])

    def test_recheck_after_each_promotion(self):
        self.stage('t_aaaaaaaa')
        self.stage('t_bbbbbbbb')
        def drift(cfg, pin):
            self.promote(cfg, pin)
            with self.one:
                self.one.execute("UPDATE tasks SET body='reassigned' WHERE status='ready'")
        self.assertEqual(self.cycle(drift), ['t_aaaaaaaa'])
        self.assertNotEqual(self.report_status(), 'parallel')

    def test_global_budget_and_confirmed_completion(self):
        self.stage('t_aaaaaaaa')
        self.stage('t_bbbbbbbb')
        self.cfg['managed_ready']['limits']['cpu'] = 1
        self.assertEqual(self.cycle(), ['t_aaaaaaaa'])
        self.assertEqual(self.cycle(), [])
        with self.one:
            self.one.execute("UPDATE tasks SET status='done' WHERE status='ready'")
        self.assertEqual(self.cycle(), ['t_bbbbbbbb'])

    def test_no_legacy_regression(self):
        self.stage('t_aaaaaaaa')
        self.stage('t_bbbbbbbb')
        del self.cfg['managed_ready']
        self.assertEqual(self.cycle(), ['t_aaaaaaaa'])

    def test_policy_removal_cannot_retry_uncertain_unblock(self):
        self.stage('t_aaaaaaaa')
        with self.assertRaises(TimeoutError):
            self.cycle(TimeoutError())
        del self.cfg['managed_ready']
        with self.assertRaises(RuntimeError):
            self.cycle()

    def test_job_change_after_first_release_does_not_enable_second(self):
        self.stage('t_aaaaaaaa')
        self.stage('t_bbbbbbbb')
        def stop(cfg, pin):
            self.promote(cfg, pin)
            self.add('untracked', 'running', self.two, 'ops')
        self.assertEqual(self.cycle(stop), ['t_aaaaaaaa'])

    def test_same_context_not_reused(self):
        self.stage('t_aaaaaaaa')
        second = self.stage('t_bbbbbbbb')
        second['context'] = 't_aaaaaaaa'
        self.assertEqual(self.cycle(), ['t_aaaaaaaa'])
