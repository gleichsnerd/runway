"""Pure SR-03/04 diagnostic for independently pinned, synthetic cuts only.

The schema is a test interface, not a live inventory adapter. A scope is a
(domain, project, board, workspace) tuple; all identities are in the fx:
namespace. Obligation addresses are (scope, initiative, outcome, obligation).
Task and evidence keys are (scope, id). Times are caller-supplied integers.
The manifest pins each cohort's provenance, roster, rules, task topology and
evidence indexes independently of the observed cut. See the test fixture
builders for literal examples of the accepted records.
"""
from graphlib import CycleError, TopologicalSorter
import re


_SECTIONS = ('roster', 'rules', 'graph')
_SELECTORS = ('always', 'positive', 'negative')
_NEXT_STATES = ('continuing', 'waiting', 'routed', 'finished')
_PLAN_STAGES = ('staged', 'ready', 'running')
_UNRESOLVED = ('planning_gap', 'missing_current', 'waiting', 'routed', 'acceptance_blocked')
_ID = re.compile(r'fx:[a-z0-9][a-z0-9-]{0,63}')


class _Refused(ValueError):
    pass


def _require(condition, reason):
    if not condition:
        raise _Refused(reason)


def _id(value):
    return type(value) is str and _ID.fullmatch(value) is not None


def _time(value):
    return type(value) is int and value >= 0


def _record(value):
    return type(value) is dict and all(type(key) is str for key in value)


def _literal(value, depth=0):
    """Reject objects (including subclasses) before comparing or using them."""
    if depth > 20:
        return False
    kind = type(value)
    if value is None or kind is str or kind is int or kind is bool:
        return True
    if kind is tuple:
        return all(_literal(item, depth + 1) for item in value)
    return _record(value) and all(_literal(item, depth + 1) for item in value.values())


def _tuple(value, size):
    return type(value) is tuple and len(value) == size


def _scope(value):
    return _tuple(value, 4) and all(
        _id(part) and part.startswith('fx:' + kind + '-') and part != 'fx:' + kind + '-'
        for part, kind in zip(value, ('domain', 'project', 'board', 'workspace'))
    )


def _key(value):
    return _tuple(value, 2) and _scope(value[0]) and _id(value[1])


def _address(value):
    return _tuple(value, 4) and _scope(value[0]) and all(map(_id, value[1:]))


def _unique(rows, valid, reason):
    _require(type(rows) is tuple and all(map(valid, rows)), reason)
    unique = set(rows)
    _require(len(unique) == len(rows), reason)
    return unique


def _index(rows, field, valid, reason):
    _require(type(rows) is tuple and all(
        _record(row) and valid(row.get(field)) for row in rows
    ), reason)
    result = {row[field]: row for row in rows}
    _require(len(result) == len(rows), reason)
    return result


def _stamp(value, *, source=False):
    return (_tuple(value, 3 if source else 2) and _id(value[0]) and _id(value[1])
            and (not source or _time(value[2])))


def _pins(pins, reason):
    _require(_record(pins) and pins.keys() == {'cut', 'producer', 'policy', 'sources', 'scopes'}, reason)
    sources = pins['sources']
    _require(_id(pins['cut']) and _id(pins['producer']) and _stamp(pins['policy'])
             and _record(sources) and sources.keys() == set(_SECTIONS)
             and all(_stamp(item, source=True) for item in sources.values()), reason)
    scopes = _unique(pins['scopes'], _scope, reason)
    _require(bool(scopes), reason)
    return scopes


def _provenance(pins):
    return {pins['cut'], pins['producer'], pins['policy'][0],
            *(stamp[0] for stamp in pins['sources'].values())}


def _topology(rows, reason):
    _require(type(rows) is tuple, reason)
    result = {}
    for row in rows:
        _require(_tuple(row, 4), reason)
        key, target, selector, deps = row
        _require(_key(key) and key not in result and
                 ((target is None and selector is None) or
                  (_address(target) and selector in _SELECTORS)), reason)
        result[key] = (target, selector, _unique(deps, _key, reason))
    return result


def _rules(rows, reason):
    rules = _index(rows, 'address', _address, reason)
    for row in rules.values():
        required = {'address', 'selector', 'gate', 'join'}
        _require(required <= row.keys() <= required | {'allowed', 'acceptance', 'owner'} and
                 row['selector'] in _SELECTORS and
                 (row.get('acceptance') is None or _id(row['acceptance'])) and
                 (row.get('owner') is None or _id(row['owner'])), reason)
        allowed = _unique(row.get('allowed', _NEXT_STATES), lambda state: state in _NEXT_STATES, reason)
        _require(bool(allowed), reason)
        if row['selector'] == 'always':
            _require(row['gate'] is None and (row['join'] is None or _key(row['join'])), reason)
        else:
            _require(_key(row['gate']) and row['join'] is None, reason)
    return rules


def _scope_refs(value, known, depth=0):
    """Find typed scope references even beside a malformed/partial section."""
    if depth > 20:
        return
    if type(value) is tuple:
        if _scope(value):
            if value in known:
                yield value
        else:
            for item in value:
                yield from _scope_refs(item, known, depth + 1)
    elif _record(value):
        for item in value.values():
            yield from _scope_refs(item, known, depth + 1)


def _manifest(scenario):
    _require(_literal(scenario) and _record(scenario) and
             scenario.get('schema') == 'fixture-continuity-input/v1', 'unsupported_schema')
    rows = scenario.get('cohorts')
    _require(type(rows) is tuple and bool(rows), 'ambiguous_partition')
    cohorts, owners, sources = {}, {}, {}
    for row in rows:
        reason = 'ambiguous_partition'
        _require(_record(row) and row.keys() == {
            'pins', 'authority', 'members', 'rules', 'topology', 'verdicts', 'evidence',
        }, reason)
        pins = row['pins']
        scopes = _pins(pins, reason)
        provenance = _provenance(pins)
        _require(not scopes.intersection(owners) and not provenance.intersection(sources), reason)
        ident = pins['cut']
        cohorts[ident] = row
        owners.update(dict.fromkeys(scopes, ident))
        sources.update(dict.fromkeys(provenance, ident))
        _require(row['authority'] in ('current', 'revoked', 'unverified'), reason)
        _unique(row['members'], _key, reason)
        _rules(row['rules'], reason)
        _topology(row['topology'], reason)
        _unique(row['verdicts'], _key, reason)
        _unique(row['evidence'], _key, reason)
    for ident, row in cohorts.items():
        _require(all(owners[scope] == ident for scope in _scope_refs(row, owners)),
                 'ambiguous_partition')
    return cohorts, owners, sources


def _route(cuts, cohorts, owners, sources):
    _require(type(cuts) is tuple, 'unavailable_cut')
    routed, crossed = {}, set()
    for cut in cuts:
        _require(_record(cut), 'ambiguous_partition')
        pins = cut.get('pins')
        _require(_record(pins), 'ambiguous_partition')
        claimed = pins.get('cut')
        header = {owners[s] for s in _scope_refs(pins.get('scopes'), owners)}
        if _id(claimed) and claimed in cohorts:
            ident = claimed
        else:
            _require(len(header) == 1, 'ambiguous_partition')
            ident = next(iter(header))
        routed.setdefault(ident, []).append(cut)
        linked = {owners[s] for s in _scope_refs(cut, owners)} - {ident}
        # Observed shared provenance also makes supposed disjointness unsafe.
        tokens = [pins.get('producer')]
        policy = pins.get('policy')
        if _tuple(policy, 2):
            tokens.append(policy[0])
        observed_sources = pins.get('sources')
        if _record(observed_sources):
            tokens.extend(stamp[0] for stamp in observed_sources.values() if _tuple(stamp, 3))
        for section in _SECTIONS:
            part = cut.get(section)
            if _record(part):
                tokens.append(part.get('cut'))
                if _tuple(part.get('source'), 3):
                    tokens.append(part['source'][0])
        linked.update(sources[token] for token in tokens if _id(token) and token in sources
                      and sources[token] != ident)
        if linked:
            crossed.update(linked | {ident})
    return routed, crossed


def _sections(cut, expected, at):
    _require(_literal(cut), 'unreadable_cut')
    _require(cut.get('schema') == 'fixture-continuity-cut/v1', 'unsupported_schema')
    _require(cut.get('availability') == 'available', 'unavailable_cut')
    pins = cut['pins']
    scopes = _pins(pins, 'pin_mismatch')
    wanted = expected['pins']
    _require(scopes == set(wanted['scopes']) and
             all(pins[field] == wanted[field] for field in ('cut', 'producer', 'policy', 'sources')),
             'pin_mismatch')
    authority = expected['authority']
    _require(authority != 'revoked', 'revoked_cut')
    _require(authority == 'current', 'unverified_cut')
    start, seen, end = (cut.get(key) for key in ('valid_from', 'as_of', 'valid_until'))
    _require(all(map(_time, (start, seen, end))) and start <= seen < end, 'invalid_window')
    _require(seen <= at, 'future_cut')
    _require(at < end, 'stale_cut')
    rows = {}
    for name in _SECTIONS:
        part = cut.get(name)
        _require(_record(part) and part.get('complete') is True and 'rows' in part, 'incomplete_cut')
        _require(part.get('cut') == pins['cut'] and _stamp(part.get('source'), source=True) and
                 part['source'] == pins['sources'][name], 'pin_mismatch')
        rows[name] = part['rows']
    return rows, scopes


def _inventory(rows, scopes, expected):
    reason = 'invalid_graph'
    roster = _unique(rows['roster'], _key, reason)
    rules = _rules(rows['rules'], reason)
    _require(roster == set(expected['members']) and
             rules == _rules(expected['rules'], reason), 'inventory_mismatch')
    _require(all(scope in scopes for scope, _ in roster) and
             {address[:2] for address in rules} == roster, reason)
    graph = rows['graph']
    _require(_record(graph) and graph.keys() == {'tasks', 'verdicts', 'evidence'}, 'incomplete_cut')
    tasks = _index(graph['tasks'], 'key', _key, 'conflicting_evidence')
    topology = _topology(tuple((key, row.get('target'), row.get('selector'), row.get('deps'))
                               for key, row in tasks.items()), reason)
    _require(topology == _topology(expected['topology'], reason), 'inventory_mismatch')
    for key, (target, selector, deps) in topology.items():
        row = tasks[key]
        _require(key[0] in scopes and deps <= tasks.keys() and
                 row.get('stage') in ('draft', 'staged', 'ready', 'running', 'returned') and
                 (row.get('owner') is None or _id(row['owner'])) and
                 (_id(row.get('attempt')) or
                  (row.get('attempt') is None and row['stage'] in ('draft', 'staged', 'ready'))) and
                 _id(row.get('revision')), reason)
        if target is not None:
            _require(target in rules and key[0] == target[0] and
                     selector == rules[target]['selector'], reason)
    try:
        TopologicalSorter({key: deps for key, (_, _, deps) in topology.items()}).prepare()
    except CycleError:
        raise _Refused(reason) from None
    joins = {}
    for address, rule in rules.items():
        join = rule['join']
        if join is not None:
            _require(join in topology and topology[join][0] == address and
                     bool(topology[join][2]) and join not in joins, reason)
            joins[join] = topology[join][2]
    for rule in rules.values():
        if rule['gate'] is not None:
            gate = rule['gate']
            _require(gate in joins and topology[gate][0][:3] == rule['address'][:3], reason)
    return roster, rules, tasks, joins


def _prerequisites_returned(legs, tasks):
    """Walk the validated, manifest-pinned graph upstream of the join."""
    pending = list(legs)
    seen = set()
    while pending:
        key = pending.pop()
        if key in seen:
            continue
        task = tasks[key]
        if task['stage'] != 'returned':
            return False
        seen.add(key)
        pending.extend(task['deps'])
    return True


def _verdicts(rows, expected, tasks, joins):
    reason = 'conflicting_evidence'
    observed = _index(rows, 'key', _key, reason)
    _require(observed.keys() == set(expected), 'inventory_mismatch')
    by_join = {}
    for key, row in observed.items():
        join = row.get('join')
        _require(_key(join) and join in joins and join not in by_join and key[0] == join[0], reason)
        task = tasks[join]
        exact_join = (join, task['attempt'], task['revision'])
        exact_legs = {(leg, tasks[leg]['attempt'], tasks[leg]['revision']) for leg in joins[join]}
        reviewers_excluded = {tasks[leg].get('owner') for leg in (*joins[join], join)}
        legs = _unique(row.get('legs'), lambda item: _tuple(item, 3) and _key(item[0])
                       and _id(item[1]) and _id(item[2]), reason)
        _require(task['stage'] == 'returned' and _id(task.get('owner')) and
                 row.get('attempt') == task['attempt'] and row.get('revision') == task['revision'] and
                 row.get('outcome') in _SELECTORS[1:] and _id(row.get('reviewer')) and
                 row['reviewer'] not in reviewers_excluded and
                 all(_id(tasks[leg].get('owner')) for leg in joins[join]) and
                 legs == exact_legs and _prerequisites_returned(joins[join], tasks), reason)
        rejected = row.get('rejected', exact_join if row['outcome'] == 'negative' else None)
        if row['outcome'] == 'negative':
            _require(rejected == exact_join or any(rejected == leg for leg in exact_legs), reason)
        else:
            _require(rejected is None, reason)
        by_join[join] = row | {'rejected': rejected}
    return by_join


def _finding(rule, state, reason, *, owner=None, refs=(), next_check=None, stage=None):
    owner = owner or rule.get('owner')
    return dict(address=rule['address'], state=state, reason=reason, owner=owner,
                missing_owner=state == 'missing_current' and owner is None,
                evidence=refs, next_check=next_check, fixture_stage=stage)


def _evidence(rows, expected, rules):
    reason = 'conflicting_evidence'
    observed = _index(rows, 'key', _key, reason)
    _require(observed.keys() == set(expected), 'inventory_mismatch')
    by_address, receipts = {}, set()
    for key, row in observed.items():
        address = row.get('address')
        _require(_address(address) and address in rules and key[0] == address[0] and
                 row.get('kind') in ('wait', 'decision', 'acceptance', 'resolution'), 'invalid_graph')
        index = by_address.setdefault(address, {})
        _require(row['kind'] not in index, reason)
        index[row['kind']] = row
        receipt = row.get('receipt')
        if _record(receipt) and _key(receipt.get('key')):
            _require(receipt['key'] not in receipts, reason)
            receipts.add(receipt['key'])
    return by_address


def _wait(rule, row, refs):
    check = row.get('next_check')
    check = check if _time(check) else None
    if (_id(row.get('owner')) and _id(row.get('constraint')) and
            (check is not None or _id(row.get('wake')))):
        return _finding(rule, 'waiting', 'constraint_evidenced', owner=row['owner'],
                        refs=(*refs, row['key']), next_check=check)
    return None


def _routed(rule, row, refs, as_of):
    receipt = row.get('receipt')
    if (_id(row.get('owner')) and _id(row.get('question')) and _record(receipt) and
            _key(receipt.get('key')) and receipt['key'][0] == row['key'][0] and
            all(receipt.get(k) == row[k] for k in ('address', 'owner', 'question')) and
            _time(receipt.get('delivered_at')) and receipt['delivered_at'] <= as_of):
        return _finding(rule, 'routed', 'decision_delivered', owner=row['owner'],
                        refs=(*refs, row['key'], receipt['key']))
    return None


def _finished(rule, row, linked, tasks, refs):
    if rule.get('acceptance') is None or rule['acceptance'] != row.get('standard'):
        return None
    for task in linked:
        if (task['key'] == row.get('task') and task['stage'] == 'returned' and
                _id(task.get('owner')) and _id(row.get('reviewer')) and row['reviewer'] != task['owner'] and
                row.get('attempt') == task['attempt'] and row.get('revision') == task['revision'] and
                all(tasks[leg]['stage'] == 'returned' for leg in task['deps'])):
            return _finding(rule, 'finished', 'exact_acceptance', owner=task['owner'],
                            refs=(*refs, task['key'], row['key']))
    return None


def _owned_plan(task):
    return (_id(task.get('owner')) and task['stage'] in _PLAN_STAGES and
            (task['stage'] == 'staged' or _id(task.get('attempt'))))


def _classify(rule, tasks, linked, verdicts, proof, as_of):
    allowed = rule.get('allowed', _NEXT_STATES)
    join = rule['join']
    if join is not None:
        verdict = verdicts.get(join)
        task = tasks[join]
        if verdict is not None:
            return _finding(rule, 'verdict_observed', 'exact_verdict',
                            owner=task.get('owner'), refs=(join, verdict['key']))
        if 'waiting' in allowed and (_owned_plan(task) or
                                     (task['stage'] == 'returned' and _id(task.get('owner')))):
            reason = ('prerequisites_pending' if any(tasks[leg]['stage'] != 'returned'
                                                    for leg in task['deps']) else 'verdict_pending')
            return _finding(rule, 'waiting', reason, owner=task['owner'], refs=(join, *sorted(task['deps'])))
        # A join card is never its own successor or terminal acceptance.
        linked = tuple(task for task in linked if task['key'] != join)
    gate = rule['gate']
    refs = ()
    exact_trigger = None
    if gate is not None:
        linked = tuple(task for task in linked if gate in task['deps'])
        verdict = verdicts.get(gate)
        if verdict is None:
            plans = [task for task in linked if _owned_plan(task)]
            _require(len(plans) <= 1, 'conflicting_evidence')
            if plans:
                plan = plans[0]
                return _finding(rule, 'planned_conditional', 'linked_conditional_plan',
                                owner=plan['owner'], refs=(gate, plan['key']), stage=plan['stage'])
            return _finding(rule, 'planning_gap', 'conditional_plan_missing', refs=(gate,))
        if verdict['outcome'] != rule['selector']:
            return _finding(rule, 'not_applicable', 'other_verdict_arm', refs=(verdict['key'],))
        refs = (verdict['key'],)
        if rule['selector'] == 'negative':
            exact_trigger = verdict['key']
            linked = tuple(task for task in linked if task.get('trigger') == exact_trigger and
                           task['revision'] != verdict['rejected'][2])

    states = []
    if 'continuing' in allowed:
        states.extend(_finding(rule, 'continuing', 'owned_linked_successor', owner=task['owner'],
                               refs=(*refs, task['key']), stage=task['stage'])
                      for task in linked if _owned_plan(task))
    for kind, state, check in (
        ('wait', 'waiting', lambda row: _wait(rule, row, refs)),
        ('decision', 'routed', lambda row: _routed(rule, row, refs, as_of)),
        ('acceptance', 'finished', lambda row: _finished(rule, row, linked, tasks, refs)),
    ):
        # Delivery proves a question was asked, not that a correction or recheck exists.
        if kind == 'decision' and exact_trigger is not None:
            continue
        row = proof.get(kind)
        if state in allowed and row is not None and (exact_trigger is None or row.get('trigger') == exact_trigger):
            candidate = check(row)
            if candidate is not None:
                states.append(candidate)
    _require(len(states) <= 1, 'conflicting_evidence')
    return states[0] if states else _finding(rule, 'missing_current', 'next_state_missing', refs=refs)


def _cohort(cut, expected, at, history):
    rows, scopes = _sections(cut, expected, at)
    roster, rules, tasks, joins = _inventory(rows, scopes, expected)
    verdicts = _verdicts(rows['graph']['verdicts'], expected['verdicts'], tasks, joins)
    proof = _evidence(rows['graph']['evidence'], expected['evidence'], rules)
    linked = {}
    for task in tasks.values():
        if task.get('target') is not None:
            linked.setdefault(task['target'], []).append(task)
    findings = [_classify(rule, tasks, linked.get(address, ()), verdicts, proof.get(address, {}), cut['as_of'])
                for address, rule in sorted(rules.items())]
    unclosed = {row['address'][:3] for row in findings
                if row['state'] not in ('finished', 'not_applicable', 'verdict_observed')}
    for row in findings:
        if row['state'] == 'finished' and row['address'][:3] in unclosed:
            row['state'], row['reason'] = 'acceptance_blocked', 'required_branch_outstanding'
        address = row['address']
        prior = history.get(address) if history is not None else False
        resolution = proof.get(address, {}).get('resolution')
        row['episode'] = _clock(address, prior, at, finding=row, resolution=resolution)
        if row['next_check'] is None:
            row['next_check'] = row['episode']['next_check']
    result = {}
    for scope in scopes:
        scoped = tuple(row for row in findings if row['address'][0] == scope)
        missing = [row for row in scoped if row['state'] == 'missing_current']
        status = 'fixture_evaluated' if any(key[0] == scope for key in roster) else 'fixture_known_empty'
        counts = dict(orphaned=len({row['address'][1] for row in missing}),
                      unowned=sum(row['missing_owner'] for row in missing),
                      planning_gaps=sum(row['state'] == 'planning_gap' for row in scoped))
        result[scope] = _scope_result(scope, status, findings=scoped, counts=counts,
                                      history=_scope_history(history, scope, at, scoped))
    return result


def _scope_result(scope, status, *, reason=None, findings=(), counts=None, history=()):
    return dict(scope=scope, status=status, reason=reason, findings=findings, counts=counts, history=history)


def _prior_rows(rows, owners, at):
    """Map each visible prior address to one checked row, or False if ambiguous."""
    if type(rows) is not tuple:
        return None  # History input itself is unavailable, not an empty ledger.
    history, receipts = {}, {}
    for row in rows:
        address = row.get('address') if _record(row) else None
        if not _address(address) or address[0] not in owners:
            continue
        if address in history or not _literal(row):
            history[address] = False
            continue
        opening = row.get('opening_evidence')
        since, due = row.get('since'), row.get('due_at')
        if (not _key(opening) or opening[0] != address[0] or
                not all(map(_time, (since, due))) or since > min(due, at)):
            history[address] = False
            continue
        next_check = row.get('next_check')
        history[address] = dict(key=(address, opening), since=since, due_at=due,
                                next_check=next_check if _time(next_check) and next_check >= since else None,
                                delivered_at=None)
        receipt = row.get('receipt')
        if (_record(receipt) and _key(receipt.get('key')) and receipt['key'][0] == address[0] and
                receipt.get('address') == address and receipt.get('opening_evidence') == opening and
                _time(receipt.get('delivered_at')) and since <= receipt['delivered_at'] <= at):
            receipts.setdefault(receipt['key'], []).append((address, receipt['delivered_at']))
    for claims in receipts.values():
        if len(claims) == 1:
            address, delivered_at = claims[0]
            if history[address] is not False:
                history[address]['delivered_at'] = delivered_at
    return history


def _clock(address, prior, at, *, finding=None, resolution=None):
    clock = dict(address=address, key=None, since=None, due_at=None, age=None, overdue=None,
                 delivery='unknown', delivered_at=None, next_check=None, resolution=None,
                 verification='history_unknown' if prior is False else 'no_history')
    if not prior:
        return clock
    clock.update(prior)
    state = finding['state'] if finding else None
    clock['verification'] = 'not_reverified'
    clock['age'] = at - prior['since']
    if prior['delivered_at'] is not None:
        clock['delivery'] = 'delivered'
    if state in _UNRESOLVED:
        clock['verification'] = 'verified_unresolved'
        clock['overdue'] = at >= prior['due_at']
    elif resolution is not None and resolution.get('opening_evidence') == prior['key'][1]:
        kind = resolution.get('resolution')
        if (resolution.get('witness') in finding['evidence'] and
                ((kind == 'remedied' and state in ('continuing', 'finished', 'planned_conditional')) or
                 (kind == 'no_longer_applies' and state == 'not_applicable'))):
            clock.update(verification='resolved', overdue=False, resolution=resolution['key'])
    return clock


def _scope_history(history, scope, at, findings=()):
    current = {row['address']: row['episode'] for row in findings}
    return tuple(current[address] if address in current else _clock(address, history[address], at)
                 for address in sorted(history or {}) if address[0] == scope)


def replay_fixture(scenario, cuts, *, at, prior_episodes=()):
    """Evaluate literal inputs without modifying them or consulting ambient state."""
    result = dict(schema='fixture-continuity-result/v1', runtime_attestation=False,
                  advisory_only=True, reason=None, scopes=())
    try:
        _require(_time(at), 'invalid_replay_time')
        cohorts, owners, sources = _manifest(scenario)
    except _Refused as exc:
        return result | {'reason': str(exc)}
    history = _prior_rows(prior_episodes, owners, at)
    try:
        routed, crossed = _route(cuts, cohorts, owners, sources)
    except _Refused as exc:
        return result | {'reason': str(exc), 'scopes': tuple(
            _scope_result(scope, 'fixture_unknown', reason=str(exc),
                          history=_scope_history(history or {}, scope, at)) for scope in sorted(owners)
        )}
    scopes = {}
    for ident, expected in cohorts.items():
        try:
            _require(ident not in crossed, 'cross_cohort')
            observed = routed.get(ident, ())
            _require(bool(observed), 'missing_cut')
            _require(len(observed) == 1, 'conflicting_evidence')
            scopes.update(_cohort(observed[0], expected, at, history))
        except _Refused as exc:
            for scope in expected['pins']['scopes']:
                scopes[scope] = _scope_result(scope, 'fixture_unknown', reason=str(exc),
                                              history=_scope_history(history or {}, scope, at))
    return result | {'scopes': tuple(scopes[scope] for scope in sorted(scopes))}
