"""The coordinator owns its admissions, not an external scheduler."""
import unittest
import runway
import upgrade_doctor
import test_reservation_first as fixture


class Managed(unittest.TestCase):
    persist = fixture.Reservations.persist
    card = fixture.Reservations.card
    register = fixture.Reservations.register
    ready = fixture.Reservations.ready
    admit = fixture.Reservations.admit
    external = fixture.Reservations.external

    def setUp(self):
        fixture.Reservations.setUp(self)
        self.policy = self.cfg['managed_ready']
        self.policy.pop('exclusive')
        self.policy['authority'] = 'managed-reviews'
        self.persist()

    def mode(self):
        return runway.report(self.cfg, self.root)['execution']

    def test_two_reviews_and_existing_external_occupancy(self):
        self.external()
        self.register('one')
        self.register('three')
        self.assertEqual(set(self.admit()), {'one', 'three'})
        self.assertEqual(self.mode()['authority'], 'managed-reviews')
        self.assertEqual(self.mode()['external_claims'], 1)
        self.assertEqual(self.admit(), [])
        report, _ = upgrade_doctor._runtime(runway, self.root, self.cfg)
        codes = {f['code'] for f in report['findings']}
        self.assertNotIn('exclusive-unproved', codes)
        self.assertIn('managed-reviews-only', codes)
        self.assertFalse(report['activation']['operationally_verified'])

    def test_missing_or_conflicting_authority_blocks(self):
        for value in (None, 'other', '', False, []):
            self.policy['authority'] = value
            self.persist()
            self.assertEqual(self.mode()['effective'], 'blocked')
        self.policy.update(authority='managed-reviews', exclusive=True)
        self.persist()
        self.assertEqual(self.mode()['effective'], 'blocked')

    def test_untracked_work_halts_only_new_admission(self):
        self.register('one')
        self.assertEqual(self.admit(), ['one'])
        self.card('four', external=True)
        self.ready('four')
        self.register('three')
        self.assertEqual(self.admit(), [])
        self.assertEqual(self.mode()['effective'], 'blocked')
        self.assertEqual(self.one.execute('SELECT status FROM tasks').fetchone()[0], 'ready')

    def test_serial_override_and_generation_change(self):
        self.cfg['execution_mode'] = 'serial'
        self.persist()
        self.register('one')
        self.register('three')
        self.assertEqual(len(self.admit()), 1)
        self.policy.pop('authority')
        self.policy['exclusive'] = True
        self.persist()
        self.assertEqual(self.mode()['effective'], 'blocked')

    def test_no_write_no_single_board_no_explicit_permits(self):
        for edit in ({'review_template': {'resources': {'archive': 'write'}, 'cost': {'cpu': 1}}},
                     {'board': 'one'}, {'permits': {'unexpected': {}}}, {'snapshot_reviews': False}):
            self.cfg['managed_ready'] = dict(self.policy, **edit)
            self.persist()
            self.assertEqual(self.mode()['effective'], 'blocked')

    def test_disjoint_external_write_blocks_managed_admission(self):
        self.external(mode='write', resource='other')
        self.register('one')
        self.assertEqual(self.mode()['effective'], 'blocked')
        self.assertEqual(self.admit(), [])
        self.assertFalse(runway.read(self.root / runway.ready_gate.JOURNAL))
        self.assertEqual(self.one.execute('SELECT status FROM tasks').fetchone()[0], 'blocked')
        self.assertEqual(self.boards['four'].execute('SELECT status FROM tasks').fetchone()[0], 'ready')

    def test_malformed_unused_occupancy_blocks_managed_admission(self):
        self.register('one')
        for invalid in ([], {'four': []}, {'unknown': {}},
                        {'four': {'project': 'project-four', 'owner': 'dev',
                                  'resources': {'other': 'read'}, 'cost': {'cpu': True}}}):
            with self.subTest(invalid=invalid):
                self.policy['occupancy'] = invalid
                self.persist()
                self.assertEqual(self.mode()['effective'], 'blocked')
                self.assertEqual(self.admit(), [])
                self.assertFalse(runway.read(self.root / runway.ready_gate.JOURNAL))
                self.assertEqual(self.one.execute('SELECT status FROM tasks').fetchone()[0], 'blocked')
        self.policy.pop('occupancy')
        self.persist()
        self.assertEqual(self.admit(), ['one'])

    def test_external_oversubscription_warns_without_cancelling(self):
        self.register('one')
        self.assertEqual(self.admit(), ['one'])
        self.external(cost=3)
        self.assertIn('observed-over-capacity', self.mode()['restrictions'])
        self.assertEqual(self.mode()['effective'], 'blocked')
        self.assertEqual(self.admit(), [])
        for board in ('one', 'four'):
            self.assertEqual(self.boards[board].execute('SELECT status FROM tasks').fetchone()[0], 'ready')
