"""Literal fixture cuts; the expectations are supplied separately from the cut."""
from copy import deepcopy
import unittest
from unittest.mock import patch


def replay(*args, **kwargs):
    from initiative_continuity import replay_fixture
    return replay_fixture(*args, **kwargs)


A = ('fx:domain-a', 'fx:project-a', 'fx:board-a', 'fx:workspace-a')
B = ('fx:domain-b', 'fx:project-b', 'fx:board-b', 'fx:workspace-b')
I = 'fx:initiative'
OUT = 'fx:outcome'
ENTRY = (A, I, OUT, 'fx:entry')
JOIN = (A, I, OUT, 'fx:join')
POS = (A, I, OUT, 'fx:continue')
NEG = (A, I, OUT, 'fx:correct')
LEFT = (A, 'fx:left')
RIGHT = (A, 'fx:right')
CHECK = (A, 'fx:check')
FIX = (A, 'fx:fix')


def rule(address, *, selector='always', gate=None, join=None, **kw):
    return dict(address=address, selector=selector, gate=gate, join=join, **kw)


def task(key, *, target=None, selector=None, deps=(), stage='staged', **kw):
    return dict(key=key, target=target, selector=selector, deps=deps,
                owner='fx:worker', stage=stage, attempt='fx:attempt-' + key[1][3:],
                revision='fx:work-v1', **kw)


def fixture(tag, scopes, *, members=(), rules=(), topology=(),
            expected_verdicts=(), expected_evidence=(), roster=(), observed_rules=(),
            tasks=(), verdicts=(), evidence=()):
    # Topology, membership and the expected evidence index are fixture-oracle
    # data. No manifest is derived by enumerating received rows.
    pins = dict(scopes=scopes, cut='fx:cut-' + tag, producer='fx:producer-' + tag,
                policy=('fx:policy-' + tag, 'fx:policy-v1'),
                sources={k: ('fx:source-' + tag + '-' + k, 'fx:source-v1', 12)
                         for k in ('roster', 'rules', 'graph')})
    expected = dict(pins=deepcopy(pins), authority='current', members=members,
                    rules=deepcopy(rules), topology=topology,
                    verdicts=expected_verdicts, evidence=expected_evidence)
    cut = dict(schema='fixture-continuity-cut/v1', pins=pins, availability='available',
               valid_from=950, as_of=999, valid_until=2000)
    for section, rows in (('roster', roster), ('rules', observed_rules),
                          ('graph', dict(tasks=tasks, verdicts=verdicts, evidence=evidence))):
        cut[section] = dict(complete=True, cut=pins['cut'],
                            source=pins['sources'][section], rows=rows)
    return expected, cut


def scenario(*expected):
    return dict(schema='fixture-continuity-input/v1', cohorts=expected)


def empty(scope=A, tag='a'):
    return fixture(tag, (scope,))


def cardless(scope=A, tag='a'):
    address = (scope, I, OUT, 'fx:entry')
    return fixture(tag, (scope,), members=((scope, I),), rules=(rule(address),),
                   roster=((scope, I),), observed_rules=(rule(address),))


def queued(*, scopes=(A,), returned=False, verdicts=(), expected_verdicts=(),
           extra_topology=(), extra_tasks=()):
    return fixture(
        'a', scopes, members=((A, I),),
        rules=(rule(JOIN, join=CHECK), rule(POS, selector='positive', gate=CHECK),
               rule(NEG, selector='negative', gate=CHECK)),
        topology=((LEFT, None, None, ()), (RIGHT, None, None, ()),
                  (CHECK, JOIN, 'always', (LEFT, RIGHT)), *extra_topology),
        expected_verdicts=expected_verdicts, roster=((A, I),),
        observed_rules=(rule(JOIN, join=CHECK), rule(POS, selector='positive', gate=CHECK),
                        rule(NEG, selector='negative', gate=CHECK)),
        tasks=(task(LEFT, stage='returned'), task(RIGHT, stage='returned' if returned else 'running'),
               task(CHECK, target=JOIN, selector='always', deps=(LEFT, RIGHT),
                    stage='returned' if verdicts else 'staged'), *extra_tasks),
        verdicts=verdicts)


def verdict(outcome='negative', **overrides):
    row = dict(key=(A, 'fx:verdict'), join=CHECK, attempt='fx:attempt-check',
               revision='fx:work-v1', legs=((LEFT, 'fx:attempt-left', 'fx:work-v1'),
                                           (RIGHT, 'fx:attempt-right', 'fx:work-v1')),
               reviewer='fx:reviewer', outcome=outcome)
    return row | overrides


def one(expected, cut, *, at=1000, prior=()):
    return replay(scenario(expected), (cut,), at=at, prior_episodes=prior)['scopes'][0]


def findings(result):
    return {f['address']: f for f in result['findings']}


class ContinuityTests(unittest.TestCase):
    def test_acceptance_requires_every_upstream_return(self):
        expected, cut, addresses = next_states()
        middle, leaf = (A, 'fx:middle'), (A, 'fx:leaf')
        graph = cut['graph']['rows']
        graph['tasks'][-1]['deps'] = (middle,)
        graph['tasks'] += (task(middle, deps=(leaf,), stage='returned'),
                           task(leaf, stage='returned'))
        work, done = expected['topology']
        expected['topology'] = (work, (*done[:3], (middle,)),
                                (middle, None, None, (leaf,)), (leaf, None, None, ()))
        self.assertEqual(findings(one(expected, cut))[addresses['finish']]['state'], 'finished')
        graph['tasks'][-1]['stage'] = 'running'
        result = one(expected, cut)
        self.assertNotEqual(findings(result)[addresses['finish']]['state'], 'finished')
        self.assertEqual(result['counts']['orphaned'], 1)

    def test_queued_join_exposes_both_unplanned_arms(self):
        expected, cut = queued()
        result = replay(scenario(expected), (cut,), at=1000)
        self.assertEqual(result['schema'], 'fixture-continuity-result/v1')
        self.assertIs(result['runtime_attestation'], False)
        self.assertIs(result['advisory_only'], True)
        scope = result['scopes'][0]
        self.assertEqual({k: row['state'] for k, row in findings(scope).items()},
                         {JOIN: 'waiting', POS: 'planning_gap', NEG: 'planning_gap'})
        self.assertEqual(scope['counts'], dict(orphaned=0, unowned=0, planning_gaps=2))
        self.assertNotIn('pickup', repr(result).lower())
        self.assertNotIn('coverage', repr(result).lower())

    def test_cardless_is_not_empty_or_unknown(self):
        expected, cut = cardless()
        present = one(expected, cut)
        self.assertEqual(findings(present)[ENTRY]['state'], 'missing_current')
        self.assertIs(findings(present)[ENTRY]['missing_owner'], True)
        self.assertEqual(present['counts'], dict(orphaned=1, unowned=1, planning_gaps=0))
        self.assertEqual(one(*empty())['status'], 'fixture_known_empty')
        for roster in (None, cut['roster'] | {'complete': False}, cut['roster'] | {'rows': ()}):
            with self.subTest(roster=roster):
                partial = one(expected, cut | {'roster': roster})
                self.assertEqual(partial['status'], 'fixture_unknown')
                self.assertIsNone(partial['counts'])
                self.assertEqual(partial['findings'], ())

    def test_shared_failure_is_atomic_but_disjoint_scope_is_unchanged(self):
        v = verdict()
        expected, cut = queued(scopes=(A, B), returned=True,
                               verdicts=(v, verdict('positive', key=(A, 'fx:contrary'))),
                               expected_verdicts=((A, 'fx:verdict'), (A, 'fx:contrary')))
        shared = replay(scenario(expected), (cut,), at=1000)['scopes']
        self.assertEqual([r['status'] for r in shared], ['fixture_unknown'] * 2)
        self.assertEqual([r['reason'] for r in shared], ['conflicting_evidence'] * 2)
        left, broken = queued()
        right, intact = cardless(B, 'b')
        del broken['roster']
        disjoint = replay(scenario(right, left), (broken, intact), at=1000)['scopes']
        self.assertEqual(disjoint[0]['status'], 'fixture_unknown')
        self.assertEqual(disjoint[1], one(right, intact))

    def test_rejects_cross_cohort_observed_edge_on_both_sides(self):
        left, broken = queued()
        right, intact = cardless(B, 'b')
        broken['graph']['rows']['tasks'][-1]['deps'] += ((B, 'fx:foreign-dependency'),)
        rows = replay(scenario(right, left), (broken, intact), at=1000)['scopes']
        self.assertEqual([r['status'] for r in rows], ['fixture_unknown'] * 2)
        self.assertEqual([r['reason'] for r in rows], ['cross_cohort'] * 2)

    def test_rejects_shared_source_in_declared_disjoint_manifest(self):
        left, a = queued()
        right, b = empty(B, 'b')
        source = left['pins']['sources']['rules']
        right['pins']['sources']['rules'] = b['pins']['sources']['rules'] = source
        b['rules']['source'] = source
        result = replay(scenario(left, right), (a, b), at=1000)
        self.assertEqual(result['reason'], 'ambiguous_partition')
        self.assertEqual(result['scopes'], ())

    def test_pending_arm_accepts_only_its_distinct_owned_plan(self):
        expected, cut = queued(extra_topology=((FIX, NEG, 'negative', (CHECK,)),),
                               extra_tasks=(task(FIX, target=NEG, selector='negative', deps=(CHECK,)),))
        rows = findings(one(expected, cut))
        self.assertEqual(rows[NEG]['state'], 'planned_conditional')
        self.assertEqual(rows[POS]['state'], 'planning_gap')
        cut['graph']['rows']['tasks'][-1]['owner'] = None
        self.assertEqual(findings(one(expected, cut))[NEG]['state'], 'planning_gap')

    def test_staging_without_an_attempt_is_evidence_but_ready_alone_is_not(self):
        plan = task(FIX, target=NEG, selector='negative', deps=(CHECK,))
        plan['attempt'] = None
        expected, cut = queued(extra_topology=((FIX, NEG, 'negative', (CHECK,)),), extra_tasks=(plan,))
        self.assertEqual(findings(one(expected, cut))[NEG]['state'], 'planned_conditional')
        plan['stage'] = 'ready'
        self.assertEqual(findings(one(expected, cut))[NEG]['state'], 'planning_gap')

    def test_only_exact_verdict_activates_an_arm(self):
        for token, active, inactive in (('positive', POS, NEG), ('negative', NEG, POS)):
            with self.subTest(token=token):
                v = verdict(token)
                expected, cut = queued(returned=True, verdicts=(v,), expected_verdicts=(v['key'],))
                rows = findings(one(expected, cut))
                self.assertEqual(rows[active]['state'], 'missing_current')
                self.assertIn(v['key'], rows[active]['evidence'])
                self.assertEqual(rows[inactive]['state'], 'not_applicable')
                self.assertNotEqual(rows[JOIN]['state'], 'finished')

    def test_negative_correction_needs_exact_trigger_changed_revision_and_edge(self):
        v = verdict()
        for deps, trigger, revision, want in (
            ((CHECK,), v['key'], 'fx:work-v2', 'continuing'),
            ((CHECK,), v['key'], 'fx:work-v1', 'missing_current'),
            ((CHECK,), (A, 'fx:wrong-verdict'), 'fx:work-v2', 'missing_current'),
            ((LEFT,), v['key'], 'fx:work-v2', 'missing_current'),
        ):
            with self.subTest(deps=deps, trigger=trigger, revision=revision):
                fix = task(FIX, target=NEG, selector='negative', deps=deps, trigger=trigger)
                fix['revision'] = revision
                expected, cut = queued(returned=True, verdicts=(v,), expected_verdicts=(v['key'],),
                                       extra_topology=((FIX, NEG, 'negative', deps),), extra_tasks=(fix,))
                self.assertEqual(findings(one(expected, cut))[NEG]['state'], want)

    def test_corrected_leg_cannot_reuse_the_rejected_leg_revision(self):
        legs = ((LEFT, 'fx:attempt-left', 'fx:left-v1'), (RIGHT, 'fx:attempt-right', 'fx:work-v1'))
        v = verdict(legs=legs, rejected=legs[0])
        fix = task(FIX, target=NEG, selector='negative', deps=(CHECK,), trigger=v['key'])
        fix['revision'] = 'fx:left-v1'
        expected, cut = queued(returned=True, verdicts=(v,), expected_verdicts=(v['key'],),
                               extra_topology=((FIX, NEG, 'negative', (CHECK,)),), extra_tasks=(fix,))
        cut['graph']['rows']['tasks'][0]['revision'] = 'fx:left-v1'
        self.assertEqual(findings(one(expected, cut))[NEG]['state'], 'missing_current')
        fix['revision'] = 'fx:left-v2'
        self.assertEqual(findings(one(expected, cut))[NEG]['state'], 'continuing')
        v['rejected'] = (LEFT, 'fx:old-left', 'fx:left-v1')
        self.assertEqual(one(expected, cut)['reason'], 'conflicting_evidence')

    def test_join_verdict_is_independent_of_each_reviewed_leg(self):
        v = verdict(reviewer='fx:leg-worker')
        expected, cut = queued(returned=True, verdicts=(v,), expected_verdicts=(v['key'],))
        cut['graph']['rows']['tasks'][0]['owner'] = 'fx:leg-worker'
        self.assertEqual(one(expected, cut)['reason'], 'conflicting_evidence')

    def test_distinguishes_four_evidenced_next_states(self):
        expected, cut, addresses = next_states()
        rows = findings(one(expected, cut))
        self.assertEqual({k: rows[v]['state'] for k, v in addresses.items()},
                         {'continue': 'continuing', 'wait': 'waiting', 'route': 'routed', 'finish': 'finished'})
        self.assertEqual(rows[addresses['continue']]['fixture_stage'], 'ready')
        self.assertEqual(rows[addresses['wait']]['next_check'], 1200)
        self.assertIn((A, 'fx:decision-receipt'), rows[addresses['route']]['evidence'])

    def test_unsubstantiated_next_states_do_not_mask_missing_work(self):
        for case, field, value in (
            ('wait', 'owner', None), ('wait', 'next_check', None),
            ('route', 'receipt', None), ('finish', 'revision', 'fx:other-artifact'),
            ('finish', 'reviewer', 'fx:worker'),
        ):
            with self.subTest(case=case, field=field):
                expected, cut, addresses = next_states()
                row = next(p for p in cut['graph']['rows']['evidence'] if p['address'] == addresses[case])
                row[field] = value
                self.assertEqual(findings(one(expected, cut))[addresses[case]]['state'], 'missing_current')

    def test_exact_acceptance_does_not_close_an_outstanding_branch(self):
        expected, cut, addresses = next_states(blocked=True)
        rows = findings(one(expected, cut))
        self.assertNotEqual(rows[addresses['finish']]['state'], 'finished')
        self.assertEqual(rows[(A, I, addresses['finish'][2], 'fx:still-required')]['state'], 'missing_current')

    def test_reuses_original_episode_and_receipt_across_restart_and_revocation(self):
        prior = episode()
        for at, overdue in ((1599, False), (1600, True), (1730, True)):
            expected, cut = cardless(tag='original' if at == 1599 else 'restart')
            expected['pins']['scopes'] = (A, B)
            cut['pins']['scopes'] = (B, A)
            cut['as_of'] = at - 1
            cut['label'] = 'changed label'
            scope = one(expected, cut, at=at, prior=(deepcopy(prior),))
            clock = findings(scope)[ENTRY]['episode']
            self.assertEqual(clock['key'], (ENTRY, prior['opening_evidence']))
            self.assertEqual((clock['since'], clock['due_at'], clock['age'], clock['overdue']),
                             (1000, 1600, at - 1000, overdue))
            self.assertEqual(clock['delivered_at'], 1601 if at >= 1601 else None)
            self.assertEqual(clock['next_check'], 1500)
        revoked = one(expected | {'authority': 'revoked'}, cut, at=1731, prior=(prior,))
        self.assertEqual(revoked['reason'], 'revoked_cut')
        self.assertEqual(revoked['findings'], ())
        retained, = revoked['history']
        self.assertEqual(retained['verification'], 'not_reverified')
        self.assertEqual(retained['since'], 1000)
        self.assertIsNone(retained['overdue'])
        again = findings(one(expected, cut, at=1732, prior=(prior,)))[ENTRY]['episode']
        self.assertEqual((again['key'], again['due_at'], again['age']), (retained['key'], 1600, 732))

    def test_unknown_history_or_receipt_does_not_create_episode_or_reset_due(self):
        expected, cut = cardless()
        prior = episode()
        for records, verification in (((), 'no_history'), (None, 'history_unknown'), ((prior, prior), 'history_unknown'),
                                      ((prior | {'due_at': 999},), 'history_unknown')):
            clock = findings(one(expected, cut, at=1730, prior=records))[ENTRY]['episode']
            self.assertEqual(clock['verification'], verification)
            self.assertTrue(all(clock[k] is None for k in ('since', 'due_at', 'age', 'overdue', 'delivered_at')))
        wrong = prior | {'receipt': prior['receipt'] | {'opening_evidence': (A, 'fx:unrelated')}}
        clock = findings(one(expected, cut, at=1730, prior=(wrong,)))[ENTRY]['episode']
        self.assertEqual((clock['due_at'], clock['delivery']), (1600, 'unknown'))
        self.assertIsNone(clock['delivered_at'])

    def test_silence_does_not_close_history_but_exact_remedy_is_displayed(self):
        prior = episode()
        retained, = one(*empty(), at=1730, prior=(prior,))['history']
        self.assertEqual(retained['verification'], 'not_reverified')
        self.assertIsNone(retained['overdue'])
        rule_row = rule(ENTRY)
        link = (A, 'fx:linked-work')
        remedy = dict(key=(A, 'fx:resolves-entry'), address=ENTRY, kind='resolution',
                      opening_evidence=prior['opening_evidence'], witness=link, resolution='remedied')
        expected, cut = fixture(
            'a', (A,), members=((A, I),), rules=(rule_row,), topology=((link, ENTRY, 'always', ()),),
            expected_evidence=(remedy['key'],), roster=((A, I),), observed_rules=(deepcopy(rule_row),),
            tasks=(task(link, target=ENTRY, selector='always'),), evidence=(remedy,))
        clock = findings(one(expected, cut, at=1730, prior=(prior,)))[ENTRY]['episode']
        self.assertEqual((clock['verification'], clock['resolution'], clock['due_at']), ('resolved', remedy['key'], 1600))
        self.assertIs(clock['overdue'], False)
        remedy['opening_evidence'] = (A, 'fx:other-opening')
        clock = findings(one(expected, cut, at=1730, prior=(prior,)))[ENTRY]['episode']
        self.assertEqual(clock['verification'], 'not_reverified')
        self.assertIsNone(clock['overdue'])

    def test_refuses_incomplete_unavailable_foreign_and_stale_proof(self):
        mutations = (
            ('unavailable_cut', lambda e, c: c.update(availability='unavailable')),
            ('pin_mismatch', lambda e, c: c['pins'].update(scopes=(B,))),
            ('pin_mismatch', lambda e, c: c['pins'].update(policy=('fx:policy-a', 'fx:new-rule'))),
            ('pin_mismatch', lambda e, c: c['graph'].update(source=('fx:source-a-graph', 'fx:other-rev', 12))),
            ('future_cut', lambda e, c: c.update(as_of=1001)),
            ('stale_cut', lambda e, c: c.update(valid_until=1000)),
            ('unsupported_schema', lambda e, c: c.update(schema='runtime')),
            ('unverified_cut', lambda e, c: e.update(authority='unverified')),
            ('unreadable_cut', lambda e, c: c['graph'].update(rows=object())),
        )
        for reason, mutate in mutations:
            with self.subTest(reason=reason):
                expected, cut = cardless()
                mutate(expected, cut)
                row = one(expected, cut)
                self.assertEqual((row['status'], row['reason']), ('fixture_unknown', reason))
                self.assertEqual(row['findings'], ())
                self.assertIsNone(row['counts'])
        expected, cut = cardless()
        self.assertEqual(replay(scenario(expected), (), at=1000)['scopes'][0]['reason'], 'missing_cut')
        self.assertEqual(replay(scenario(expected), (cut, cut), at=1000)['scopes'][0]['reason'], 'conflicting_evidence')

    def test_refuses_dangling_cycle_and_stale_or_premature_verdict(self):
        for deps in ((LEFT,), ((A, 'fx:dangling'),)):
            with self.subTest(deps=deps):
                expected, cut = queued()
                expected['topology'] = ((LEFT, None, None, deps), *expected['topology'][1:])
                cut['graph']['rows']['tasks'][0]['deps'] = deps
                self.assertEqual(one(expected, cut)['reason'], 'invalid_graph')
        for returned, override in ((False, {}), (True, {'attempt': 'fx:old-attempt'}),
                                   (True, {'reviewer': 'fx:worker'}), (True, {'legs': ()})):
            with self.subTest(returned=returned, override=override):
                v = verdict(**override)
                expected, cut = queued(returned=returned, verdicts=(v,), expected_verdicts=(v['key'],))
                self.assertEqual(one(expected, cut)['reason'], 'conflicting_evidence')

    def test_literal_only_deterministic_and_no_ambient_reads(self):
        class NotLiteral:
            def __eq__(self, other):
                raise AssertionError('executed an input object')

        result = replay({'schema': NotLiteral()}, (), at=1000)
        self.assertEqual(result['reason'], 'unsupported_schema')
        expected, cut = queued()
        frozen = deepcopy((expected, cut))
        ordered = replay(scenario(expected), (cut,), at=1000)
        renamed = deepcopy(cut)
        renamed['rules']['rows'] = tuple(reversed(renamed['rules']['rows']))
        renamed['graph']['rows']['tasks'] = tuple(reversed(renamed['graph']['rows']['tasks']))
        renamed['label'] = 'display-only label'
        with (patch('builtins.open', side_effect=AssertionError('file I/O')),
              patch('time.time', side_effect=AssertionError('process clock')),
              patch('socket.socket', side_effect=AssertionError('network I/O'))):
            self.assertEqual(ordered, replay(scenario(expected), (renamed,), at=1000))
        self.assertEqual((expected, cut), frozen)

    def test_rejects_a_nonliteral_without_invoking_its_metaclass(self):
        class ActiveType(type):
            def __eq__(self, other):
                raise AssertionError('executed a foreign type comparison')

        class NotLiteral(metaclass=ActiveType):
            pass

        result = replay({'schema': NotLiteral()}, (), at=1000)
        self.assertEqual(result['reason'], 'unsupported_schema')

    def test_delivered_information_question_does_not_route_negative_verdict(self):
        expected, cut = negative_with_delivered_question()
        prior = episode() | {'address': NEG, 'receipt': None}
        scope = one(expected, cut, at=1730, prior=(prior,))
        rows = findings(scope)
        self.assertEqual(rows[JOIN]['state'], 'verdict_observed')
        self.assertEqual(rows[POS]['state'], 'not_applicable')
        self.assertEqual((rows[NEG]['state'], scope['counts']['orphaned']), ('missing_current', 1))
        self.assertEqual(rows[NEG]['evidence'], ((A, 'fx:verdict'),))
        clock = rows[NEG]['episode']
        self.assertEqual((clock['since'], clock['due_at'], clock['overdue']), (1000, 1600, True))
        self.assertEqual(clock['delivery'], 'unknown')

    def test_owned_linked_correction_routes_negative_verdict_even_with_question(self):
        expected, cut = negative_with_delivered_question(corrected=True)
        scope = one(expected, cut)
        self.assertEqual(scope['status'], 'fixture_evaluated', scope['reason'])
        row = findings(scope)[NEG]
        self.assertEqual((row['state'], scope['counts']['orphaned']), ('continuing', 0))
        self.assertEqual(row['owner'], 'fx:worker')
        self.assertEqual(row['evidence'], ((A, 'fx:verdict'), FIX))
        self.assertEqual(row['fixture_stage'], 'staged')
        self.assertNotIn('pickup', repr(scope).lower())
        self.assertNotIn('coverage', repr(scope).lower())

    def test_verdict_requires_returned_tasks_throughout_pinned_prerequisites(self):
        middle, upstream, unrelated = ((A, 'fx:' + name) for name in ('middle', 'upstream', 'unrelated'))
        for outcome, active, inactive in (('positive', POS, NEG), ('negative', NEG, POS)):
            with self.subTest(outcome=outcome, control='returned chain'):
                v = verdict(outcome)
                expected, cut = queued(
                    returned=True, verdicts=(v,), expected_verdicts=(v['key'],),
                    extra_topology=((middle, None, None, (upstream,)),
                                    (upstream, None, None, ()), (unrelated, None, None, ())),
                    extra_tasks=(task(middle, deps=(upstream,), stage='returned'),
                                 task(upstream, stage='returned'), task(unrelated, stage='running')))
                expected['topology'] = ((LEFT, None, None, (middle,)), *expected['topology'][1:])
                cut['graph']['rows']['tasks'][0]['deps'] = (middle,)
                prior = episode() | {'address': JOIN, 'receipt': None}
                control = one(expected, cut, at=1730, prior=(prior,))
                self.assertEqual(control['status'], 'fixture_evaluated', control['reason'])
                self.assertEqual({k: row['state'] for k, row in findings(control).items()},
                                 {JOIN: 'verdict_observed', active: 'missing_current', inactive: 'not_applicable'})
            for key in (middle, upstream):
                with self.subTest(outcome=outcome, running=key):
                    changed = deepcopy(cut)
                    tasks = changed['graph']['rows']['tasks']
                    next(row for row in tasks if row['key'] == key)['stage'] = 'running'
                    scope = one(expected, changed, at=1730, prior=(prior,))
                    self.assertEqual((scope['status'], scope['reason']),
                                     ('fixture_unknown', 'conflicting_evidence'))
                    self.assertEqual(scope['findings'], ())
                    self.assertIsNone(scope['counts'])
                    clock, = scope['history']
                    self.assertEqual((clock['key'], clock['since'], clock['due_at'], clock['next_check']),
                                     ((JOIN, prior['opening_evidence']), 1000, 1600, 1500))
                    self.assertEqual(clock['verification'], 'not_reverified')
                    self.assertIsNone(clock['delivered_at'])
                    self.assertNotIn('pickup', repr(scope).lower())
                    self.assertNotIn('coverage', repr(scope).lower())


def negative_with_delivered_question(*, corrected=False):
    v = verdict()
    question = dict(key=(A, 'fx:info-decision'), address=NEG, kind='decision',
                    owner='fx:decider', question='fx:info-question', trigger=v['key'],
                    receipt=dict(key=(A, 'fx:info-receipt'), address=NEG, owner='fx:decider',
                                 question='fx:info-question', delivered_at=990))
    options = {}
    if corrected:
        fix = task(FIX, target=NEG, selector='negative', deps=(CHECK,), trigger=v['key'])
        fix['revision'] = 'fx:work-v2'
        options = dict(extra_topology=((FIX, NEG, 'negative', (CHECK,)),), extra_tasks=(fix,))
    expected, cut = queued(returned=True, verdicts=(v,), expected_verdicts=(v['key'],), **options)
    expected['evidence'] = (question['key'],)
    cut['graph']['rows']['evidence'] = (question,)
    return expected, cut


def episode():
    opening = (A, 'fx:opening')
    return dict(address=ENTRY, opening_evidence=opening, since=1000, due_at=1600, next_check=1500,
                receipt=dict(key=(A, 'fx:notice'), address=ENTRY, opening_evidence=opening, delivered_at=1601))


def next_states(*, blocked=False):
    addresses = {k: (A, I, 'fx:' + k + '-outcome', 'fx:entry')
                 for k in ('continue', 'wait', 'route', 'finish')}
    work, done = (A, 'fx:work'), (A, 'fx:done')
    specs = (rule(addresses['continue'], allowed=('continuing',)),
             rule(addresses['wait'], allowed=('waiting',)),
             rule(addresses['route'], allowed=('routed',)),
             rule(addresses['finish'], allowed=('finished',), acceptance='fx:acceptance-standard'))
    if blocked:
        specs += (rule((A, I, addresses['finish'][2], 'fx:still-required')),)
    proof = (
        dict(key=(A, 'fx:wait'), address=addresses['wait'], kind='wait', owner='fx:accountable',
             constraint='fx:constraint', next_check=1200),
        dict(key=(A, 'fx:route'), address=addresses['route'], kind='decision', owner='fx:decider',
             question='fx:question', receipt=dict(key=(A, 'fx:decision-receipt'), address=addresses['route'],
                                                   question='fx:question', owner='fx:decider', delivered_at=990)),
        dict(key=(A, 'fx:finish'), address=addresses['finish'], kind='acceptance', task=done,
             attempt='fx:attempt-done', revision='fx:work-v1', reviewer='fx:reviewer',
             standard='fx:acceptance-standard'),
    )
    expected, cut = fixture(
        'a', (A,), members=((A, I),), rules=specs,
        topology=((work, addresses['continue'], 'always', ()), (done, addresses['finish'], 'always', ())),
        expected_evidence=((A, 'fx:wait'), (A, 'fx:route'), (A, 'fx:finish')),
        roster=((A, I),), observed_rules=deepcopy(specs),
        tasks=(task(work, target=addresses['continue'], selector='always', stage='ready'),
               task(done, target=addresses['finish'], selector='always', stage='returned')),
        evidence=proof)
    return expected, cut, addresses
