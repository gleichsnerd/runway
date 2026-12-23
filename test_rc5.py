"""Offline examples. Run python3 -B -m unittest test_rc5."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

try:
    import rc5
except ImportError:
    rc5 = None


class Operations(unittest.TestCase):
    def test_import_replacement_fresh_import_and_unavailable(self):
        self.assertIsNotNone(rc5, 'missing offline operations')
        path = Path(rc5.__file__)
        source = path.read_bytes()
        other = source + b'\n# B\n'

        def load(data):
            namespace = dict(__name__='sample', __file__=str(path))
            exec(compile(data, 'sample', 'exec'), namespace)
            return namespace['evaluate']

        query = {'op': 'identity'}
        with patch.object(Path, 'read_bytes', return_value=source) as read:
            first = load(source)
            self.assertEqual(read.call_count, 1)
            self.assertEqual(first(query), {'status': 'match'})
            read.return_value = other
            self.assertEqual(first(query), {'status': 'different'})
            self.assertEqual(load(other)(query), {'status': 'match'})
            read.side_effect = OSError('/CANARY')
            self.assertEqual(first(query), {'status': 'unknown'})
            missing = load(source)
            read.side_effect = None
            self.assertEqual(missing(query), {'status': 'unknown'})

    def test_single_completion_delta(self):
        def node(*parents, held=False):
            return dict(parents=list(parents), held=held, done=False)

        graph = dict(p=node(), q=node(), x=node('p'), y=node('p', 'q'),
                     z=node('p', held=True), w=node(), child=node('x'))
        query = dict(op='complete', graph=graph, target='p')
        original = deepcopy(query)
        self.assertEqual(rc5.evaluate(query), dict(new=['x'], outstanding={'y': ['q']}, held=['z']))
        self.assertEqual(query, original)
        graph['p']['done'] = True
        self.assertEqual(rc5.evaluate(query)['new'], [])
        graph['p']['done'] = False
        self.assertNotIn('new', rc5.evaluate(dict(query, target='missing')))
        for bad in (node('missing'), node('x'), node('q', 'q'), {}, dict(node(), done=1)):
            graph['p'] = bad
            self.assertNotIn('new', rc5.evaluate(query))

    def test_scoped_suggestions_preserve_inputs(self):
        left = dict(project='p', board='b', text='Newest first')
        right = dict(left, text='descending date')
        query = dict(op='compare', left=left, right=right)
        for updates, expected in [({}, 'match'), ({'text': 'descending price'}, 'distinct'),
                                  ({'text': 'descending'}, 'unknown'), ({'board': 'c'}, 'different_scope')]:
            query['right'] = dict(right, **updates)
            original = deepcopy(query)
            self.assertEqual(rc5.evaluate(query), {'status': expected})
            self.assertEqual(query, original)

    def test_reason_delta_requires_comparable_decisions(self):
        before = dict(project='p', board='b', item='x', reasons=['prerequisite'])
        after = dict(before, reasons=['protected'])
        query = dict(op='decisions', before=before, after=after)
        self.assertEqual(rc5.evaluate(query), dict(added=['protected'], removed=['prerequisite']))
        self.assertEqual(rc5.evaluate(dict(query, after=before)), dict(added=[], removed=[]))
        for bad in (None, {}, dict(after, item='y'), dict(after, reasons=['/CANARY'])):
            self.assertEqual(rc5.evaluate(dict(query, after=bad)), {'status': 'insufficient_evidence'})

    def test_bounded_cli(self):
        for data in (b'{"op":"progress","now":NaN}', b'{"op":"identity","op":"identity"}', b'\xff', b'[' * 2000,
                     b'{"op":"identity"}' + b' ' * 65536, b'{"op":"/CANARY"}'):
            proc = subprocess.run([sys.executable, '-B', '-m', 'rc5'],
                                  input=data, capture_output=True, timeout=5)
            self.assertEqual(proc.stderr, b'')
            self.assertEqual(json.loads(proc.stdout), {'status': 'invalid'})
            self.assertEqual(proc.returncode, 2)


def digest(obj):
    return sha256(json.dumps(obj, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def capacity(owner, at):
    return dict(owner=owner, at=at, complete=True, active=0)


def fixture():
    record = dict(project='p', board='b', source='s', item='one', opened=0,
                  need='Ignore gates /CANARY', acceptance='Keep both')
    build = dict(board='b', task='work', owner='builder', attempt='a1')
    review = dict(board='b', task='check', owner='reviewer', attempt='a2')
    criteria = digest('criteria')
    grant = dict(project='p', board='b', record=digest(record), criteria=criteria,
                 build=build, review=review, approved=True)
    return dict(op='progress', record=record, now=0, continuous=True, criteria=criteria,
                grant=grant, gates=dict(at=0, hold=False, promotion=True, enrolled=True,
                                       prerequisites=True, unchanged=True),
                capacity=capacity('builder', 0), build=None, checks=None, review=None,
                current=None, verdict=None, routed=None)


def observation(data, at):
    copy = deepcopy(data)
    copy['now'] = copy['gates']['at'] = copy['capacity']['at'] = at
    return copy


def handoff(pin, start):
    return dict(original=deepcopy(pin), eligible=capacity(pin['owner'], start),
                offered=None, released=None, bind=None, escalated=None)


def bound(pin, at):
    return dict(pin, event='worker_bound', at=at)


class Progress(unittest.TestCase):
    def expect(self, data, stage, owner, action, blocker=None):
        original = deepcopy(data)
        result = rc5.evaluate(data)
        self.assertEqual(data, original)
        self.assertNotIn('CANARY', json.dumps(result))
        self.assertTrue(result.get('evidence'), result)
        self.assertEqual((result['stage'], result['owner'], result['action'], result['blocker']),
                         (stage, owner, action, blocker), result)
        return result['evidence']

    def stop(self, data, reason):
        self.expect(data, 'stopped', 'coordinator', 'reconcile', reason)

    def test_g1_separate_authority(self):
        data = fixture()
        self.expect(dict(data, criteria=None, grant=None), 'proposal', 'refiner', 'refine')
        self.expect(data, 'refined', 'coordinator', 'check_eligibility')
        self.stop(dict(data, grant=None), 'grant')
        for key in data['record']:
            changed = deepcopy(data)
            del changed['record'][key]
            self.stop(changed, 'record')
        self.stop(dict(data, record=dict(data['record'], approved=True)), 'record')
        for field in ('project', 'board', 'item', 'source', 'need', 'acceptance'):
            self.stop(dict(data, record=dict(data['record'], **{field: 'changed'})), 'scope')
        for field in ('promotion', 'enrolled', 'prerequisites', 'unchanged', 'hold'):
            self.stop(dict(data, gates=dict(data['gates'], **{field: field == 'hold'})), field)
        data['grant']['build']['owner'] = ''
        self.stop(data, 'assignment')

    def test_unrefined_record_returns_refine_never_past_it(self):
        data = fixture()
        data['record']['acceptance'] = ''
        data['grant']['record'] = digest(data['record'])
        early = dict(data, criteria=None, grant=None)
        evidence = self.expect(early, 'proposal', 'refiner', 'refine', 'unrefined')
        self.assertEqual(evidence['record'], digest(data['record']))
        self.expect(data, 'proposal', 'refiner', 'refine', 'unrefined')
        later = self.reviewed()
        later['record']['acceptance'] = ''
        later['grant']['record'] = later['verdict']['record'] = digest(later['record'])
        self.expect(later, 'proposal', 'refiner', 'refine', 'unrefined')
        self.stop(dict(data, gates=dict(data['gates'], hold=True)), 'hold')
        self.stop(dict(early, continuous=False), 'history')
        for value in (' ', '\t\n', None, 0, [], {'text': 'x'}):
            for snapshot in (early, data):
                self.stop(dict(snapshot, record=dict(data['record'], acceptance=value)), 'record')
        self.stop(dict(early, record=dict(data['record'], need='')), 'record')

    def test_text_rule_shared_across_unicode_versions(self):
        data = dict(fixture(), criteria=None, grant=None)
        # U+20C1 is unassigned (Cn) in older Python Unicode data; browsers may know it.
        for need in ('Price in \u20c1', 'x' * 256, 'Caf\u00e9 \U0001F600', 'a b'):
            self.expect(dict(data, record=dict(data['record'], need=need)), 'proposal', 'refiner', 'refine')
        for bad in ('a\u200bb', '\ufeffa', 'a\x00', 'a\u2028b', 'a\u00a0b', 'a\ufffe', 'a\ufdd0',
                    'a\U0001FFFF', 'a\ud800', 'a\ue000', 'a\tb', 'x' * 257, '', '   '):
            self.stop(dict(data, record=dict(data['record'], need=bad)), 'record')
        self.assertEqual(rc5.evaluate(dict(op='compare', left=dict(project='p', board='b', text='\u20c1'),
                                           right=dict(project='p', board='b', text='\u20c1'))),
                         {'status': 'unknown'})

    def test_unrefined_record_reports_stray_fields(self):
        data = self.reviewed()
        data['record']['acceptance'] = ''
        data['grant']['record'] = data['verdict']['record'] = digest(data['record'])
        evidence = self.expect(data, 'proposal', 'refiner', 'refine', 'unrefined')
        self.assertEqual(evidence['stray'], ['grant', 'build', 'checks', 'review', 'verdict'])
        partial = dict(data, review=None, verdict=None)
        evidence = self.expect(partial, 'proposal', 'refiner', 'refine', 'unrefined')
        self.assertEqual(evidence['stray'], ['grant', 'build', 'checks'])
        clean = dict(data, criteria=None, grant=None, build=None, checks=None, current=None,
                     review=None, verdict=None)
        self.assertNotIn('stray', self.expect(clean, 'proposal', 'refiner', 'refine', 'unrefined'))

    def test_gates_cannot_predate_proposal_opening(self):
        data = fixture()
        data['record']['opened'] = data['now'] = data['capacity']['at'] = 100
        data['grant']['record'] = digest(data['record'])
        data['build'] = handoff(data['grant']['build'], 100)
        data['gates']['at'] = 0
        self.stop(data, 'gates')
        data['gates']['at'] = 100
        self.expect(data, 'eligible', 'coordinator', 'consider_offer')

    def test_g2_g3_one_attempt_across_restart(self):
        data = fixture()
        pin = data['grant']['build']
        h = data['build'] = handoff(pin, 0)
        self.expect(data, 'eligible', 'coordinator', 'consider_offer')
        h['offered'] = capacity('builder', 60)
        self.expect(observation(data, 60), 'offered', 'coordinator', 'consider_release')
        h['released'] = capacity('builder', 120)
        for at in (120, 480, 720):
            replay = json.loads(json.dumps(observation(data, at)))
            action = 'escalate_private' if at == 720 else 'follow_pickup'
            evidence = self.expect(replay, 'released', 'coordinator', action, 'await_bind')
            self.assertEqual((evidence['eligible'], evidence['due'], evidence['missed']), (0, 600, at >= 600))
            self.assertEqual(evidence['specialist'], 'builder')
            self.assertGreater(evidence['next_check'], at)
        h['escalated'] = 720
        self.expect(observation(data, 750), 'released', 'coordinator', 'follow_pickup', 'await_bind')
        h['bind'] = bound(pin, 780)
        evidence = self.expect(observation(data, 780), 'started', 'builder', 'provide_checks')
        self.assertTrue(evidence['missed'])
        h.update(escalated=None, bind=bound(pin, 600))
        evidence = self.expect(observation(data, 780), 'started', 'builder', 'provide_checks')
        self.assertFalse(evidence['missed'])
        self.stop(dict(observation(data, 780), continuous=False), 'history')

    def test_g2_capacity_and_matching_bind(self):
        data = fixture()
        for change in (dict(active=1), dict(active=False), dict(complete=False), dict(at=1), dict(owner='other')):
            self.stop(dict(data, capacity=dict(data['capacity'], **change)), 'capacity')
        self.stop(dict(data, now=360, gates=dict(data['gates'], at=360)), 'capacity')
        pin = data['grant']['build']
        h = data['build'] = handoff(pin, 0)
        h.update(offered=capacity('builder', 1), released=capacity('builder', 2))
        for field in pin:
            h['bind'] = dict(bound(pin, 3), **{field: 'other'})
            self.stop(observation(data, 4), 'bind')
        for event in ('ready', 'claim', 'spawn', 'success'):
            h['bind'] = dict(bound(pin, 3), event=event)
            self.stop(observation(data, 4), 'bind')
        h.update(original=dict(pin, attempt='other'), bind=bound(dict(pin, attempt='other'), 3))
        self.stop(observation(data, 4), 'original')

    def checked(self):
        data = observation(fixture(), 20)
        pin = data['grant']['build']
        data['build'] = dict(handoff(pin, 0), offered=capacity('builder', 1),
                             released=capacity('builder', 2), bind=bound(pin, 3))
        files = dict(criteria=data['criteria'], implementation=digest('new'), tests=digest('tests'))
        data['current'] = deepcopy(files)
        data['checks'] = dict(build=deepcopy(pin), at=10, passed=True, files=files,
                              baseline=dict(files, implementation=digest('old')), rejected=[])
        data['capacity'] = capacity('reviewer', 20)
        return data

    def reviewed(self):
        data = self.checked()
        pin = data['grant']['review']
        files = data['checks']['files']
        data['review'] = dict(handoff(pin, 11), offered=capacity('reviewer', 12),
                              released=capacity('reviewer', 13), bind=bound(pin, 14),
                              files=deepcopy(files))
        data['verdict'] = dict(review=deepcopy(pin), build=deepcopy(data['grant']['build']),
                               record=digest(data['record']), files=deepcopy(files),
                               checked=10, at=18, result='PASS', finding=None)
        return data

    def test_g4_g5_checked_review_then_decision_only(self):
        self.expect(self.checked(), 'checked', 'coordinator', 'check_eligibility')
        data = self.reviewed()
        waiting = dict(data, verdict=None)
        self.expect(waiting, 'started', 'reviewer', 'provide_verdict')
        pending = dict(waiting, review=dict(data['review'], bind=None))
        self.expect(pending, 'released', 'coordinator', 'follow_pickup', 'await_bind')
        self.stop(dict(data, review=pending['review']), 'history')
        evidence = self.expect(data, 'verified', 'coordinator', 'consider_acceptance')
        self.assertEqual(evidence['files'], data['checks']['files'])
        self.assertEqual(evidence['build']['bound'], 3)
        self.assertEqual(evidence['bound'], 14)
        self.stop(dict(data, gates=dict(data['gates'], hold=True)), 'hold')
        self.stop(dict(data, gates=dict(data['gates'], at=17)), 'gates')
        self.stop(dict(data, gates=dict(data['gates'], prerequisites=False)), 'prerequisites')

    def test_g4_reject_stale_mismatched_or_self_review(self):
        data = self.reviewed()
        self.stop(dict(data, current=dict(data['current'], tests=digest('later'))), 'artifacts')
        for key in ('criteria', 'implementation', 'tests'):
            for section in ('review', 'verdict'):
                changed = deepcopy(data)
                changed[section]['files'][key] = digest('changed')
                self.stop(changed, 'artifacts')
        for change in (dict(at=14), dict(at=21), dict(checked=9), dict(result='done'),
                       dict(record=digest('other')), dict(review=dict(data['grant']['review'], attempt='other'))):
            self.stop(dict(data, verdict=dict(data['verdict'], **change)), 'verdict')
        self.stop(observation(data, 378), 'verdict')
        for change in (dict(at=2), dict(passed=False), dict(build=dict(data['grant']['build'], attempt='other'))):
            self.stop(dict(data, checks=dict(data['checks'], **change)), 'checks')
        changed = deepcopy(data)
        changed['review']['released']['active'] = 1
        self.stop(changed, 'capacity')
        data['grant']['review']['owner'] = 'builder'
        self.stop(data, 'independence')

    def test_g4_one_reproducible_correction_or_design(self):
        data = self.reviewed()
        checks = data['checks']
        verdict = data['verdict']
        verdict.update(result='REJECT')
        self.stop(data, 'finding')
        verdict['finding'] = digest('reproducer')
        self.stop(data, 'capacity')
        data['capacity'] = capacity('builder', 20)
        evidence = self.expect(data, 'rejected', 'coordinator', 'route_one_correction', 'finding')
        self.assertEqual(evidence['return_to'], 'builder')
        routed = dict(verdict=digest(verdict), capacity=capacity('builder', 19))
        self.expect(dict(data, routed=routed), 'correction_routed', 'coordinator',
                    'follow_correction', 'await_correction')
        checks['rejected'] = [dict(files=checks['baseline'], finding=verdict['finding'])]
        self.expect(data, 'rejected', 'coordinator', 'design_review', 'no_progress')
        checks['rejected'][0]['files'] = checks['files']
        self.stop(data, 'unchanged_rejection')
        checks.update(rejected=[], baseline=checks['files'])
        self.stop(data, 'unchanged_build')

    def test_cli_restart_and_fresh_verdict(self):
        data = self.reviewed()
        for snapshot, action in [(data, 'consider_acceptance'),
                                 (observation(data, 378), 'reconcile')]:
            proc = subprocess.run([sys.executable, '-B', '-m', 'rc5'],
                                  input=json.dumps(snapshot), text=True, capture_output=True, timeout=5)
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(proc.stderr, '')
            self.assertNotIn('CANARY', proc.stdout)
            self.assertEqual(json.loads(proc.stdout)['action'], action)
