from contextlib import closing
import os
from pathlib import Path
import pty
import sqlite3
import subprocess
import sys
import unittest

import test_adoption
import test_unified_doctor
from upgrade_doctor import render


class Feedback(unittest.TestCase):
    def setUp(self):
        self.lab = test_unified_doctor.Unified()
        self.addCleanup(self.lab.doCleanups)
        self.lab.setUp()

    def test_repair_then_repeat(self):
        lab = self.lab
        lab.empty_board()
        preview = lab.invoke('--fix', '--dry-run', status=1)
        result = lab.invoke('--fix', status=1)
        self.assertEqual(preview['changes'], result['changes'])
        self.assertIn('Applied:', render(result))
        before = lab.config.read_bytes()
        for args, label in [(('--fix',), 'No changes made.'),
                            (('--fix', '--dry-run'), 'Preview: no automatic repairs available.')]:
            report = lab.invoke(*args, status=1)
            self.assertEqual(report['changes'], [])
            self.assertEqual(lab.config.read_bytes(), before)
            text = render(report)
            self.assertIn(label, text)
            self.assertIn('managed_ready', text)
            self.assertIn('observe-only', text)
            self.assertIn('Findings remaining: ' + str(len(report['findings'])), text)

    def test_missing_inventory_is_not_a_clean_preview(self):
        text = render(self.lab.invoke('--fix', '--dry-run', status=2))
        self.assertIn('Checks incomplete', text)
        self.assertNotIn('no automatic repairs available', text)
        self.assertNotIn('Apply with', text)

    def test_late_inventory_failure_withholds_repair_in_both_formats(self):
        lab = test_adoption.Adoption()
        self.addCleanup(lab.doCleanups)
        lab.setUp()
        lab.jobs[1].update(owner_plugin='staff-runway', prompt=(
            '[runway:watch]\nPreserve serial admission.\n[/runway:watch]'))
        lab.save()
        good = lab.invoke('--fix', '--dry-run', status=1)
        self.assertTrue(good['changes'])
        token = good['adoption'][0]['token']
        with closing(sqlite3.connect(lab.db)) as conn, conn:
            conn.execute('ALTER TABLE task_runs ADD COLUMN error TEXT')
        files = [lab.store, lab.config, lab.db]
        before = [p.read_bytes() for p in files]
        for args in (('--dry-run',), (), ('--dry-run', '--adopt', token), ('--adopt', token)):
            with self.subTest(args=args):
                report = lab.invoke('--json', '--fix', *args, status=2)
                self.assertIn('inventory-unavailable', {f['code'] for f in report['findings']})
                self.assertEqual(report.get('adoption', []), [])
                self.assertEqual(report.get('changes', []), [])
                self.assertEqual(report['repair'], 'incomplete')
        fd, tty = pty.openpty()
        command = Path(__file__).with_name('runway.py')
        try:
            job = subprocess.Popen([sys.executable, '-B', str(command), 'doctor', '--fix', '--dry-run'],
                                   stdout=tty, stderr=subprocess.PIPE, cwd=lab.root,
                                   env=dict(os.environ, HOME=str(lab.root), HERMES_HOME=str(lab.root)))
            os.close(tty)
            tty = None
            text = os.read(fd, 8192).decode()
            _, err = job.communicate(timeout=10)
            self.assertEqual(job.returncode, 2, err)
            self.assertIn('Checks incomplete', text)
            self.assertNotIn('--adopt', text)
            self.assertNotIn('Apply with', text)
        finally:
            os.close(fd)
            if tty is not None:
                os.close(tty)
        self.assertEqual([p.read_bytes() for p in files], before)
