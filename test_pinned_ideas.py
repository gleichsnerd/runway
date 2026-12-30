"""Pinned receipt wire correlation and non-effects on the disposable board."""
import json
import unittest

import test_desktop


@unittest.skipUnless(test_desktop.HOST, 'Pinned fixture needs the Hermes Desktop host')
class PinnedIdeas(unittest.TestCase):
    def test_public_readback_matches_original_stored_item_without_new_authority(self):
        fixture = test_desktop.Screen('test_page')
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        before = fixture.db.read_bytes()
        unsupported = fixture.client.post('/ideas', content=b'{}', headers={'Content-Type': 'text/plain'})
        self.assertEqual(unsupported.status_code, 415)
        self.assertEqual(unsupported.json(), {'detail': 'JSON required'})
        self.assertFalse((fixture.space / 'Intake').exists())
        response = fixture.client.post('/ideas', json={'item': 'c' * 32, 'idea': '  Preview\nblockers '})
        self.assertEqual(response.status_code, 200)
        self.assertIs(response.json()['authorized'], False)
        inbox = fixture.space / 'Intake'
        path, = (inbox / 'items').glob('*.json')
        raw = json.loads(path.read_bytes())
        view = fixture.client.get('/overview')
        self.assertEqual(view.headers['Cache-Control'], 'no-store')
        item, = view.json()['ideas']
        self.assertEqual((item['id'], item['item'], item['need'], item['opened']),
                         (path.stem, 'c' * 32, 'Preview blockers', raw['opened']))
        self.assertEqual((raw['item'], raw['need']), (item['item'], item['need']))
        self.assertEqual(list((inbox / 'receipts').glob('*.json')), [])
        self.assertEqual(fixture.db.read_bytes(), before)
