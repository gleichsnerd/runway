"""One execution preference, with separate evidence and capacity gates."""
import json
import unittest
from unittest.mock import patch

import runway as api
import test_ready_gate as fixtures
import upgrade_doctor as doctor


class Execution(unittest.TestCase):
    stage = fixtures.Gate.stage
    cycle = fixtures.Gate.cycle
    promote = fixtures.Gate.promote
    add = fixtures.Gate.add
    setUp = fixtures.Gate.setUp
    keys = ['t_aaaaaaaa', 't_bbbbbbbb', 't_cccccccc']

    def status(self):
        with patch.object(api.time, 'time', return_value=100):
            return api.report(self.cfg, self.root, 100)['execution']

    def test_default_accepts_independent_reviews_without_an_owner_cap(self):
        for key in self.keys:
            self.stage(key)
        self.assertEqual(self.status()['configured'], 'parallel')
        self.assertEqual(self.status()['effective'], 'parallel')
        self.assertEqual(self.cycle(), self.keys)
        self.assertEqual(self.cycle(), [])

    def test_serial_overrides_valid_permits_and_survives_restart(self):
        for key in self.keys:
            self.stage(key)
        self.cfg['execution_mode'] = 'serial'
        api.save(self.root / 'config.json', self.cfg)
        self.cfg = api.load(self.root)
        self.assertEqual(self.cycle(), self.keys[:1])
        self.assertEqual(self.cycle(), [])
        self.assertEqual(self.status()['effective'], 'serial')
        with self.one:
            self.one.execute("UPDATE tasks SET status='done' WHERE status='ready'")
        self.assertEqual(self.cycle(), self.keys[1:2])

    def test_switch_to_serial_never_interrupts_or_adds_to_overlap(self):
        for key in self.keys[:2]:
            self.stage(key)
        self.assertEqual(self.cycle(), self.keys[:2])
        self.stage(self.keys[2])
        self.cfg['execution_mode'] = 'serial'
        self.assertEqual(self.cycle(), [])
        self.assertIn('draining-overlap', self.status()['restrictions'])
        self.assertEqual(self.one.execute("SELECT count(*) FROM tasks WHERE status='ready'").fetchone()[0], 2)

    def test_unknown_mode_never_promotes(self):
        self.stage(self.keys[0])
        for value in ('automatic', '', None, True, {}, []):
            self.cfg['execution_mode'] = value
            api.save(self.root / 'config.json', self.cfg)
            with self.assertRaises(ValueError):
                api.load(self.root)
            with self.assertRaises(ValueError):
                self.cycle()

    def test_unverified_or_expired_resource_policy_cannot_grant_concurrency(self):
        self.assertEqual(self.status()['configured'], 'parallel')
        self.assertEqual(self.status()['effective'], 'serial')
        self.assertIn('resource-policy-missing', self.status()['restrictions'])
        self.stage(self.keys[0])
        self.cfg['managed_ready']['until'] = 99
        self.assertEqual(self.status()['effective'], 'blocked')
        self.assertIn('expired-policy', self.status()['restrictions'])
        self.assertEqual(self.cycle(), [])

    def test_doctor_and_planner_share_report(self):
        self.stage(self.keys[0])
        for value in ['serial', 'parallel']:
            self.cfg['execution_mode'] = value
            api.save(self.root / 'config.json', self.cfg)
            with patch.object(api.time, 'time', return_value=100):
                report, _ = doctor._runtime(api, self.root, self.cfg)
            self.assertEqual(report['execution'], self.status())
            self.assertIn('Execution: ' + value, doctor.render(dict(report, repair='diagnose')))

    def test_setting_is_atomic_and_preserves_every_other_field(self):
        self.stage(self.keys[0])
        api.save(self.root / 'config.json', self.cfg)
        before = api.load(self.root)
        with patch.dict(api.os.environ, {'HERMES_PROFILE': 'lead'}):
            api.set_mode(self.root, 'serial')
            self.assertEqual(api.load(self.root), dict(before, execution_mode='serial'))
            with self.assertRaises(RuntimeError):
                self.cycle()
            api.set_mode(self.root, 'parallel')
            self.assertEqual(api.load(self.root), dict(before, execution_mode='parallel'))
        with patch.dict(api.os.environ, {'HERMES_KANBAN_TASK': 'worker'}):
            with self.assertRaises(ValueError):
                api.set_mode(self.root, 'serial')
        self.assertEqual(api.load(self.root)['execution_mode'], 'parallel')

    def test_planner_drops_stale_mode_after_change(self):
        from staff_runway_brief import planning_brief
        self.stage(self.keys[0])
        api.save(self.root / 'config.json', self.cfg)
        api.save(self.root / 'last.json', dict(checked=100, wakeAgent=False, execution=self.status()))
        self.assertEqual(planning_brief(self.root, 101)['execution']['effective'], 'parallel')
        self.cfg['execution_mode'] = 'serial'
        api.save(self.root / 'config.json', self.cfg)
        stale = planning_brief(self.root, 102)
        self.assertTrue(stale['wakeAgent'])
        self.assertNotIn('execution', stale)
        self.assertNotIn('planning', stale)

    def test_unknown_occupancy_and_empty_authority_do_not_look_enabled(self):
        self.stage(self.keys[0])
        self.cfg['managed_ready']['permits'].clear()
        self.assertEqual(self.status()['effective'], 'blocked')
        self.assertEqual(self.cycle(), [])

    def test_serial_policy_defends_gate_directly(self):
        self.stage(self.keys[0])
        self.stage(self.keys[1])
        self.cfg['execution_mode'] = 'serial'
        with patch.object(api.time, 'time', return_value=100):
            one, two = [api.fingerprint(self.cfg, 'one', key) for key in self.keys[:2]]
            self.assertTrue(api.ready_gate.reserve(api, self.cfg, self.root, one))
            self.promote(self.cfg, one)
            self.assertFalse(api.ready_gate.reserve(api, self.cfg, self.root, two))

    def review(self, key, author='producer'):
        self.add(key, 'blocked')
        with self.one:
            self.one.execute("UPDATE tasks SET title='[runway] review' WHERE id=?", (key,))
            for kind in ('created', 'blocked'):
                self.one.execute('INSERT INTO task_events(task_id,kind) VALUES(?,?)', (key, kind))
        return api.reserve(self.cfg, self.root, 'one', key, review=('a' * 64, author))

    def test_coordinator_registers_reviews_without_handwritten_permits(self):
        self.cfg['managed_ready'] = dict(board='one', epoch='e1', until=200, exclusive=True,
            limits={'slots': 4, 'cpu': 4}, permits={},
            review_template=dict(resources={'fixture': 'read'}, cost={'cpu': 1}))
        with patch.object(api.time, 'time', return_value=100):
            for key in self.keys:
                self.review(key)
        self.assertEqual(self.cfg['managed_ready']['permits'], {})
        self.assertEqual(self.status()['effective'], 'parallel')
        self.assertEqual(self.cycle(), self.keys)
        self.assertEqual(self.cycle(), [])
        self.cfg['managed_ready']['review_template']['resources']['fixture'] = 'write'
        self.assertEqual(self.status()['effective'], 'blocked')

    def test_approval_pins_cannot_fall_back_or_resurrect(self):
        self.cfg['managed_ready'] = dict(board='one', epoch='e1', until=200, exclusive=True,
            limits={'slots': 4, 'cpu': 4}, permits={},
            review_template=dict(resources={'fixture': 'read'}, cost={'cpu': 1}))
        with patch.object(api.time, 'time', return_value=100):
            with self.assertRaises(ValueError):
                self.review(self.keys[0], 'dev')
            self.review(self.keys[1])
        self.cfg['managed_ready']['epoch'] = 'new'
        self.assertEqual(self.cycle(), [])
        del self.cfg['managed_ready']
        self.assertEqual(self.cycle(), [])

    def test_disabled_board_and_unknown_claim_source_do_not_issue(self):
        with self.assertRaises(ValueError):
            self.review(self.keys[0])
        self.cfg['boards']['one']['release'] = False
        with self.assertRaises(ValueError):
            self.review(self.keys[1])
        self.assertEqual(api.read(self.root / 'reserves.json'), {})

    def test_doctor_flags_serial_planner_against_default_not_only_managed(self):
        # Keep the entire cron fixture inside this test's temporary root.
        folder = self.root / 'profile'
        (folder / 'cron').mkdir(parents=True)
        state = folder / 'staff-runway'
        state.mkdir()
        api.save(state / 'config.json', self.cfg)
        api.save(folder / 'cron/jobs.json', dict(jobs=[dict(script='parallel_capacity.py',
            prompt='One active assignment per specialist.')]))
        self.assertIn('serial-policy', api.report(self.cfg, state, 100).get('policy_drift', []))
        self.cfg['execution_mode'] = 'serial'
        api.save(state / 'config.json', self.cfg)
        self.assertNotIn('serial-policy', api.report(self.cfg, state, 100).get('policy_drift', []))

    def test_missing_current_configuration_cannot_reuse_stored_preference(self):
        from staff_runway_brief import planning_brief
        api.save(self.root / 'last.json', dict(checked=100, wakeAgent=False, execution=self.status()))
        closed = planning_brief(self.root, 101)
        self.assertTrue(closed['wakeAgent'])
        self.assertNotIn('execution', closed)
        self.assertNotIn('planning', closed)
