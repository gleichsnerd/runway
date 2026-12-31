"""Reproduce shared scheduler drift without real jobs or operator text."""
import json
import unittest
from importlib.util import find_spec

import runway
import test_unified_doctor as fixture


class Adoption(unittest.TestCase):
    invoke = fixture.Unified.invoke

    def setUp(self):
        fixture.Unified.setUp(self)
        fixture.Unified.empty_board(self)
        import sqlite3
        db = sqlite3.connect(self.db)
        db.execute('CREATE TABLE task_links(parent_id,child_id)')
        db.close()
        self.workspace = self.root / 'project'
        self.workspace.mkdir()
        (self.workspace / 'AGENTS.md').write_text('Target: parallel reviews. No fixed assignment cap per specialist.')
        self.cfg['boards']['lab']['workspace'] = str(self.workspace)
        self.config.write_text(json.dumps(self.cfg))
        self.store = self.root / 'cron' / 'jobs.json'
        self.store.parent.mkdir()
        self.jobs = [dict(id=role, script=script, enabled=True, schedule={'minutes': 5},
                          prompt='CANARY custom text.\nOne active assignment per specialist; never interrupt running work.\n'
                                 'Staff Runway only · Independent cards and execution capacity (AGENTS.md). '
                                 'Keep the live one-active ceiling, existing per-run limits and all holds. '
                                 'RC7 two-way concurrency is a target only, never a grant.\nEnd CANARY')
                     for role, script in [('planner','parallel_capacity.py'), ('watch','portfolio_watch.py')]]
        self.save()

    def save(self):
        self.store.write_text(json.dumps(dict(jobs=self.jobs)))

    def test_conditional_exception_does_not_mask_another_ban(self):
        self.jobs[0]['prompt'] = ('Do not add concurrent assignments except as separately authorized '
                                  'and verified under the Staff Runway rules below.\n'
                                  'Staff Runway only · Independent cards and execution capacity (AGENTS.md). '
                                  'No fixed assignment count per specialist in this prompt.\n'
                                  'Never add concurrent assignments.')
        self.save()
        report = self.invoke(status=1)
        self.assertEqual([f['line'] for f in report['findings']
                          if f['source'] == 'planner' and f['code'] == 'serial-policy'], [3])

    def test_first_staffing_report_exposes_drift_without_writing(self):
        before = self.store.read_bytes()
        report = runway.report(self.cfg, self.state, 100)
        self.assertTrue(report['wakeAgent'])
        self.assertIn('serial-policy', report.get('policy_drift', []))
        self.assertNotIn('CANARY', json.dumps(report))
        self.assertEqual(self.store.read_bytes(), before)

    @unittest.skipUnless(find_spec('cron'), 'Host scheduler required')
    def test_preview_and_explicit_migration_preserves_custom_settings(self):
        before = self.store.read_bytes()
        result = self.invoke('--fix', '--dry-run', status=1)
        offers = result.get('adoption', [])
        self.assertEqual(len(offers), 2)
        self.assertEqual(self.store.read_bytes(), before)
        self.invoke('--fix', status=1)
        self.assertEqual(self.store.read_bytes(), before)
        args = ['--fix']
        for offer in offers:
            args.extend(['--adopt', offer['token']])
        preview = self.invoke(*args, '--dry-run', status=1)
        self.assertEqual(len(preview['changes']), 2)
        self.assertEqual(self.store.read_bytes(), before)
        result = self.invoke(*args, status=1)
        self.assertEqual(result['repair'], 'applied')
        self.assertFalse(result.get('adoption'))
        self.assertNotIn('serial-policy', [f['code'] for f in result['findings']])
        current = json.loads(self.store.read_bytes())['jobs']
        for old, new in zip(self.jobs, current, strict=True):
            self.assertEqual(new, dict(old, prompt=new['prompt']))
            self.assertTrue(new['prompt'].startswith('CANARY custom text.'))
            self.assertTrue(new['prompt'].endswith('End CANARY'))
            self.assertIn('other projects', new['prompt'])
        self.assertEqual(json.loads((self.state / result['prompt_backup']).read_bytes()),
                         {j['id']: j['prompt'] for j in self.jobs})
        self.assertEqual(self.invoke('--fix', status=1)['changes'], [])

    def test_stale_foreign_ambiguous_and_offline_targets(self):
        token = self.invoke(status=1)['adoption'][0]['token']
        for flags in [('--adopt', token), ('--fix','--adopt',token,'--stdin'),
                      ('--fix','--adopt',token,'--adopt',token)]:
            self.invoke(*flags, status=2)
        job = self.jobs[0]
        for changes in [dict(prompt=job['prompt'] + ' edited'), dict(owner_plugin='other'),
                        dict(enabled=False), dict(id='changed'), dict(script='other.py')]:
            self.jobs[0] = dict(job, **changes)
            self.save()
            before = self.store.read_bytes()
            self.invoke('--fix', '--adopt', token, status=2)
            self.assertEqual(before, self.store.read_bytes())
        self.jobs[0] = job
        self.jobs.append(dict(job, id='duplicate'))
        self.save()
        self.invoke('--fix', '--adopt', token, status=2)

    def test_legacy_preview_lists_exact_edits_not_custom_text(self):
        for offer in self.invoke(status=1)['adoption']:
            changes = offer.get('edits', [])
            self.assertEqual(len(changes), 2)
            self.assertIn('One active assignment per specialist', str(changes))
            self.assertIn('No fixed assignment count', str(changes))
            self.assertNotIn('CANARY', str(changes))

    def test_unrelated_custom_prose_is_not_a_template(self):
        self.jobs[0]['prompt'] = self.jobs[0]['prompt'].replace(
            'One active assignment', 'Remember this example: One active assignment')
        self.save()
        report = self.invoke(status=1)
        self.assertNotIn('planner', [a['source'] for a in report['adoption']])

    def test_changed_or_missing_scope_does_not_silence_a_prohibition(self):
        self.jobs[0]['prompt'] = ('Do not add concurrent assignments except as separately authorized '
                                  'and verified under the Staff Runway rules below.')
        self.save()
        self.assertIn('serial-policy', [f['code'] for f in self.invoke(status=1)['findings']
                                        if f['source'] == 'planner'])

    def test_pause_after_preview_invalidates_adoption_without_writes(self):
        job = self.jobs[0]
        job['state'] = 'scheduled'
        self.save()
        token = self.invoke(status=1)['adoption'][0]['token']
        for marker in [dict(paused_at='2026-01-01T00:00:00Z'), dict(state=' paused ')]:
            self.jobs[0] = dict(job, **marker)
            self.save()
            before = self.store.read_bytes(), self.config.read_bytes(), sorted(self.state.iterdir())
            report = self.invoke(status=1)
            self.assertIn('planner-paused', [f['code'] for f in report['findings']])
            self.assertNotIn(token, [a['token'] for a in report.get('adoption', [])])
            for flags in [('--dry-run',), ()]:
                self.invoke('--fix', '--adopt', token, *flags, status=2)
                self.assertEqual(before, (self.store.read_bytes(), self.config.read_bytes(),
                                          sorted(self.state.iterdir())))

    def test_pause_marker_protects_owned_template_too(self):
        import upgrade_doctor as doctor
        job = self.jobs[1]
        job.update(owner_plugin='staff-runway', state='scheduled', paused_at=123,
                   prompt='[runway:watch]\nPreserve serial admission.\n[/runway:watch]')
        self.save()
        result = self.invoke('--fix', '--dry-run', status=1)
        self.assertNotIn('watch', [c['source'] for c in result['changes']])
        with self.assertRaises(ValueError):
            doctor._replacement(job, 'watch', '1.1.0-rc.8')

    def test_conflicting_correction_ownership_can_be_adopted_separately(self):
        for job in self.jobs:
            job['prompt'] = ('CANARY. The delivery watch owns corrections, not the planner: '
                             'one reproducible defect at a time to the original owner, no duplicate '
                             'or unchanged rejection retry.\nStaff Runway only · Independent cards '
                             'and execution capacity (AGENTS.md). Preserve all holds.')
        self.save()
        report = self.invoke(status=1)
        self.assertEqual({f['source'] for f in report['findings'] if f['code']=='correction-owner-conflict'},
                         {'planner', 'watch'})
        self.assertEqual(len(report.get('adoption', [])), 2)
        self.assertIn('correction-owner-conflict', runway.report(self.cfg, self.state, 200)['policy_drift'])
        for job in self.jobs:
            job['prompt'] = ('The shared planner alone allocates corrections. '
                             'The delivery watch verifies pickup and never allocates.')
        self.save()
        self.assertNotIn('correction-owner-conflict', [f['code'] for f in self.invoke(status=1)['findings']])
