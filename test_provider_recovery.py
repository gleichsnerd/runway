"""Provider incidents must survive idle scans, not authorize retries or expose content."""
import json
import unittest

import runway
import test_review_flow


class Recovery(unittest.TestCase):
    read = test_review_flow.ReviewFlow.read

    def setUp(self):
        test_review_flow.ReviewFlow.setUp(self)
        self.db.executescript("""
            ALTER TABLE task_runs ADD COLUMN error;
            ALTER TABLE task_runs ADD COLUMN metadata;
            UPDATE task_runs SET summary=NULL;
        """)

    def failure(self, text, metadata=None):
        with self.db:
            self.db.execute('UPDATE task_runs SET error=?,metadata=? WHERE id=7',
                            (text, json.dumps(metadata)))

    def test_primary_refusal_and_fallback_failure_do_not_blacklist_specialist(self):
        self.failure('This content was flagged for possible cybersecurity risk. CANARY. '
                     'HTTP 401: invalid x-api-key')
        before = list(self.db.iterdump())
        report = self.read(140)
        self.assertTrue(report['wakeAgent'])
        row, = report['provider_recovery']
        self.assertEqual(row['action'], 'reassess')
        self.assertEqual(row['owner'], 'lead')
        self.assertEqual(row['causes'], ['content', 'authentication'])
        self.assertFalse(row['authorized'])
        self.assertEqual(report['staff']['reviewer']['status'], 'covered')
        self.assertEqual(report.get('review_flow', []), [])
        self.assertIn('permitted', row['next'])
        later, = self.read(700)['provider_recovery']
        self.assertEqual(later['key'], row['key'])
        self.assertEqual(later['since'], 100)
        self.assertTrue(later['overdue'])
        self.assertEqual(before, list(self.db.iterdump()))

    def test_reassessment_is_owned_and_cannot_be_replaced_by_a_comment(self):
        self.failure('content_filter')
        first, = self.read(140)['provider_recovery']
        with self.db:
            self.db.execute("INSERT INTO task_events VALUES(1,'review',7,'commented',150,'{}')")
        self.assertEqual(self.read(170)['provider_recovery'][0]['action'], 'reassess')
        with self.db:
            self.db.execute("INSERT INTO tasks(id,status,assignee,idempotency_key) "
                            "VALUES('assessment','ready','designer',?)", (first['key'],))
        linked, = self.read(200)['provider_recovery']
        self.assertEqual(linked['action'], 'verify-reassessment')
        self.assertEqual(linked['linked'], 'assessment')
        self.assertEqual(linked['owner'], 'designer')
        with self.db:
            self.db.execute("UPDATE tasks SET status='done' WHERE id='assessment'")
        self.assertEqual(self.read(250)['provider_recovery'][0]['action'], 'verify-disposition')
        with self.db:
            self.db.execute("INSERT INTO task_runs(id,task_id,profile,status,ended_at,summary) "
                            "VALUES(9,'assessment','designer','done',300,?)",
                            (json.dumps(dict(episode=first['key'], disposition='alternative',
                                             evidence='fx-1')),))
        changed, = self.read(310)['provider_recovery']
        self.assertEqual(changed['action'], 'review-alternative')
        self.assertFalse(changed['authorized'])
        with self.db:
            self.db.execute('UPDATE task_runs SET summary=? WHERE id=9',
                            (json.dumps(dict(episode=first['key'], disposition='cannot-proceed',
                                             evidence='fx-2')),))
        self.assertEqual(self.read(400)['provider_recovery'][0]['action'], 'decision-needed')

    def test_route_health_is_separate_and_never_a_content_retry(self):
        self.failure('HTTP 401: invalid x-api-key')
        failure, = self.read(150)['provider_recovery']
        self.assertEqual(failure['action'], 'verify-route')
        self.assertTrue(failure['route_hold'])
        self.failure('Your credit balance is too low to access this provider')
        self.assertEqual(self.read(150)['provider_recovery'][0]['causes'], ['billing'])
        self.failure('HTTP 401', dict(provider_failures=['content', 'authentication']))
        both, = self.read(150)['provider_recovery']
        self.assertEqual(both['action'], 'reassess')
        self.assertTrue(both['route_hold'])
        self.assertEqual(both['causes'], ['content', 'authentication'])

    def test_no_cross_project_and_no_claim_on_closed_task(self):
        self.failure('content_filter')
        for change in ("project_id='elsewhere'", "project_id='demo', status='done'"):
            with self.db:
                self.db.execute('UPDATE tasks SET ' + change + " WHERE id='review'")
            self.assertNotIn('provider_recovery', self.read(170))

    def test_auth_failure_is_not_a_review_verdict(self):
        self.failure('content_policy_violation')
        with self.db:
            self.db.execute('UPDATE task_runs SET summary=? WHERE id=7', (json.dumps(dict(passed=False)),))
        result = self.read(700)
        self.assertEqual(result['provider_recovery'][0]['action'], 'reassess')
        self.assertNotIn('review_flow', result)

    def test_backoff_never_overrides_a_refusal_or_gives_unbounded_retries(self):
        self.failure('HTTP 429')
        self.assertEqual(self.read(140)['provider_recovery'][0]['action'], 'wait-backoff')
        self.assertEqual(self.read(160)['provider_recovery'][0]['action'], 'reconcile-effects')
        with self.db:
            for run in (8, 9):
                self.db.execute("INSERT INTO task_runs(id,task_id,profile,status,ended_at,error) "
                                "VALUES(?,'review','reviewer','blocked',?,'HTTP 503')", (run, 100*run))
        row, = self.read(1000)['provider_recovery']
        self.assertEqual(row['action'], 'decision-needed')
        self.assertEqual(row['since'], 100)
        self.assertFalse(row['authorized'])
        self.failure('content_filter')
        row, = self.read(1100)['provider_recovery']
        self.assertEqual(row['action'], 'reassess')
        self.assertEqual(row['run'], 7)

    def test_failed_fallback_does_not_erase_first_refusal(self):
        self.failure('content_filter')
        old, = self.read(140)['provider_recovery']
        with self.db:
            self.db.execute("INSERT INTO task_runs(id,task_id,profile,status,ended_at,error) "
                            "VALUES(8,'review','reviewer','blocked',250,'authentication_error')")
        row, = self.read(260)['provider_recovery']
        self.assertEqual(row['key'], old['key'])
        self.assertEqual(row['since'], 100)
        self.assertEqual(row['action'], 'reassess')
        self.assertTrue(row['route_hold'])

    def test_registered_artifact_contains_recovery_and_doctor_reports_only_counts(self):
        import build_runtime
        import upgrade_doctor
        self.failure('content_filter; HTTP 401')
        with self.db:
            self.db.execute("UPDATE tasks SET status='blocked' WHERE id='other'")
        (self.root / 'config.json').write_text(json.dumps(self.cfg))
        report, status = upgrade_doctor._runtime(runway, self.root, self.cfg)
        self.assertEqual(status, 1)
        self.assertEqual(report.get('provider_actions'), {'reassess': 1})
        self.assertIn('provider-route-hold', {x['code'] for x in report['findings']})
        self.assertNotIn('CANARY', json.dumps(report))
        self.assertIn('provider_recovery.py', build_runtime.FILES)

    def test_unknown_signal_not_misread_as_transient_or_refusal(self):
        self.failure('HTTP 503', dict(provider_failures=['unrecognized']))
        row, = self.read(700)['provider_recovery']
        self.assertEqual(row['action'], 'verify-evidence')
        self.assertFalse(row['authorized'])
        self.failure('HTTP 503', dict(provider_failures=['content', 'unrecognized']))
        self.assertEqual(self.read(700)['provider_recovery'][0]['action'], 'reassess')

    def test_unrelated_work_survives_even_for_same_reviewer(self):
        self.failure('content_policy_violation')
        before = self.read(150)['staff']['reviewer']
        with self.db:
            self.db.execute("UPDATE task_runs SET error=NULL WHERE id=7")
        self.assertEqual(before, self.read(151)['staff']['reviewer'])

    def test_unowned_or_unstarted_assessment_does_not_close_the_episode(self):
        self.failure('content_filter')
        first, = self.read(130)['provider_recovery']
        with self.db:
            self.db.execute("INSERT INTO tasks(id,status,assignee,idempotency_key,current_run_id,claim_lock) "
                            "VALUES('assess','running','designer',?,9,'fixture')", (first['key'],))
            self.db.execute("INSERT INTO task_runs(id,task_id,profile,status,claim_lock) "
                            "VALUES(9,'assess','designer','running','fixture')")
        self.assertEqual(self.read(140)['provider_recovery'][0]['action'], 'verify-reassessment')
        with self.db:
            self.db.executemany('INSERT INTO task_events VALUES(?,?,?,?,?,?)', [
                (1, 'assess', 9, 'claimed', 133, json.dumps(dict(lock='fixture', run_id=9))),
                (2, 'assess', 9, 'worker_bound', 135, json.dumps(dict(claim_lock='fixture')))])
        with self.db:
            self.db.execute('ALTER TABLE task_runs ADD COLUMN started_at INTEGER DEFAULT 133')
        self.assertEqual(self.read(135)['provider_recovery'][0]['action'], 'await-disposition')
        self.assertEqual(self.read(134)['provider_recovery'][0]['action'], 'verify-reassessment')
        with self.db:
            self.db.execute('UPDATE task_runs SET started_at=136 WHERE id=9')
        self.assertEqual(self.read(145)['provider_recovery'][0]['action'], 'verify-reassessment')
        with self.db:
            self.db.execute('UPDATE task_runs SET started_at=133 WHERE id=9')
        self.assertEqual(self.read(150)['provider_recovery'][0]['action'], 'await-disposition')

    def test_keep_sanitized_attempt_lineage_without_claiming_retry_permission(self):
        self.failure('HTTP 429 CANARY', dict(provider_failures=['transient']))
        with self.db:
            self.db.execute("INSERT INTO task_runs(id,task_id,profile,status,ended_at,error) "
                            "VALUES(8,'review','reviewer','blocked',200,'HTTP 401 CANARY')")
        row, = self.read(210)['provider_recovery']
        self.assertEqual(row.get('attempts'), [dict(run=7, ended=100, causes=['transient']),
                                               dict(run=8, ended=200, causes=['authentication'])])
        self.assertEqual(row['action'], 'verify-route')
        self.assertFalse(row['retry_authorized'])
        self.assertFalse(row['fallback_authorized'])
