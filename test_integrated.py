"""Cross-component checks; no live configuration or worker dispatch."""
import unittest
from unittest.mock import patch

import runway
import test_ready_gate
import upgrade_doctor


class Integrated(unittest.TestCase):
    def test_portfolio_policy_is_not_worker_proof(self):
        test_ready_gate.Gate.setUp(self)
        self.cfg['managed_ready'] = dict(boards=list(self.cfg['boards']), snapshot_reviews=True,
            epoch='lab', until=500, exclusive=True, permits={}, limits={'slots': 2, 'cpu': 2},
            review_template=dict(resources={'archive': 'read'}, cost={'cpu': 1}))
        runway.save(self.root / 'config.json', self.cfg)
        with patch.object(runway.time, 'time', return_value=100):
            self.assertEqual(runway.report(self.cfg, self.root)['execution']['effective'], 'parallel')
            report, _ = upgrade_doctor._runtime(runway, self.root, self.cfg)
            self.assertFalse(report['activation']['operationally_verified'])
            self.assertIn('activation-unverified', {f['code'] for f in report['findings']})
            self.assertFalse((self.root / 'ready-claims.json').exists())
            self.assertEqual(runway.load(self.root), self.cfg)
