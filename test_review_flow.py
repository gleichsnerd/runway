"""Real report -> shared planner brief. No scheduler or task writer."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import runway
from staff_runway_brief import planning_brief


class ReviewFlow(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.db = sqlite3.connect(self.root / 'board.db')
        self.addCleanup(self.db.close)
        self.cfg = dict(coordinator='lead', staff=['reviewer'], target=1,
                        boards=dict(team=dict(db=str(self.root / 'board.db'), project='demo')))
        runway.save(self.root / "config.json", self.cfg)
        self.db.executescript("""
            CREATE TABLE tasks(id PRIMARY KEY, status, assignee, project_id DEFAULT 'demo',
                               created_by DEFAULT 'lead', idempotency_key, current_run_id, claim_lock);
            CREATE TABLE task_runs(id INTEGER PRIMARY KEY,task_id,profile,status,ended_at,summary,claim_lock);
            CREATE TABLE task_events(id INTEGER PRIMARY KEY,task_id,run_id,kind,created_at,payload);
            CREATE TABLE task_links(parent_id,child_id);
            INSERT INTO tasks(id,status,assignee) VALUES('review','blocked','reviewer'),
                ('other','running','reviewer'),('planned','todo','reviewer');
            INSERT INTO task_links VALUES('other','planned');
            INSERT INTO task_runs VALUES(7,'review','reviewer','blocked',100,
                '{"passed":false,"logic_errors":["CANARY"]}',NULL);
        """)

    def read(self, at):
        report = runway.report(self.cfg, self.root, at)
        runway.save(self.root / 'last.json', dict(report, checked=at))
        brief = planning_brief(self.root, at)
        self.assertNotIn('CANARY', json.dumps(brief))
        return brief

    def test_coverage_does_not_hide_failed_review(self):
        before = list(self.db.iterdump())
        result = self.read(150)
        self.assertEqual(result['staff']['reviewer']['status'], 'covered')
        self.assertTrue(result['wakeAgent'])
        item, = result['review_flow']
        self.assertEqual(item['action'], 'link-correction')
        self.assertEqual(item['owner'], 'lead')
        self.assertEqual(item['since'], 100)
        self.assertFalse(item['overdue'])
        self.assertFalse(item['authorized'])
        later, = self.read(700)['review_flow']
        self.assertTrue(later['overdue'])
        self.assertEqual(item['key'], later['key'])
        self.assertEqual(before, list(self.db.iterdump()))

    def test_staged_or_unbound_correction_is_not_pickup(self):
        key = self.read(120)['review_flow'][0]['key']
        with self.db:
            self.db.execute("INSERT INTO tasks(id,status,assignee,idempotency_key) "
                            "VALUES('fix','blocked','engineer',?)", (key,))
        self.assertEqual(self.read(701)['review_flow'][0]['action'], 'resolve-blocker')
        with self.db:
            self.db.execute("UPDATE tasks SET status='ready' WHERE id='fix'")
        self.assertEqual(self.read(740)['review_flow'][0]['action'], 'verify-pickup')
        self.db.executescript("""
            UPDATE tasks SET status='running',current_run_id=10,claim_lock='key' WHERE id='fix';
            INSERT INTO task_runs VALUES(10,'fix','engineer','running',NULL,NULL,'key');
            INSERT INTO task_events VALUES(1,'fix',10,'claimed',800,'{"run_id":10,"lock":"key"}');
            INSERT INTO task_events VALUES(2,'fix',10,'worker_bound',801,'{"claim_lock":"wrong"}');
        """)
        self.assertEqual(self.read(810)['review_flow'][0]['action'], 'verify-pickup')
        with self.db:
            self.db.execute('UPDATE task_events SET payload=? WHERE id=2',
                            (json.dumps(dict(claim_lock='key')),))
        with self.db:
            self.db.execute('ALTER TABLE task_runs ADD COLUMN started_at INTEGER DEFAULT 800')
        self.assertEqual(self.read(801)['review_flow'][0]['action'], 'verify-return')
        self.assertEqual(self.read(800)['review_flow'][0]['action'], 'verify-pickup')
        with self.db:
            self.db.execute('UPDATE task_runs SET started_at=802 WHERE id=10')
        self.assertEqual(self.read(811)['review_flow'][0]['action'], 'verify-pickup')
        with self.db:
            self.db.execute('UPDATE task_runs SET started_at=800 WHERE id=10')
        self.assertEqual(self.read(820)['review_flow'][0]['action'], 'verify-return')
        self.db.executescript("UPDATE tasks SET status='done',current_run_id=NULL WHERE id='fix';")
        result = self.read(900)['review_flow'][0]
        self.assertEqual(result['action'], 'verify-correction')
        self.assertEqual(result['since'], 100)
        self.assertEqual(result['key'], key)
        self.assertIn('independent', result['next'])

    def test_wrong_scope_links_and_watch_only_assignments_do_not_count(self):
        key = self.read(160)['review_flow'][0]['key']
        for project, owner in [('elsewhere', 'engineer'), ('demo', 'lead')]:
            with self.db:
                self.db.execute("INSERT OR REPLACE INTO tasks(id,status,assignee,project_id,idempotency_key) "
                                "VALUES('x','blocked',?,?,?)", (owner, project, key))
            self.assertEqual(self.read(700)['review_flow'][0]['action'], 'reconcile-owner')

    def test_unstructured_and_unrelated_holds_not_rejections(self):
        for value in ['just blocked', '{"passed":true}', '{"passed":0}', '{"passed":true,"passed":false}']:
            with self.db:
                self.db.execute('UPDATE task_runs SET summary=?', (value,))
            self.assertFalse(self.read(700)['wakeAgent'])

    def test_doctor_surfaces_missing_correction_without_emitting_result_text(self):
        import runway as api
        import upgrade_doctor as doctor
        with self.db:
            self.db.execute("UPDATE tasks SET status='blocked' WHERE id='other'")
        (self.root / 'config.json').write_text(json.dumps(self.cfg))
        report, status = doctor._runtime(api, self.root, self.cfg)
        self.assertEqual(status, 1)
        self.assertIn('missing-correction', [f['code'] for f in report['findings']])
        self.assertNotIn('CANARY', json.dumps(report))

    def test_older_hold_does_not_hide_new_rejection_after_recheck(self):
        key = self.read(150)['review_flow'][0]['key']
        with self.db:
            self.db.executemany('INSERT INTO tasks(id,status,assignee,idempotency_key) VALUES(?,?,?,?)',
                                [('fix','done','dev', key), ('check','blocked','reviewer', key+'-review')])
            self.db.execute("INSERT INTO task_runs VALUES(8,'check','reviewer','blocked',500,?,NULL)",
                            (json.dumps(dict(passed=False)),))
        first, second = self.read(850)['review_flow']
        self.assertEqual((first['linked'], first['action']), ('check', 'resolve-blocker'))
        self.assertEqual((second['task'], second['action']), ('check', 'link-correction'))
        self.assertNotEqual(first['key'], second['key'])

    def test_planner_not_watch_owns_missed_handoff_and_wakes_once_per_transition(self):
        from unittest.mock import patch
        def cycle(at):
            with patch.object(runway.time, 'time', return_value=at):
                return runway.tick(self.cfg, self.root, at)
        first = cycle(120)
        item, = first['review_flow']
        self.assertEqual(item['allocator'], 'shared-planner')
        self.assertEqual(item['watch'], 'verify-only')
        self.assertEqual(item['review_key'], item['key'] + '-review')
        self.assertTrue(first['transition'])
        self.assertFalse(cycle(699)['transition'])
        missed = cycle(700)
        self.assertTrue(missed['transition'])
        self.assertEqual(missed['correction_escalations'][0]['since'], 100)
        same = cycle(800)
        self.assertFalse(same['transition'])
        self.assertTrue(same['wakeAgent'])
        self.assertEqual(same['correction_escalations'], missed['correction_escalations'])

    def test_self_owned_staging_needs_an_executor_not_a_second_card(self):
        key = self.read(200)['review_flow'][0]['key']
        self.db.execute("INSERT INTO tasks(id,status,assignee,idempotency_key) VALUES('fix','blocked','lead',?)",
                        (key,))
        self.db.commit()
        report = self.read(300)
        item, = report['review_flow']
        self.assertEqual(item['action'], 'reconcile-owner')
        self.assertEqual(item['linked'], 'fix')
        self.assertEqual(report['correction_escalations'][0]['reason'], 'executor-required')
        self.assertFalse(item['authorized'])
        self.assertNotIn('attended', item['next'])
