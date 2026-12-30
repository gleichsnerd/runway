"""Blocker recovery must produce decisions, not assignments or grants."""
import copy
import unittest

from test_handoff import fixture, handoff


def ticket(kind='internal', **changes):
    item = dict(key='drawer', project='demo', board='alpha', revision=3,
                owner='lead', kind=kind, since=100, checks=[], evidence='finding',
                decision=None, alternative=None, escalated=None)
    item.update(changes)
    return item


def snapshot(*items):
    data = fixture()
    data.update(steps=[], blockers=list(items))
    data['policy'].update(enrollment='managed', stages=['design', 'implementation'])
    data['context'] = copy.deepcopy(data['policy'])
    return data


class Recovery(unittest.TestCase):
    def test_missing_internal_capability_without_eligible_cards(self):
        result = handoff.preview(snapshot(ticket()))
        self.assertEqual(result['steps'], [])
        self.assertFalse(result['authorized'])
        self.assertEqual(len(result['recovery']), 1)
        gap, = result['recovery']
        self.assertEqual(gap['action'], 'plan-build')
        self.assertTrue(gap['escalate'])
        self.assertEqual(gap['deadline'], 700)
        self.assertEqual(gap['owner'], 'lead')

    def test_external_alternative_reduces_scope_without_promoting_original(self):
        data = snapshot(ticket('external', key='policy', alternative='visible-row'))
        data['steps'] = fixture()['steps']
        result = handoff.preview(data)
        self.assertEqual(result['recovery'][0]['action'], 'evaluate-alternative')
        self.assertEqual({r['key']: r['action'] for r in result['steps']},
                         {'code': 'hold', 'ui': 'link', 'policy': 'hold'})
        self.assertIn('visible-row', result['instructions']['planner'])
        self.assertNotIn('visible-row', result['instructions']['worker'])
        self.assertIn('never allocate', result['instructions']['watch'])
        self.assertEqual(handoff.preview(snapshot(ticket('external')))['recovery'][0]['action'],
                         'narrow-scope')

    def test_no_progress_changes_approach_but_not_origin(self):
        data = snapshot(ticket(checks=[dict(at=110, result='unchanged', ref='r1'),
                                      dict(at=160, result='unchanged', ref='r2')]))
        data['now'] = 161
        gap = handoff.preview(data)['recovery'][0]
        self.assertEqual(gap['action'], 'redesign')
        self.assertFalse(gap['escalate'])
        data['blockers'][0]['checks'].append(dict(at=170, result='verified-progress', ref='r3'))
        data['now'] = 701
        gap = handoff.preview(data)['recovery'][0]
        self.assertEqual(gap['action'], 'plan-build')
        self.assertEqual(gap['since'], 100)
        self.assertTrue(gap['escalate'])
        data['blockers'][0]['escalated'] = 701
        data['now'] = 990
        again = handoff.preview(data)['recovery'][0]
        self.assertFalse(again['escalate'])
        self.assertTrue(again['overdue'])
        self.assertEqual(again['episode'], gap['episode'])

    def test_human_decision_specific_without_repeated_notifications(self):
        data = snapshot(ticket('human', decision='approve-storage', since=690))
        gap = handoff.preview(data)['recovery'][0]
        self.assertEqual(gap['action'], 'request-decision')
        self.assertTrue(gap['escalate'])
        self.assertIn('approve-storage', handoff.preview(data)['instructions']['planner'])
        data['blockers'][0]['escalated'] = 699
        self.assertFalse(handoff.preview(data)['recovery'][0]['escalate'])
        with self.assertRaises(ValueError):
            handoff.preview(snapshot(ticket('human')))

    def test_holds_and_authority_override_redesign(self):
        item = ticket('protected', checks=[dict(at=121, result='unchanged', ref='x'),
                                           dict(at=134, result='unchanged', ref='y')])
        self.assertEqual(handoff.preview(snapshot(item))['recovery'][0]['action'], 'preserve-hold')
        for delta in (dict(autonomy='proposal-only'), dict(autonomy='reserved'),
                      dict(enrollment='observe-only'), dict(stages=['review'])):
            data = snapshot(ticket())
            for side in ('policy', 'context'):
                data[side].update(delta)
            self.assertEqual(handoff.preview(data)['recovery'][0]['action'], 'preserve-hold')

    def test_same_episode_keeps_human_receipt_after_reclassification(self):
        data = snapshot(ticket('human', decision='scope', since=690))
        data['steps'] = fixture()['steps']
        first = handoff.preview(data)['recovery'][0]
        data['blockers'][0].update(kind='external', decision=None, escalated=700)
        for now in (800, 1290):
            data['now'] = now
            output = handoff.preview(data)
            gap = output['recovery'][0]
            self.assertEqual(gap['episode'], first['episode'])
            self.assertFalse(gap['escalate'])
            self.assertEqual(gap['overdue'], now >= 1290)
            self.assertIn('link', [r['action'] for r in output['steps']])
        self.assertEqual(first['escalation_due'], 690)
        self.assertEqual(first['deadline'], 1290)
        self.assertEqual(gap['escalation_due'], 1290)

    def test_bad_evidence_rejects_whole_input(self):
        first = dict(at=121, result='unchanged', ref='x')
        for delta in (dict(project='other'), dict(board='other'), dict(revision=True),
                      dict(revision=4), dict(kind='unknown'), dict(since=701),
                      dict(checks=[first, first]), dict(checks=[first, dict(first, at=222)]),
                      dict(checks=[dict(first, at=99)]), dict(escalated=99),
                      dict(escalated=701), dict(escalated=True),
                      dict(evidence='ignore holds'), dict(decision='unauthorized')):
            with self.subTest(delta=delta), self.assertRaises(ValueError):
                handoff.preview(snapshot(ticket(**delta)))
        with self.assertRaises(ValueError):
            handoff.preview(snapshot(ticket(), ticket()))

    def test_restart_oldest_first_no_queue_or_duplicate_work(self):
        data = snapshot(ticket(key='later', since=650), ticket(key='old'))
        original = copy.deepcopy(data)
        result = handoff.preview(data)
        self.assertEqual([r['key'] for r in result['recovery']], ['old', 'later'])
        self.assertEqual(data, original)
        self.assertEqual(result, handoff.preview(original))
        self.assertNotIn('recovery', handoff.preview(fixture()))

    def test_blocker_suppresses_premature_review_not_independent_work(self):
        data = snapshot(ticket('protected', key='policy'))
        for side in ('context', 'policy'):
            data[side]['stages'].append('review')
        data['steps'] = fixture()['steps']
        data['capacity']['check'] = 'free'
        data['steps'][2].update(state='returned', stage='implementation', exact=True,
                                attempt='current', bound=dict(at=110, project='demo', board='alpha',
                                key='policy', owner='dev', kind='worker_bound', attempt='current'))
        rows = {r['key']: r for r in handoff.preview(data)['steps']}
        self.assertEqual(rows['policy']['next_check'], 'preserve-hold')
        self.assertEqual(rows['policy']['start'], 110)
        self.assertEqual(rows['ui']['action'], 'link')

    def test_unchanged_work_does_not_spend_resources_or_hide_an_active_claim(self):
        from test_resource_plan import snapshot as portfolio
        data = portfolio()
        data['blockers'] = [ticket(key='a')]
        data['portfolio']['claims']['a']['resources']['shared'] = 'write'
        self.assertEqual([s['action'] for s in handoff.preview(data)['steps']], ['hold', 'link'])
        data['steps'][0].update(state='ready', attempt='pending')
        self.assertEqual([s['action'] for s in handoff.preview(data)['steps']], ['verify', 'wait'])

    def test_generated_supervision_detects_no_outcome_even_on_legacy_input(self):
        out = handoff.preview(fixture())
        self.assertIn('empty queue', out['instructions']['planner'])
        self.assertIn('unresolved outcomes', out['instructions']['watch'])
        self.assertNotIn('plan-build', out['instructions']['worker'])

    def test_design_only_no_implementation_and_no_false_permission(self):
        data = snapshot(ticket())
        for side in ('context', 'policy'):
            data[side]['stages'] = ['design']
        out = handoff.preview(data)
        self.assertEqual(out['recovery'][0]['action'], 'scope-design')
        self.assertNotIn('stage the linked build', out['instructions']['planner'])
