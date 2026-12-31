"""Offline upgrade preflight; only synthetic policy excerpts."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


def sample(**changes):
    return dict(dict(version='1.1.0-rc.3', contract=None, decision=None,
                     agents='Keep observe-only. Require independent review.',
                     planner='Run runway-advise. On RC3 use direct advice only.',
                     watch='Check overdue intake each pass.', settled=[]), **changes)


class Doctor(unittest.TestCase):
    def check(self, data, status=1):
        path = Path(__file__).with_name('upgrade_doctor.py').resolve()
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run([sys.executable, '-B', str(path)], cwd=tmp,
                                    input=json.dumps(data).encode(), capture_output=True, timeout=5)
            self.assertEqual(list(Path(tmp).iterdir()), [])
        self.assertEqual(result.returncode, status, result.stderr[:180])
        self.assertNotIn(b'CANARY', result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertFalse(report['authorized'])
        return {x['code']: x for x in report['findings']}

    def test_unscoped_requirement_after_fallback(self):
        planner = 'Run runway-advise. On RC3 use direct advice. For subsequent compatible installs require planning contract 1. Require plannerDecision consistent with advice.'
        self.assertEqual(self.check(sample(planner=planner))['field-scope']['line'], 1)

    def test_version_branches(self):
        policy = ('Run runway-advise.\nA. Verified RC3: direct advice only, no plannerDecision field.\n'
                  'B. Later approved builds ONLY: require planning contract 1 and plannerDecision.')
        self.assertFalse(self.check(sample(planner=policy), 0))
        self.assertFalse(self.check(sample(planner=policy, version='1.1.0-rc.4', contract=1,
                                           decision='consider-blocked'), 0))
        self.assertIn('probe-mismatch', self.check(sample(version='1.1.0-rc.4')))
        self.assertIn('missing-contract-rule', self.check(sample(version='1.1.0-rc.4', contract=1,
                                                               decision='consider-blocked')))

    def test_shipped_coordinator(self):
        here = Path(__file__).resolve().parent
        example = json.loads((here / 'upgrade.example.json').read_text())
        example['planner'] = (here / 'coordinator.txt').read_text()
        self.assertFalse(self.check(example, 0))

    def test_mixed_line(self):
        policy = ('RC3: use direct advice only.\nRC4: require contract 1 and plannerDecision '
                  'with runway-advise. RC3 must require plannerDecision.')
        for changes in ({}, dict(version='1.1.0-rc.4', contract=1, decision='consider-blocked')):
            with self.subTest(changes=changes):
                self.assertIn('field-scope', self.check(sample(planner=policy, **changes)))

    def test_prohibition(self):
        self.assertFalse(self.check(sample(agents='Keep observe-only. Never bypass independent review.'), 0))

    def test_policy(self):
        findings = self.check(sample(agents='CANARY\nRC3 must require plannerDecision.\nAuto-approve proposals.\nReopen `old-item`.', settled=['old-item'], watch='Check scheduler success.'))
        self.assertEqual(findings['field-scope']['line'], 2)
        self.assertTrue({'authority', 'stale-handoff', 'missing-gate', 'follow-up'} <= findings.keys())

    def test_generic_terms_are_not_retired_work(self):
        policy = 'Require independent review of each revision. Check duplicates. Keep observe-only.'
        self.assertFalse(self.check(sample(agents=policy, settled=['revision', 'duplicates']), 0))

    def test_incomplete_rc3_wiring(self):
        self.assertIn('missing-direct-rule', self.check(sample(planner='Run runway-advise.')))

    def test_unknown_or_missing(self):
        for data in (None, {}, sample(version='future'), sample(planner=''), sample(contract=True)):
            self.assertIn('invalid-input', self.check(data, 2))

class Activation(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(Path(__file__).with_name('upgrade.example.json').read_text())

    def audit(self, status=1):
        proc = subprocess.run([sys.executable, '-B', str(Path(__file__).with_name('upgrade_doctor.py'))],
                              input=json.dumps(self.data), capture_output=True, text=True, timeout=5)
        self.assertEqual(proc.returncode, status, proc.stdout[:240])
        self.assertNotIn('CANARY', proc.stdout + proc.stderr)
        result = json.loads(proc.stdout)
        self.assertFalse(result['authorized'])
        return result

    def test_parallel_target_and_three_serial_sources(self):
        self.data.pop('activation', None)
        self.data['agents'] += '\nTarget: parallel reviews. Current enforced limit: one active assignment per specialist.'
        self.data['planner'] += '\nOne active assignment per specialist.'
        self.data['watch'] += '\nPreserve serial admission. CANARY'
        report = self.audit()
        self.assertEqual([(f['source'], f['line']) for f in report['findings']
                          if f['code'] == 'serial-policy'],
                         [('agents', 2), ('planner', 3), ('watch', 2)])
        self.assertIn('activation-unknown', {f['code'] for f in report['findings']})

    def target(self):
        self.data.update(version='1.1.0-rc.8', planner='Use runway-advise. RC8: require contract 1 and plannerDecision.')
        self.data['activation'] = dict(target='parallel', installed='1.1.0-rc.8',
                                       configured=True, enabled=True, exclusive=True,
                                       isolated=True, current=True, scope='demo', revision='a1', runs=[])
        return self.data['activation']

    def test_installed_not_configured_or_operational(self):
        a = self.target()
        a.update(configured=False, enabled=False, exclusive=None, isolated=None)
        report = self.audit()
        self.assertEqual(report['activation'], dict(installed=True, configured=False, enabled=False,
                                                  operationally_verified=False))
        codes = {f['code'] for f in report['findings']}
        self.assertTrue({'not-configured', 'not-enabled', 'exclusive-unproved',
                         'isolation-unproved', 'overlap-unverified'} <= codes)

    def test_missing_rc8_evidence_never_silent(self):
        self.target()
        del self.data['activation']
        self.assertIn('activation-unknown', {f['code'] for f in self.audit()['findings']})

    def test_invalid_or_stale_evidence(self):
        for change in (dict(enabled=1), dict(current='yes'), dict(extra=True)):
            self.target().update(change)
            self.audit(2)
        self.target().update(current=False, installed='1.1.0-rc.7')
        report = self.audit()
        self.assertTrue({'version-mismatch', 'stale-evidence'} <= {f['code'] for f in report['findings']})
        self.assertFalse(report['activation']['operationally_verified'])

    def observed(self):
        a = self.target()
        row = dict(scope='demo', revision='a1', run=1, card='first', owner='dev',
                   session='one', scratch='first', bound=100, ended=140, status='done')
        a['runs'] = [row, dict(row, run=2, card='second', session='two', scratch='second', bound=120)]
        return a

    def test_strict_overlap_only_with_consistent_policy(self):
        self.observed()
        self.assertTrue(self.audit(0)['activation']['operationally_verified'])
        for delta in (dict(scope='other'), dict(revision='old'), dict(ended=120),
                      dict(owner='other'), dict(status='ready'), dict(card='first'),
                      dict(session='one'), dict(scratch='first'), dict(bound=140, ended=150)):
            with self.subTest(delta=delta):
                self.observed()['runs'][1].update(delta)
                self.assertFalse(self.audit()['activation']['operationally_verified'])
        self.observed()
        self.data['watch'] += ' Keep the live one-active ceiling.'
        self.assertFalse(self.audit()['activation']['operationally_verified'])

    def test_deliberate_serial_and_malformed_input(self):
        a = self.target()
        a.update(target='serial', configured=False, enabled=False)
        self.data['planner'] += ' Preserve serial admission.'
        self.assertFalse(self.audit(0)['activation']['operationally_verified'])
        for change in (dict(installed=7), dict(runs=[{}]), dict(runs=[None])):
            self.target().update(change)
            self.audit(2)

    def test_target_in_another_source_and_retired_rule(self):
        self.data['planner'] += ' One active assignment per specialist.'
        self.data['watch'] += ' Target: parallel reviews.'
        self.assertIn('serial-policy', {x['code'] for x in self.audit()['findings']})
        self.data['planner'] = self.data['planner'].replace('One active', 'Historical: one active')
        self.assertNotIn('serial-policy', {x['code'] for x in self.audit()['findings']})

    def test_rule_order_and_retired_cap(self):
        self.data['planner'] += ' One active assignment per specialist. Target: parallel operation.'
        self.assertIn('serial-policy', {x['code'] for x in self.audit()['findings']})
        self.observed()
        self.data['planner'] = 'Use runway-advise. Require contract 1, label runway-advise and matching plannerDecision.'
        self.data['agents'] += ' No fixed assignment cap per specialist.'
        self.data['watch'] += ' Two total Ready or running per specialist.'
        codes = {x['code'] for x in self.audit()['findings']}
        self.assertIn('fixed-owner-cap', codes)
        self.assertNotIn('missing-contract-rule', codes)

    def test_no_claim_for_a_build_without_managed_admission(self):
        self.observed()['installed'] = '1.1.0-rc.6'
        self.data['version'] = '1.1.0-rc.6'
        self.assertIn('unsupported-capability', {x['code'] for x in self.audit()['findings']})

    def test_explicit_prohibition_is_not_an_enable_request(self):
        self.data['agents'] += ' Do not allow parallel reviews.'
        self.audit(0)
        self.observed()
        self.assertFalse(self.audit()['activation']['operationally_verified'])
        a = self.target()
        a.update(target='serial', enabled=False, configured=False)
        self.data['watch'] += ' Never allow concurrent assignments.'
        self.audit(0)

    def test_retired_vs_active_numeric_limit(self):
        self.observed()
        self.data['agents'] += ' No fixed assignment cap per specialist.'
        self.data['planner'] += ' Remove the old two assignments per specialist cap.'
        self.audit(0)
        self.data['watch'] += ' At most 2 active assignments per specialist.'
        self.assertIn('fixed-owner-cap', {f['code'] for f in self.audit()['findings']})

    def test_reversed_attempt_cannot_hide_behind_good_pair(self):
        a = self.observed()
        a['runs'].append(dict(a['runs'][0], run=3, bound=170, ended=90))
        self.audit(2)

    def test_serial_intervals_are_not_parallel(self):
        a = self.observed()
        a.update(target='serial', enabled=False, configured=False)
        a['runs'][1].update(bound=140, ended=160)
        self.audit(0)
        a['runs'][1]['bound'] = 139
        self.assertIn('target-conflict', {f['code'] for f in self.audit()['findings']})
