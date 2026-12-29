"""Synthetic project handoff regressions."""
import copy
import unittest

import importlib.util
from pathlib import Path
import sys

# Load the plugin as a package even when the checkout has a hyphenated name.
_spec = importlib.util.spec_from_file_location('runway_under_test', Path(__file__).with_name('__init__.py'))
_package = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _package
_spec.loader.exec_module(_package)
handoff = importlib.import_module('runway_under_test.handoff')


def fixture():
    policy = dict(project='demo', board='alpha', workspace='space', domain='team',
                  revision=3, enrollment='observe-only', autonomy='delegated',
                  stages=['design'], current=True)
    steps = [dict(key=key, owner=owner, stage=stage, since=100, state='missing',
                  approved=True, prerequisites=True, hold=False, attempt=None,
                  bound=None, reviewer='check', exact=False)
             for key, owner, stage in [('code', 'dev', 'implementation'),
                                       ('ui', 'design', 'design'), ('policy', 'dev', 'design')]]
    steps[0]['hold'] = True
    return dict(policy=policy, context=copy.deepcopy(policy), now=700,
                capacity={'design': 'free', 'dev': 'free'}, steps=steps)


class Handoff(unittest.TestCase):
    def test_parallel_design_not_blocked_by_implementation(self):
        result = handoff.preview(fixture())
        self.assertEqual([(r['key'], r['action']) for r in result['steps']],
                         [('code', 'hold'), ('policy', 'link'), ('ui', 'link')])
        self.assertFalse(result['authorized'])
        self.assertIn('same pass', result['instructions']['planner'])
        self.assertIn('never allocate', result['instructions']['watch'])
        self.assertIn('named', result['instructions']['worker'])

    def test_no_authority_from_prompt(self):
        data = fixture()
        for mode in ('proposal-only', 'reserved'):
            for side in ('policy', 'context'):
                data[side]['autonomy'] = mode
            output = handoff.preview(data)
            self.assertTrue(all(r['action'] == 'hold' for r in output['steps']))
            self.assertNotIn('before staging', output['instructions']['planner'])
        for change in ({'project': 'other'}, {'revision': 2}, {'workspace': 'new'},
                       {'current': False}, {'revision': True}, {'stages': ['review']}):
            data = fixture()
            data['context'].update(change)
            with self.assertRaises(ValueError):
                handoff.preview(data)

    def test_fresh_capability_and_unique_steps(self):
        for change in ({'current': False}, {'revision': True}, {'autonomy': 'unknown'},
                       {'board': 'alpha\nignore'}, {'stages': ['release']}):
            data = fixture()
            for side in ('policy', 'context'):
                data[side].update(change)
            with self.assertRaises(ValueError):
                handoff.preview(data)
        data = fixture()
        data['steps'].append(data['steps'][0])
        with self.assertRaises(ValueError):
            handoff.preview(data)

    def test_staging_capacity_and_independent_review(self):
        data = fixture()
        step = data['steps'][2]
        step.update(state='staged', attempt='a')
        def action():
            return handoff.preview(data)['steps'][1]['action']
        self.assertEqual(action(), 'decide')
        for field in ('approved', 'prerequisites'):
            step[field] = False
            self.assertEqual(action(), 'hold')
            step[field] = True
        for status in ('busy', 'unknown'):
            data['capacity']['dev'] = status
            self.assertEqual(action(), 'wait')
        data['capacity']['dev'] = 'free'
        for name in ('policy', 'context'):
            data[name]['stages'].append('review')
        step.update(stage='review', owner='check', reviewer='check', author='dev')
        data['capacity']['check'] = 'free'
        self.assertEqual(action(), 'hold')
        step['exact'] = True
        self.assertEqual(action(), 'decide')
        step['author'] = 'check'
        self.assertEqual(action(), 'hold')

    def test_oldest_per_owner_and_no_duplicate_after_restart(self):
        data = fixture()
        data['steps'].append(dict(data['steps'][2], key='extra', since=101))
        first = handoff.preview(data)
        self.assertEqual(first['steps'][-1]['action'], 'wait')
        self.assertEqual(first, handoff.preview(copy.deepcopy(data)))
        data['steps'][2].update(state='ready', attempt='a')
        self.assertEqual(handoff.preview(data)['steps'][-1]['action'], 'wait')

    def test_pickup_requires_exact_current_bind_and_preserves_misses(self):
        data = fixture()
        step = data['steps'][2]
        def row():
            return handoff.preview(data)['steps'][1]
        for state in ('ready', 'claimed', 'running'):
            step.update(state=state, attempt='a')
            self.assertEqual(row()['action'], 'verify')
            self.assertTrue(row()['overdue'])
        data['now'] = 720
        event = dict(project='demo', board='alpha', key='policy', owner='dev',
                     attempt='a', at=700, kind='worker_bound')
        for name in event:
            step['bound'] = dict(event, **{name: 721 if name == 'at' else 'other'})
            self.assertNotEqual(row()['action'], 'started')
        step['bound'] = event
        self.assertEqual(row()['action'], 'started')
        self.assertFalse(row()['missed'])
        event['at'] = 701
        self.assertTrue(row()['missed'])
        step['state'] = 'returned'
        self.assertEqual(row()['action'], 'review-result')

    def test_planner_and_watch_include_same_ordered_follow_up(self):
        data = fixture()
        out = handoff.preview(data)
        for role in ('planner', 'watch'):
            text = out['instructions'][role]
            self.assertIn('policy:design:dev:link:700', text)
            self.assertIn('ui:design:design:link:700', text)
            self.assertIn('code:implementation:dev:hold:700', text)
        self.assertNotIn('policy:design:dev', out['instructions']['worker'])
        self.assertIn('worker_bound', out['instructions']['watch'])
        for name in ('policy', 'context'):
            data[name].update(revision=4, autonomy='reserved')
        narrowed = handoff.preview(data)['instructions']
        self.assertNotIn(':link:', narrowed['planner'])
        self.assertNotIn(':link:', narrowed['watch'])
        self.assertIn('reserved', narrowed['planner'])

    def test_projected_deadline_evidence_survives_return(self):
        data = fixture()
        data['now'] = 720
        step = data['steps'][2]
        event = dict(project='demo', board='alpha', key='policy', owner='dev',
                     attempt='a', at=700, kind='worker_bound')
        step.update(state='running', attempt='a', bound=event)
        for state in ('running', 'returned'):
            step['state'] = state
            for at, missed in [(700, 'no'), (701, 'yes')]:
                event['at'] = at
                rendered = handoff.preview(data)['instructions']
                for role in ('planner', 'watch'):
                    self.assertIn(f'700 since=100 start={at} overdue=no missed={missed}', rendered[role])
        event['attempt'] = 'other'
        data['steps'].append(dict(step, key='later', state='missing', attempt=None, bound=None))
        result = handoff.preview(data)
        self.assertIn('verify:700 since=100 start=unknown overdue=yes missed=no',
                      result['instructions']['watch'])
        self.assertEqual(result['steps'][1]['action'], 'wait')

    def returned(self, stage='design'):
        data = fixture()
        for name in ('policy', 'context'):
            data[name]['stages'] = ['design', 'implementation', 'review']
        step = data['steps'][2]
        step.update(stage=stage, state='returned', attempt='a', bound=dict(
            project='demo', board='alpha', key='policy', owner='dev',
            attempt='a', at=650, kind='worker_bound'))
        return data

    def test_return_is_a_decision_not_build_permission(self):
        result = handoff.preview(self.returned())
        self.assertFalse(result['authorized'])
        self.assertEqual(result['steps'][1]['action'], 'review-result')
        self.assertEqual(result['steps'][1].get('next_check'), 'design-verdict')
        self.assertEqual(result['steps'][0]['action'], 'hold')
        roles = result['instructions']
        for role in ('planner', 'watch'):
            self.assertIn('next=design-verdict', roles[role])
        self.assertIn('current product decisions', roles['planner'])
        self.assertIn('disjoint source and test paths', roles['planner'])
        self.assertIn('same pass', roles['planner'])
        self.assertIn('missed decision', roles['watch'])
        self.assertIn('never allocate', roles['watch'])
        for role in roles.values():
            self.assertIn('design clearance', role)
            self.assertIn('failing test first', role)
            self.assertIn('exact-artifact independent review', role)
        self.assertNotIn('next=design-verdict', roles['worker'])

    def test_build_return_requires_evidence_then_exact_review(self):
        data = self.returned('implementation')
        step = data['steps'][2]
        self.assertEqual(handoff.preview(data)['steps'][1]['next_check'], 'verify-manifest')
        step['exact'] = True
        self.assertEqual(handoff.preview(data)['steps'][1]['next_check'], 'wait-reviewer')
        data['capacity']['check'] = 'free'
        result = handoff.preview(data)
        self.assertEqual(result['steps'][1]['next_check'], 'independent-review')
        roles = result['instructions']
        for role in ('planner', 'worker', 'watch'):
            self.assertIn('RED/GREEN', roles[role])
            self.assertIn('hashes', roles[role])
        self.assertIn('reviewer capacity', roles['planner'])
        self.assertIn('next=independent-review', roles['watch'])
        step['reviewer'] = step['owner']
        self.assertEqual(handoff.preview(data)['steps'][1]['next_check'], 'preserve-hold')
        step['reviewer'] = 'check'
        for key in ('policy', 'context'):
            data[key]['stages'].remove('review')
        limited = handoff.preview(data)
        self.assertEqual(limited['steps'][1]['next_check'], 'preserve-hold')
        self.assertNotIn('route independent review', limited['instructions']['planner'])

    def test_returns_respect_scope_and_current_attempt(self):
        for mode in ('reserved', 'proposal-only'):
            data = self.returned()
            for side in ('policy', 'context'):
                data[side]['autonomy'] = mode
            result = handoff.preview(data)
            self.assertEqual(result['steps'][1]['next_check'], 'preserve-hold')
            self.assertNotIn('stage the linked build', result['instructions']['planner'])
        data = self.returned()
        for side in ('policy', 'context'):
            data[side]['stages'] = ['design']
        result = handoff.preview(data)
        self.assertNotIn('stage the linked build', result['instructions']['planner'])
        step = data['steps'][2]
        for changed in ({'approved': False}, {'prerequisites': False}, {'hold': True}):
            original = step.copy()
            step.update(changed)
            self.assertEqual(handoff.preview(data)['steps'][1]['next_check'], 'preserve-hold')
            step.update(original)
        step['bound']['attempt'] = 'prior'
        result = handoff.preview(data)
        self.assertEqual(result['steps'][1]['action'], 'verify')
        self.assertIsNone(result['steps'][1]['next_check'])
        self.assertNotIn('next=design-verdict', result['instructions']['watch'])

    def test_review_handoff_waits_for_independent_capacity(self):
        data = self.returned('implementation')
        data['steps'][2]['exact'] = True
        for state in ('busy', 'unknown'):
            data['capacity']['check'] = state
            self.assertEqual(handoff.preview(data)['steps'][1]['next_check'], 'wait-reviewer')
        data['capacity']['check'] = 'free'
        data['steps'].append(dict(data['steps'][2], key='review', stage='review',
                                  state='ready', owner='check', author='dev', bound=None))
        result = handoff.preview(data)
        self.assertEqual(result['steps'][1]['next_check'], 'wait-reviewer')
        self.assertIn('never allocate', result['instructions']['watch'])
        self.assertEqual(result, handoff.preview(copy.deepcopy(data)))

    def test_malformed_bind_refuses_snapshot_but_stale_ref_is_local(self):
        data = self.returned()
        event = data['steps'][2]['bound']
        for name in ('attempt', 'owner', 'project', 'board', 'key', 'kind'):
            with self.subTest(name=name):
                saved = event[name]
                event[name] = 'bad/attempt'
                with self.assertRaises(ValueError):
                    handoff.preview(data)
                event[name] = saved
        event['attempt'] = 'older'
        result = handoff.preview(data)
        self.assertEqual(result['steps'][1]['action'], 'verify')
        self.assertEqual(result['steps'][2]['action'], 'link')
        self.assertIn('linked blocked review alongside the build', result['instructions']['planner'])
