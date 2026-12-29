"""Disposable resource-aware handoff snapshots; no workers or board writes."""
import copy
import unittest

from test_handoff import fixture, handoff


def claim(key, access='read', resource='shared'):
    return dict(context='ctx-' + key, resources={resource: access}, cost={'cpu': 1, 'ram': 2})


def snapshot():
    data = fixture()
    for side in ('policy', 'context'):
        data[side].update(enrollment='managed', concurrency='resource-v1',
                          limits={'slots': 3, 'cpu': 4, 'ram': 8})
    first = dict(data['steps'][2], key='a')
    data['steps'] = [first, dict(first, key='b')]
    data['portfolio'] = dict(as_of=data['now'], complete=True, active={},
                             claims={key: claim(key) for key in ('a', 'b')})
    return data


def actions(data):
    return [(s['action'], s.get('constraint')) for s in handoff.preview(data)['steps']]


class Parallel(unittest.TestCase):
    def test_one_specialist_two_reads_or_disjoint_writes(self):
        data = snapshot()
        self.assertEqual(actions(data), [('link', None), ('link', None)])
        data['portfolio']['claims'] = {k: claim(k, 'write', k) for k in ('a', 'b')}
        result = handoff.preview(data)
        self.assertEqual(actions(data), [('link', None), ('link', None)])
        self.assertFalse(result['authorized'])
        self.assertEqual([r['context'] for r in result['steps']], ['ctx-a', 'ctx-b'])
        for text in result['instructions'].values():
            self.assertIn('separate context per card', text)

    def test_conflicts_across_people_do_not_block_a_disjoint_card(self):
        for left, right in [('write', 'read'), ('read', 'write'), ('write', 'write')]:
            data = snapshot()
            data['steps'][1]['owner'] = 'design'
            data['steps'].append(dict(data['steps'][0], key='c'))
            data['steps'].reverse()
            data['portfolio']['claims'] = dict(a=claim('a', left), b=claim('b', right),
                                               c=claim('c', 'write', 'other'))
            self.assertEqual(actions(data), [('link', None), ('wait', 'resource'), ('link', None)])

    def test_portfolio_charges_and_privacy(self):
        data = snapshot()
        external = claim('outside', 'write')
        data['portfolio']['active'] = {'other-card': external}
        self.assertEqual(actions(data), [('wait', 'resource')] * 2)
        self.assertNotIn('outside', str(handoff.preview(data)))
        external['resources'] = {'other': 'read'}
        external['cost']['ram'] = 6
        self.assertEqual(actions(data), [('link', None), ('wait', 'budget')])
        external['cost']['ram'] = 2
        for side in ('policy', 'context'):
            data[side]['limits']['slots'] = 2
        self.assertEqual(actions(data), [('link', None), ('wait', 'slots')])

    def test_ready_and_uncertain_bind_claim_first(self):
        data = snapshot()
        data['portfolio']['claims']['b']['resources']['shared'] = 'write'
        for state in ('ready', 'claimed', 'running', 'returned'):
            data['steps'][1].update(state=state, attempt='run')
            self.assertEqual(actions(data), [('wait', 'resource'), ('verify', None)])
        data['portfolio']['claims']['b']['resources'] = {'other': 'write'}
        self.assertEqual(actions(data)[0], ('link', None))

    def test_unsafe_inventory_refused(self):
        for change in ({'complete': False}, {'as_of': 699}, {'as_of': True},
                       {'claims': {'a': claim('a')}}, {'active': {'a': claim('ext')}},
                       {'active': {'x': claim('b')}}):
            data = snapshot()
            data['portfolio'].update(change)
            with self.assertRaises(ValueError):
                handoff.preview(data)
        for change in ({'context': 'ctx-b'}, {'resources': {}}, {'resources': {'x': 'maybe'}},
                       {'cost': {'ram': -1, 'cpu': 1}}, {'cost': {'ram': 1}},
                       {'cost': {'ram': True, 'cpu': 1}}, {'resources': {'../file': 'read'}}):
            data = snapshot()
            data['portfolio']['claims']['a'].update(change)
            with self.assertRaises(ValueError):
                handoff.preview(data)

    def test_safety_and_replay(self):
        data = snapshot()
        original = copy.deepcopy(data)
        self.assertEqual(handoff.preview(data), handoff.preview(original))
        self.assertEqual(data, original)
        for mode in ('reserved', 'proposal-only'):
            for side in ('policy', 'context'):
                data[side]['autonomy'] = mode
            self.assertEqual(actions(data), [('hold', None)] * 2)
        for field in ('prerequisites', 'approved'):
            data = snapshot()
            data['steps'][0][field] = False
            self.assertEqual(actions(data)[0][0], 'hold')
        data = snapshot()
        del data['capacity']['dev']
        self.assertEqual(actions(data), [('wait', 'capacity')] * 2)
        data = snapshot()
        data['context']['limits']['cpu'] = 1
        with self.assertRaises(ValueError):
            handoff.preview(data)

    def test_concurrent_exact_reviews_not_self_review(self):
        data = snapshot()
        for side in ('policy', 'context'):
            data[side]['stages'] = ['review']
        for step in data['steps']:
            step.update(stage='review', reviewer='dev', author='maker', exact=True)
        self.assertEqual(actions(data), [('link', None)] * 2)
        data['steps'][0]['author'] = 'dev'
        data['steps'][1]['exact'] = False
        self.assertEqual(actions(data), [('hold', None)] * 2)

    def test_incompatible_existing_claims_and_oversubscription_refuse(self):
        for second in (claim('y', 'write'), dict(claim('y'), cost={'cpu': 4, 'ram': 1})):
            data = snapshot()
            data['portfolio']['active'] = {'foreign-x': claim('x'), 'foreign-y': second}
            with self.assertRaises(ValueError):
                handoff.preview(data)

    def test_opt_in_and_legacy_fallback(self):
        data = snapshot()
        del data['portfolio']
        with self.assertRaises(ValueError):
            handoff.preview(data)
        for side in ('policy', 'context'):
            del data[side]['concurrency'], data[side]['limits']
        self.assertEqual(actions(data), [('link', None), ('wait', None)])
        for side in ('policy', 'context'):
            data[side].update(concurrency='resource-v1', limits={'slots': 2, 'cpu': 3})
        data['portfolio'] = snapshot()['portfolio']
        with self.assertRaises(ValueError):
            handoff.preview(data)

    def test_return_does_not_lend_its_budget_to_an_unclaimed_review(self):
        data = snapshot()
        for side in ('policy', 'context'):
            data[side]['stages'] += ['implementation', 'review']
        data['capacity']['check'] = 'free'
        data['steps'][0].update(stage='implementation', state='returned', exact=True,
                                attempt='r', bound=dict(kind='worker_bound', key='a',
                                owner='dev', project='demo', board='alpha', attempt='r', at=110))
        result = handoff.preview(data)
        self.assertEqual(result['steps'][0]['next_check'], 'check-review-claim')
        self.assertIn('check-review-claim requires a separate review card',
                      result['instructions']['planner'])

    def test_resource_wait_does_not_consume_slots_or_other_locks(self):
        data = snapshot()
        data['portfolio']['active'] = {'other': claim('other', 'write')}
        data['portfolio']['claims']['a']['resources']['x'] = 'write'
        data['portfolio']['claims']['b'] = claim('b', 'write', 'x')
        for side in ('policy', 'context'):
            data[side]['limits']['slots'] = 2
        self.assertEqual(actions(data), [('wait', 'resource'), ('link', None)])
