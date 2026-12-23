import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class Intake(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / 'inbox'
        self.idea = dict(project='p01', board='b01', source='handoff', item='one',
                         opened=123, need='CANARY', acceptance='No duplicate')

    def call(self, action, data=None, code=0):
        proc = subprocess.run([sys.executable, '-B', str(Path(__file__).with_name('intake.py')),
                               str(self.root), 'p01', 'b01', action], input=json.dumps(data),
                              text=True, capture_output=True, timeout=5)
        self.assertEqual(proc.returncode, code, proc.stderr[:120])
        self.assertNotIn('CANARY', proc.stdout + proc.stderr)
        self.assertFalse(json.loads(proc.stdout)['authorized'])
        return json.loads(proc.stdout)

    def test_restart(self):
        result = self.call('submit', self.idea)
        self.assertEqual(result, self.call('submit', self.idea))
        self.call('submit', self.idea | {'opened': 999}, 2)
        self.assertEqual(self.call('pending')['items'], [result['key']])
        receipt = dict(key=result['key'], disposition='withdrawn', evidence='owner-note')
        self.call('settle', receipt)
        self.call('settle', receipt)
        self.call('settle', dict(receipt, disposition='filed'), 2)
        self.assertEqual(self.call('pending')['items'], [])
        self.assertEqual(result, self.call('submit', self.idea))
        self.assertEqual(self.call('pending')['items'], [])

    def test_isolation(self):
        for edit in ({'project':'other'}, {'board':'other'}, {'approved':True},
                     {'item':'../bad'}, {'opened':True}, {'need':''}, {'acceptance':' '},
                     {'acceptance':None}, {'need':'two\nlines'}):
            self.call('submit', self.idea | edit, 2)
        result = self.call('submit', self.idea)
        self.call('settle', dict(key='0'*64, disposition='filed', evidence='wrong'), 2)
        (self.root / 'items' / (result['key']+'.json')).write_text('{}')
        self.call('pending', code=2)

    def test_unrefined(self):
        key = self.call('submit', self.idea | {'acceptance': ''})['key']
        self.assertEqual(self.call('pending')['items'], [key])

    def test_newer_unicode(self):
        import intake
        self.assertEqual(intake.refused('fine \u20c1 text'), None)
        self.assertEqual(intake.refused('a\u00a0b\u200b'), 0xa0)
        self.call('submit', self.idea | {'item': 'two', 'need': 'Price in \u20c1 riyal'})
        for n, bad in enumerate(('a\u200b', 'a\ue000', 'a\ufffe', 'a\ufdd0', 'a\u00a0b')):
            self.call('submit', self.idea | {'item': f'bad{n}', 'need': bad}, 2)

    def test_changed_record(self):
        result = self.call('submit', self.idea)
        path = self.root / 'items' / (result['key']+'.json')
        doc = json.loads(path.read_text())
        doc['need'] = 'Changed'
        path.write_text(json.dumps(doc))
        self.call('pending', code=2)

    def test_orphan_receipt(self):
        key = self.call('submit', self.idea)['key']
        self.call('settle', dict(key=key, disposition='filed', evidence='card-a'))
        (self.root / 'items' / (key+'.json')).unlink()
        self.call('pending', code=2)

    def test_scoped_submission(self):
        self.call('submit', self.idea)
        import intake
        with self.assertRaises(ValueError):
            intake.execute(self.root, 'other', 'b01', 'pending')
        self.assertEqual(len(self.call('pending')['items']), 1)

    def test_native_registration(self):
        import argparse
        from unittest.mock import Mock
        import intake
        host = Mock()
        intake.register(host)
        name, _, setup, run = host.register_cli_command.call_args.args
        self.assertEqual(name, 'runway-intake')
        parser = argparse.ArgumentParser()
        setup(parser)
        args = parser.parse_args([str(self.root), 'p01', 'b01', 'pending'])
        self.assertFalse(self.root.exists())
        with self.assertRaises(SystemExit) as failure:
            run(args)
        self.assertEqual(failure.exception.code, 2)
        self.assertFalse(self.root.exists())
