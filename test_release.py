"""Verify the actual combined prerelease, not just individual components."""
import json
from pathlib import Path
import unittest

import build_runtime


class Release(unittest.TestCase):
    def test_runtime_members_and_version(self):
        for name in ('blocker_recovery.py', 'ready_gate.py', 'initiative_continuity.py',
                     'continuity_cli.py', 'rc7_overlap.py', 'provider_recovery.py'):
            self.assertIn(name, build_runtime.FILES)
        root = Path(__file__).resolve().parent
        self.assertIn('version: 1.1.0-rc.9', (root / 'plugin.yaml').read_text())
        self.assertEqual(json.loads((root / 'dashboard/manifest.json').read_text())['version'],
                         '1.1.0-rc.9')

    def test_packaged_continuity(self):
        import test_initiative_continuity as fixtures
        import test_handoff
        from unittest.mock import Mock
        import sys
        plugin = sys.modules[test_handoff.handoff.__package__]
        host = Mock()
        plugin.register(host)
        commands = {c.args[0]: c.args[-1] for c in host.register_cli_command.call_args_list}
        self.assertIn('runway-continuity', commands)
        example = json.loads((Path(__file__).parent / 'continuity.example.json').read_text())
        report = plugin.continuity_cli.inspect(json.dumps(example))
        self.assertEqual(report['scopes'][0]['counts']['orphaned'], 1)
        self.assertFalse(report['runtime_attestation'])
        expected, cut = fixtures.queued()
        data = dict(scenario=fixtures.scenario(expected), cuts=[cut], at=1000)
        output = plugin.continuity_cli.inspect(json.dumps(data))
        self.assertEqual(output['scopes'][0]['counts']['planning_gaps'], 2)
        for bad in ('{}', '{"at":1,"at":2}', ' ' * 65537):
            with self.assertRaises(ValueError):
                plugin.continuity_cli.inspect(bad)

    def test_cli_distinguishes_known_empty_from_missing(self):
        import io
        from unittest.mock import patch
        import test_handoff
        import test_initiative_continuity as fixtures
        import sys
        plugin = sys.modules[test_handoff.handoff.__package__]
        from unittest.mock import Mock
        plugin.register(Mock())
        expected, cut = fixtures.empty()
        data = dict(scenario=fixtures.scenario(expected), cuts=[cut], at=1000)
        with patch('sys.stdin') as stream, patch('sys.stdout', new_callable=io.StringIO) as output:
            stream.buffer.read.return_value = json.dumps(data).encode()
            plugin.continuity_cli.run(None)
            self.assertEqual(json.loads(output.getvalue())['scopes'][0]['status'], 'fixture_known_empty')
            data['cuts'] = []
            stream.buffer.read.return_value = json.dumps(data).encode()
            with self.assertRaises(SystemExit) as refused:
                plugin.continuity_cli.run(None)
            self.assertEqual(refused.exception.code, 2)
