"""Reservation-first controls on disposable boards; no host worker launches."""
import json
import unittest
from unittest.mock import patch

import runway as api
import test_portfolio_reviews as fixtures


class Reservations(unittest.TestCase):
    setUp = fixtures.Portfolio.setUp
    card = fixtures.Portfolio.card
    register = fixtures.Portfolio.register
    ready = fixtures.Portfolio.ready
    claim = fixtures.Portfolio.claim
    admit = fixtures.Portfolio.admit
    persist = fixtures.Portfolio.persist

    def external(self, board='four', mode='read', resource='other', cost=1):
        self.card(board, external=True)
        self.ready(board)
        self.cfg['managed_ready'].setdefault('occupancy', {})[board] = {
            'project': 'project-' + board, 'owner': 'dev',
            'resources': {resource: mode}, 'cost': {'cpu': cost}}
        self.persist()

    def test_account_for_prior_work_without_giving_it_authority(self):
        self.external()
        self.register('one')
        self.register('three')
        self.assertEqual(set(self.admit()), {'one', 'three'})
        self.assertEqual(len(api.read(self.root / api.ready_gate.JOURNAL)), 2)
        self.assertEqual(api.report(self.cfg, self.root)['execution']['external_claims'], 1)
        self.assertEqual(self.boards['four'].execute('SELECT status FROM tasks').fetchone()[0], 'ready')
        self.assertEqual(self.admit(), [])

    def test_conflict_and_unknowns_are_not_discounted(self):
        self.external(mode='write', resource='archive')
        self.register('one')
        self.assertEqual(self.admit(), [])
        envelope = self.cfg['managed_ready']['occupancy']['four']
        envelope['resources']['archive'] = 'read'
        envelope['cost']['cpu'] = 3
        self.persist()
        self.assertEqual(self.admit(), [])
        envelope['cost']['cpu'] = 1
        envelope['owner'] = 'other'
        self.persist()
        self.assertEqual(self.admit(), [])
        envelope['owner'] = 'dev'
        self.persist()
        self.assertEqual(self.admit(), ['one'])

    def prepare(self, board):
        import hashlib
        from pathlib import Path
        data = b'public release fixture'
        artifact = self.root / 'review.zip'
        artifact.write_bytes(data)
        self.sha = hashlib.sha256(data).hexdigest()
        self.cfg['managed_ready']['snapshot_reviews'] = True
        self.persist()
        self.assertTrue(hasattr(api, 'prepare_review'))
        return Path(api.prepare_review(self.root, board, artifact, self.sha)['workspace'])

    def test_isolated_input_and_scratch_per_authorized_review(self):
        paths = [self.prepare(board) for board in ('one', 'two')]
        self.assertNotEqual(paths[0], paths[1])
        for path, board in zip(paths, ('one', 'two')):
            self.assertEqual((path / 'input').read_bytes(), b'public release fixture')
            self.assertEqual((path / 'input').stat().st_mode & 0o222, 0)
            self.assertTrue((path / 'scratch').is_dir())
            self.card(board)
            with self.boards[board] as db:
                db.execute('UPDATE tasks SET workspace_path=?', (str(path),))
        api.reserve(self.cfg, self.root, 'one', self.key, review=(self.sha, 'author'))
        self.assertEqual(self.admit(), ['one'])
        self.assertFalse(self.claim()['released'])
        self.ready('two')
        self.assertEqual(api.report(self.cfg, self.root)['execution']['effective'], 'parallel')
        (paths[0] / 'input').chmod(0o600)
        (paths[0] / 'input').write_bytes(b'changed')
        self.assertEqual(api.report(self.cfg, self.root)['execution']['effective'], 'blocked')

    def test_no_shared_workspace_or_silent_downgrade(self):
        work = self.prepare('one')
        for key in (self.key, 't_bbbbbbbb'):
            self.card('one', key)
            with self.one:
                self.one.execute('UPDATE tasks SET workspace_path=? WHERE id=?', (str(work), key))
            api.reserve(self.cfg, self.root, 'one', key, review=(self.sha, 'author'))
        self.assertEqual(len(self.admit()), 1)
        del self.cfg['managed_ready']['snapshot_reviews']
        self.persist()
        self.assertEqual(api.report(self.cfg, self.root)['execution']['effective'], 'blocked')

    def test_equivalent_scratch_path_spellings_conflict(self):
        work = self.prepare('one')
        for key, spelling in ((self.key, str(work)), ('t_bbbbbbbb', str(work) + '/')):
            self.card('one', key)
            with self.one:
                self.one.execute('UPDATE tasks SET workspace_path=? WHERE id=?', (spelling, key))
            api.reserve(self.cfg, self.root, 'one', key, review=(self.sha, 'author'))
        self.assertEqual(len(self.admit()), 1)
        self.assertEqual(len(api.read(self.root / api.ready_gate.JOURNAL)), 1)
        self.assertEqual(self.one.execute("SELECT COUNT(*) FROM tasks WHERE status='ready'").fetchone()[0], 1)

    def test_distinct_scratch_paths_can_both_be_reserved(self):
        for key in (self.key, 't_bbbbbbbb'):
            work = self.prepare('one')
            self.card('one', key)
            with self.one:
                self.one.execute('UPDATE tasks SET workspace_path=? WHERE id=?', (str(work), key))
            api.reserve(self.cfg, self.root, 'one', key, review=(self.sha, 'author'))
        self.assertEqual(len(self.admit()), 2)
        self.assertEqual(len(api.read(self.root / api.ready_gate.JOURNAL)), 2)
        self.assertEqual(self.one.execute("SELECT COUNT(*) FROM tasks WHERE status='ready'").fetchone()[0], 2)

    def test_portfolio_rejects_unisolated_defaults(self):
        self.cfg['managed_ready']['snapshot_reviews'] = False
        self.persist()
        self.assertEqual(api.report(self.cfg, self.root)['execution']['effective'], 'blocked')

    def test_untracked_ready_after_reservation_prevents_release(self):
        self.register('one')
        self.card('four', external=True)
        save = api.save
        def intervene(path, data):
            save(path, data)
            if path.name == api.ready_gate.JOURNAL:
                self.ready('four')
        with patch.object(api, 'save', side_effect=intervene):
            self.assertEqual(self.admit(), [])
        self.assertEqual(self.one.execute('SELECT status FROM tasks').fetchone()[0], 'blocked')
        self.assertFalse(api.read(self.root / api.ready_gate.JOURNAL))
        self.assertEqual(len(api.read(self.root / 'reserves.json')), 1)

    def test_policy_change_during_reservation_cannot_promote(self):
        self.register('one')
        save = api.save
        def revoke(path, data):
            save(path, data)
            if path.name == api.ready_gate.JOURNAL:
                save(self.root / 'config.json', dict(self.cfg, execution_mode='serial'))
        with patch.object(api, 'save', side_effect=revoke):
            self.assertEqual(self.admit(), [])
        self.assertFalse(api.read(self.root / api.ready_gate.JOURNAL))

    def test_changed_permissions_refuse_without_sending_or_losing_reserve(self):
        self.register('one')
        with self.one:
            self.one.execute("UPDATE tasks SET workspace_path=?", (str(self.root),))
        before = (self.root / 'reserves.json').read_bytes()
        self.assertEqual(self.admit(), [])
        self.assertEqual(before, (self.root / 'reserves.json').read_bytes())
        self.assertFalse((self.root / api.ready_gate.JOURNAL).exists())

    def test_stale_claim_never_crosses_a_policy_generation(self):
        self.register('one')
        self.assertEqual(self.admit(), ['one'])
        self.cfg['managed_ready']['epoch'] = 'replacement'
        self.persist()
        self.register('three')
        self.assertEqual(self.admit(), [])
        self.assertEqual(api.report(self.cfg, self.root)['execution']['effective'], 'blocked')

    def test_malformed_snapshot_does_not_make_whole_report_fail(self):
        self.register('one')
        workspace = self.one.execute('SELECT workspace_path FROM tasks').fetchone()[0]
        import shutil
        shutil.rmtree(workspace)
        result = api.report(self.cfg, self.root)
        self.assertEqual(result['invalid'], 1)
        self.assertEqual(self.admit(), [])

    def test_unverified_empty_template_never_reports_parallel(self):
        self.cfg['managed_ready']['review_template']['resources'] = {'archive': 'write'}
        self.persist()
        self.assertEqual(api.report(self.cfg, self.root)['execution']['effective'], 'blocked')
