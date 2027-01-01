"""Exercise the actual repair command in a private, disposable directory."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


HERE = Path(__file__).resolve().parent


class Repairs(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / 'runway-upgrade.json'
        self.data = json.loads((HERE / 'upgrade.example.json').read_bytes())
        self.data['planner'] = 'CANARY custom instructions.\n' + self.data['planner'].replace('RC9:', 'RC5:')
        self.save()

    def save(self):
        self.path.write_text(json.dumps(self.data, indent=2))
        self.path.chmod(0o600)

    def cli(self, *args, status=0):
        proc = subprocess.run([sys.executable, '-B', str(HERE / 'upgrade_doctor.py'), *args],
                              input='', text=True, capture_output=True, cwd=self.root, timeout=8)
        self.assertNotIn('CANARY', proc.stdout + proc.stderr)
        self.assertEqual(proc.returncode, status, proc.stdout[:220])
        self.assertTrue(proc.stdout.startswith('{'), proc.stderr[:120])
        result = json.loads(proc.stdout)
        self.assertFalse(result['authorized'])
        return result

    def test_dry_run_then_verified_repair(self):
        old = self.path.read_bytes()
        plan = self.cli('--fix', '--dry-run', status=1)
        self.assertEqual(plan['mode'], 'preview')
        self.assertEqual(plan['changes'], [{'source': 'planner', 'code': 'refresh-contract'}])
        self.assertEqual(list(self.root.iterdir()), [self.path])
        self.assertEqual(old, self.path.read_bytes())
        result = self.cli('--fix')
        self.assertEqual(result['mode'], 'applied')
        self.assertEqual(result['changes'], plan['changes'])
        self.assertEqual(result['findings'], [])
        self.assertEqual(json.loads(self.path.read_bytes())['planner'],
                         self.data['planner'].replace('RC5:', 'RC9:'))
        backup = self.root / result['backup']
        self.assertEqual(backup.read_bytes(), old)
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.cli('--fix')['changes'], [])
        self.assertEqual(len(list(self.root.iterdir())), 2)

    def test_managed_sections_only_and_no_permission_grant(self):
        self.data = json.loads((HERE / 'upgrade.parallel.example.json').read_bytes())
        self.data['planner'] = ('CANARY custom instructions.\n[runway:planner]\n'
                                'Use runway-advise.\nRC6: require contract 1 and matching plannerDecision.\n'
                                'One active assignment per specialist.\n[/runway:planner]')
        self.data['watch'] = ('[runway:watch]\nPreserve serial admission.\n[/runway:watch]\n'
                              'CANARY preserve deployment hold.')
        self.save()
        report = self.cli('--fix', status=1)
        self.assertEqual({c['source'] for c in report['changes']}, {'planner', 'watch'})
        self.assertIn('not-enabled', {f['code'] for f in report['findings']})
        saved = json.loads(self.path.read_bytes())
        self.assertEqual(saved['activation'], self.data['activation'])
        self.assertEqual(saved['agents'], self.data['agents'])
        self.assertTrue(saved['watch'].endswith('CANARY preserve deployment hold.'))
        self.assertIn('overdue intake', saved['watch'])
        self.assertIn('serial admission', saved['watch'])
        self.assertEqual(self.cli('--fix', status=1)['changes'], [])

    def test_no_repair_with_wrong_build_or_changed_policy(self):
        for mismatch in ('installed', 'current', 'target'):
            self.set_input(mismatch)
            self.save()
            before = self.path.read_bytes()
            self.assertEqual(self.cli('--fix', status=1)['changes'], [])
            self.assertEqual(self.path.read_bytes(), before)

    def set_input(self, mismatch):
        self.data = json.loads((HERE / 'upgrade.parallel.example.json').read_bytes())
        self.data['planner'] = self.data['planner'].replace('RC7:', 'RC6:')
        self.data['activation'][mismatch] = {'installed': '1.1.0-rc.6', 'current': False,
                                            'target': 'serial'}[mismatch]

    def test_custom_block_and_unsafe_paths_never_rewritten(self):
        self.data['planner'] = '[runway:planner]\n' + self.data['planner'] + '\n[/runway:planner]'
        self.save()
        before = self.path.read_bytes()
        self.assertEqual(self.cli('--fix', status=1)['changes'], [])
        link = self.root / 'link.json'
        link.symlink_to(self.path)
        self.cli('--file', str(link), '--fix', status=2)
        self.cli('--dry-run', status=2)
        self.assertEqual(self.path.read_bytes(), before)
        self.path.chmod(0o644)
        self.cli('--fix', status=2)

    def test_write_failure_and_rollback(self):
        from unittest.mock import patch
        import upgrade_doctor as doctor
        old = self.path.read_bytes()
        with patch.object(doctor.os, 'replace', side_effect=OSError('busy')):
            with self.assertRaises(OSError):
                doctor._bundle(self.path, True)
        self.assertEqual(self.path.read_bytes(), old)
        with self.assertRaises(ValueError):
            doctor._publish(self.path, old, b'{}', ([], {}))
        self.assertEqual(self.path.read_bytes(), old)
        self.assertEqual(list(self.root.iterdir()), [self.path])
