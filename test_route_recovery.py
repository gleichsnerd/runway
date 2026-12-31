"""Isolated Runway cycles. Never contact real accounts or dispatch workers."""
import datetime
import json
import subprocess
import unittest
from unittest.mock import patch

import provider_recovery as recovery
import runway as api
import test_provider_recovery as fixtures


class Route(unittest.TestCase):
    failure = fixtures.Recovery.failure

    def setUp(self):
        fixtures.Recovery.setUp(self)
        self.cfg['provider_checks'] = {'reviewer': dict(primary='openai-codex', until=2000)}
        api.save(self.root / 'config.json', self.cfg)
        self.failure('Our servers are currently overloaded. Please try again later.')

    def scan(self, at, outcome=False):
        with patch.object(recovery, '_probe', return_value=at if outcome else False) as probe:
            with api.locked(self.root):
                recovery.advance(api, self.cfg, self.root, at)
            item, = api.report(self.cfg, self.root, at)['provider_recovery']
        self.assertNotIn('CANARY', json.dumps(item))
        return probe.call_count, item

    def test_backoff_survives_restart_and_exhaustion_escalates(self):
        self.assertEqual(self.scan(159)[0], 0)
        self.assertEqual(self.scan(160)[0], 1)
        self.cfg = api.load(self.root)
        self.assertEqual(self.scan(279)[0], 0)
        self.assertEqual(self.scan(280)[0], 1)
        self.assertEqual(self.scan(520)[0], 1)
        count, row = self.scan(800)
        self.assertEqual(count, 0)
        self.assertEqual(row['recovery_state'], 'escalate')
        self.assertEqual(row['since'], 100)
        self.assertEqual(row['checks'], 3)
        self.assertTrue(row['overdue'])

    def test_terminal_fallback_failure_is_not_a_rejection(self):
        self.failure('HTTP 401: invalid x-api-key CANARY', dict(terminal_provider=True,
                     retry_status='ready', provider_failures=['transient', 'authentication']))
        self.db.execute("INSERT INTO task_events VALUES(1,'review',7,'gave_up',100,'{}')")
        self.db.commit()
        attempts, row = self.scan(161, True)
        self.assertEqual(attempts, 1)
        self.assertTrue(row['route_hold'])
        self.assertTrue(row['exhausted'])
        self.assertEqual(row['recovery_state'], 'escalate')
        self.assertEqual(row['primary_check'], 'available')
        self.assertFalse(row['retry_authorized'])
        self.assertEqual(self.scan(900)[0], 0)

    def test_content_refusal_never_probes(self):
        self.failure('HTTP 503', dict(worker_output='This content was flagged for possible cybersecurity risk.'))
        count, row = self.scan(180)
        self.assertEqual(count, 0)
        self.assertEqual(row['action'], 'reassess')
        self.assertFalse(row['retry_authorized'])

    def test_no_permission_escalates_instead_of_looping(self):
        self.cfg.pop('provider_checks')
        api.save(self.root / 'config.json', self.cfg)
        count, row = self.scan(701)
        self.assertEqual(count, 0)
        self.assertEqual(row['recovery_state'], 'escalate')
        self.assertIn('route', row['reason'])

    def test_auth_only_uses_one_safe_probe_then_escalates(self):
        self.failure('HTTP 401', dict(terminal_provider=True))
        _, row = self.scan(161, True)
        self.assertEqual(row['recovery_state'], 'escalate')
        self.assertEqual(self.scan(401)[0], 0)

    def test_real_usage_shape_and_wrong_provider(self):
        data = dict(provider='openai-codex', fetched_at='1970-01-01T00:02:41+00:00',
                    windows=[dict(used_percent=14)], unavailable_reason=None)
        item = dict(profile='reviewer')
        with patch.object(api, 'trusted_cli', return_value='hermes'), patch.object(
                api.time, 'time', return_value=162), patch.object(subprocess, 'run') as cmd:
            for changes, expected in [({}, True), (dict(provider='other'), False),
                                      (dict(fetched_at='1970-01-01T00:00:01Z'), False),
                                      (dict(windows=[dict(used_percent=100)]), False)]:
                cmd.return_value.stdout = json.dumps(dict(data, **changes))
                self.assertEqual(recovery._probe(api, self.cfg, item, 'openai-codex'), 161 if expected else False)
                self.assertEqual(cmd.call_args.args[0], ['hermes','-p','reviewer','usage',
                                                        '--provider','openai-codex','--json'])


class Resume(unittest.TestCase):
    def setUp(self):
        from test_ready_gate import Gate
        from test_runway import Tests
        Gate.setUp(self)
        self.cfg['provider_checks'] = {'dev': dict(primary='openai-codex', until=900,
                                                 primary_only=True)}
        api.save(self.root / 'config.json', self.cfg)
        self.task = 't_aaaaaaaa'
        self.source = 't_bbbbbbbb'
        for task in (self.task, self.source):
            Tests.add(self, task, 'blocked')
        self.one.executescript("""
            ALTER TABLE task_runs ADD COLUMN error;
            ALTER TABLE task_runs ADD COLUMN metadata;
            ALTER TABLE task_events ADD COLUMN run_id;
            UPDATE tasks SET title='[runway] independent review';
            INSERT INTO task_events(task_id,kind) VALUES('t_aaaaaaaa','created'),('t_aaaaaaaa','blocked');
            INSERT INTO task_runs VALUES(7,'t_bbbbbbbb','dev','crashed',100,'HTTP 503','{}');
            INSERT INTO task_events(task_id,kind,run_id) VALUES('t_bbbbbbbb','crashed',7);
        """)

    def arm(self):
        with patch.object(api.time, 'time', return_value=120):
            api.reserve(self.cfg, self.root, 'one', self.task, recover_from=(self.source, '7'))

    def cycle(self, at, ok, stop=False):
        def send(cfg, pin):
            if stop:
                raise TimeoutError
            with self.one:
                self.one.execute("UPDATE tasks SET status='ready' WHERE id=?", (pin['task'],))
        with patch.object(api.time, 'time', return_value=at), patch.object(
                recovery, '_probe', return_value=at if ok else False), patch.object(api, 'release', side_effect=send) as cli:
            api.tick(self.cfg, self.root, at)
            return cli.call_count

    def test_automatic_successor_once_after_health_then_restart(self):
        self.arm()
        self.assertEqual(self.cycle(120, True), 0)
        self.assertEqual(self.cycle(161, False), 0)
        self.assertEqual(self.cycle(282, True), 1)
        self.assertEqual(self.cycle(400, True), 0)
        self.assertEqual(self.one.execute("SELECT status FROM tasks WHERE id=?", (self.source,)).fetchone()[0], 'blocked')

    def test_uncertain_cli_never_resubmitted(self):
        self.arm()
        with self.assertRaises(TimeoutError):
            self.cycle(170, True, stop=True)
        self.assertEqual(self.cycle(185, True), 0)

    def test_gave_up_is_not_retryable(self):
        self.one.execute("INSERT INTO task_events(task_id,kind,run_id) VALUES(?, 'gave_up',7)", (self.source,))
        self.one.commit()
        with self.assertRaises(ValueError):
            self.arm()

    def test_new_hold_on_original_invalidates_authority(self):
        self.arm()
        self.one.execute("INSERT INTO task_events(task_id,kind,run_id) VALUES(?, 'blocked',7)", (self.source,))
        self.one.commit()
        self.assertEqual(self.cycle(175, True), 0)

    def test_successor_ready_is_not_a_second_probe_or_success(self):
        self.arm()
        self.assertEqual(self.cycle(161, True), 1)
        row, = api.report(self.cfg, self.root, 170)['provider_recovery']
        self.assertEqual(row['recovery_state'], 'await-pickup')
        self.assertEqual(row['successor'], self.task)
        self.assertEqual(self.cycle(771, True), 0)
        self.assertEqual(api.report(self.cfg, self.root, 771)['provider_escalations'][0]['reason'],
                         'pickup-overdue')

    def test_primary_and_fallback_require_separate_provenance(self):
        with self.one:
            self.one.execute("UPDATE task_runs SET error='HTTP 503 then HTTP 401'")
        with self.assertRaises(ValueError):
            self.arm()
        with self.one:
            self.one.execute('UPDATE task_runs SET metadata=?', (json.dumps(dict(
                primary_provider='openai-codex', primary_failure='transient',
                fallback_failure='authentication')),))
        self.arm()
        self.assertEqual(self.cycle(165, True), 1)

    def test_revoke_preflight_before_promotion_blocks_successor(self):
        self.arm()
        del self.cfg['provider_checks']
        api.save(self.root / 'config.json', self.cfg)
        self.assertEqual(self.cycle(175, True), 0)

    def test_retry_after_is_a_lower_bound(self):
        with self.one:
            self.one.execute('UPDATE task_runs SET metadata=?', (json.dumps(dict(retry_after=300)),))
        self.arm()
        self.assertEqual(self.cycle(180, True), 0)
        self.assertEqual(self.cycle(399, True), 0)
        self.assertEqual(self.cycle(400, True), 1)

    def test_unrelated_capacity_is_not_a_retry_budget(self):
        self.arm()
        with self.two:
            self.two.execute("INSERT INTO tasks(id,status,assignee) VALUES('occupied','running','dev')")
        self.assertEqual(self.cycle(180, True), 0)
        with self.two:
            self.two.execute("UPDATE tasks SET status='done'")
        self.assertEqual(self.cycle(210, True), 1)

    def test_overdue_failure_emits_one_transition_with_no_route(self):
        del self.cfg['provider_checks']
        api.save(self.root / 'config.json', self.cfg)
        with patch.object(api.time, 'time', return_value=800):
            first = api.tick(self.cfg, self.root, 800)
            again = api.tick(self.cfg, self.root, 801)
        self.assertTrue(first['transition'])
        self.assertFalse(again['transition'])
        self.assertEqual(first['provider_escalations'][0]['since'], 100)
        self.assertEqual(again['provider_escalations'], first['provider_escalations'])

    def test_pending_probe_after_interruption_does_not_repeat(self):
        with patch.object(recovery, '_probe', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            with api.locked(self.root):
                recovery.advance(api, self.cfg, self.root, 160)
        self.assertEqual(self.cycle(340, True), 0)
        self.assertEqual(api.report(self.cfg, self.root, 340)['provider_escalations'][0]['reason'],
                         'interrupted-probe')

    def test_missing_or_malformed_lineage_never_authorizes_recovery(self):
        for meta in ('{', '{"primary_failure":"content","primary_failure":"transient"}',
                     '{"provider_failures":"unknown"}'):
            with self.one:
                self.one.execute('UPDATE task_runs SET metadata=?', (meta,))
            with self.assertRaises(ValueError):
                self.arm()

    def test_host_sticky_event_has_no_run_id(self):
        self.one.execute("INSERT INTO task_events(task_id,kind) VALUES(?, 'gave_up')", (self.source,))
        self.one.commit()
        self.cfg.pop('provider_checks')
        result = api.report(self.cfg, self.root, 200)
        self.assertTrue(result['provider_recovery'][0]['exhausted'])
        self.assertEqual(result['provider_escalations'][0]['reason'], 'attempt-exhausted')

    def test_primary_changed_since_preflight_requires_new_evidence(self):
        self.arm()
        with patch.object(recovery, '_probe', return_value=165):
            recovery.advance(api, self.cfg, self.root, 165)
        self.cfg['provider_checks']['dev']['primary'] = 'anthropic'
        api.save(self.root / 'config.json', self.cfg)
        self.assertEqual(self.cycle(175, True), 0)

    def test_native_sample_age_at_final_admission(self):
        self.arm()
        data = dict(provider='openai-codex', fetched_at='1970-01-01T00:02:45Z',
                    windows=[dict(used_percent=14)], unavailable_reason=None)
        with patch.object(api, 'trusted_cli', return_value='hermes'), patch.object(
                api.time, 'time', return_value=240), patch.object(subprocess, 'run') as cmd:
            cmd.return_value.stdout = json.dumps(data)
            recovery.advance(api, self.cfg, self.root, 240)
        path = self.root / recovery.JOURNAL
        original = path.read_bytes()
        self.assertEqual(self.cycle(260, False), 0)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(self.cycle(255, False), 0)
        self.assertEqual(self.cycle(254, False), 1)

    def test_hidden_attempt_on_observe_only_board_stops_recovery(self):
        self.arm()
        self.two.executescript("""
            INSERT INTO tasks(id,status,assignee,current_run_id) VALUES('hidden','blocked','dev',42);
            INSERT INTO task_runs VALUES(42,'hidden','dev','running',NULL);
        """)
        self.assertEqual(self.cycle(165, True), 0)
        path = self.root / recovery.JOURNAL
        self.assertFalse(any('intent' in x for x in api.read(path).values()))
        self.two.executescript('UPDATE tasks SET current_run_id=NULL;')
        self.assertEqual(self.cycle(170, True), 0)
        self.two.executescript("UPDATE task_runs SET status='done',ended_at=175;")
        self.assertEqual(self.cycle(180, True), 1)

    def managed_crossing(self, end, stop=False):
        pin = api.fingerprint(self.cfg, 'one', self.task)
        claim = dict(task=self.task, owner='dev', context='review', resources={'artifact':'read'},
                     cost={'cpu':1}, kind='review', author='producer', artifact='a' * 64)
        self.cfg['managed_ready'] = dict(board='one', epoch='e1', until=900, exclusive=True,
            limits={'slots':3,'cpu':3}, permits={pin['digest']:claim})
        api.save(self.root / 'config.json', self.cfg)
        self.arm()
        with patch.object(recovery, '_probe', return_value=165):
            recovery.advance(api, self.cfg, self.root, 240)
        clock = [254]
        save = api.save
        def persist(path, data):
            save(path, data)
            if path.name == api.ready_gate.JOURNAL and self.task in data:
                clock[0] = end
        def send(cfg, target):
            if stop:
                raise TimeoutError
            with self.one:
                self.one.execute("UPDATE tasks SET status='ready' WHERE id=?", (target['task'],))
        with patch.object(api.time, 'time', side_effect=lambda: clock[0]), patch.object(
                api, 'save', side_effect=persist), patch.object(api, 'release', side_effect=send) as cli:
            with api.locked(self.root):
                api.admit(self.cfg, self.root)
            return cli.call_count

    def test_expiry_after_claim_does_not_strand_next_admission(self):
        self.assertEqual(self.managed_crossing(255), 0)
        self.assertFalse(any('intent' in x for x in api.read(self.root / recovery.JOURNAL).values()))
        self.assertNotIn(self.task, api.read(self.root / api.ready_gate.JOURNAL))
        self.assertEqual(self.cycle(365, True), 1)
        self.assertEqual(self.cycle(366, True), 0)

    def test_managed_fresh_and_uncertain_claims_are_not_discarded(self):
        self.assertEqual(self.managed_crossing(254), 1)
        self.assertIn(self.task, api.read(self.root / api.ready_gate.JOURNAL))
        self.assertEqual(self.cycle(256, True), 0)

    def test_managed_cli_uncertainty_keeps_claim(self):
        with self.assertRaises(TimeoutError):
            self.managed_crossing(254, stop=True)
        self.assertIn(self.task, api.read(self.root / api.ready_gate.JOURNAL))
        self.assertEqual(self.cycle(256, True), 0)
