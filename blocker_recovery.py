"""Classify unresolved product outcomes. No tasks, notifications or authority writes."""
import hashlib
import json

from .handoff import _fields, _ref, _require


_KINDS = ('internal', 'external', 'human', 'protected')
_GUIDE = {
    'scope-design': 'Define the missing interface, design owner and acceptance check. No build clearance.',
    'plan-build': 'Define the smallest missing internal capability and owner. Check existing '
                  'work, get design clearance and a failing acceptance test before implementation.',
    'evaluate-alternative': 'Test the named supported alternative against the same acceptance '
                            'criteria. Keep the original blocked and check for lost guarantees.',
    'narrow-scope': 'Identify an independently useful slice and its omissions. Propose, never '
                    'silently approve, a scope change. Name the external owner and wake condition.',
    'redesign': 'Stop repeating the same check. Assign the accountable design owner a different '
                'approach with a falsifiable test. No unchanged retries or bypasses.',
    'request-decision': 'Present the referenced human decision with options, consequences and '
                        'a recommendation. Preserve the hold until a verified decision.',
    'preserve-hold': 'Keep the protected step blocked. Identify the missing clearance or evidence '
                     'and record its owner and observable wake condition.',
}


def _history(checks, since, now):
    _require(type(checks) is list and len(checks) <= 64)
    last, stalled, seen = since - 1, 0, set()
    for check in checks:
        _fields(check, 'at result ref')
        _ref(check['ref'])
        _require(check['ref'] not in seen and type(check['at']) is int
                 and last < check['at'] <= now)
        _require(check['result'] in ('unchanged', 'verified-progress'))
        seen.add(check['ref'])
        last = check['at']
        stalled = stalled + 1 if check['result'] == 'unchanged' else 0
    return stalled


def _decision(policy, gap, stalled, protected):
    if gap['kind'] == 'human':
        return 'request-decision'
    if (protected or gap['kind'] == 'protected' or policy['autonomy'] != 'delegated'
            or policy['enrollment'] != 'managed' or 'design' not in policy['stages']):
        return 'preserve-hold'
    if stalled >= 2:
        return 'redesign'
    if gap['kind'] == 'external':
        return 'evaluate-alternative' if gap['alternative'] else 'narrow-scope'
    return 'plan-build' if 'implementation' in policy['stages'] else 'scope-design'


def recover(policy, blockers, now, steps):
    _require(type(blockers) is list and len(blockers) <= 128)
    output = {}
    for gap in blockers:
        _fields(gap, 'key project board revision owner kind since checks evidence '
                     'decision alternative escalated')
        for field in ('key', 'owner', 'evidence'):
            _ref(gap[field])
        key, kind, since = gap['key'], gap['kind'], gap['since']
        _require(kind in _KINDS and key not in output)
        _require(type(gap['revision']) is int and all(
            gap[name] == policy[name] for name in ('project', 'board', 'revision')))
        _require(type(since) is int and 0 <= since <= now)
        if kind == 'human':
            _ref(gap['decision'])
        else:
            _require(gap['decision'] is None)
        if gap['alternative'] is not None:
            _ref(gap['alternative'])
            _require(kind == 'external' and gap['alternative'] != key)
        stalled = _history(gap['checks'], since, now)
        step = steps.get(key)
        protected = step is not None and (step['hold'] or not step['approved']
                                          or step['stage'] not in policy['stages'])
        action = _decision(policy, gap, stalled, protected)
        deadline, prior = since + 600, gap['escalated']
        due = since if kind == 'human' else deadline
        # A confirmed receipt may predate the current classification, not the episode.
        _require(prior is None or (type(prior) is int and since <= prior <= now))
        identity = [policy[k] for k in ('domain', 'workspace', 'project', 'board')]
        identity += [key, since]
        episode = hashlib.sha256(json.dumps(identity, separators=(',', ':')).encode()).hexdigest()
        output[key] = dict(key=key, owner=gap['owner'], evidence=gap['evidence'], kind=kind,
                           action=action, since=since, escalation_due=due,
                           deadline=deadline, overdue=now >= deadline,
                           stalled=stalled, episode=episode, escalate=now >= due and prior is None,
                           audience='human' if kind == 'human' else 'coordinator',
                           decision=gap['decision'], alternative=gap['alternative'])
    return sorted(output.values(), key=lambda row: (row['since'], row['key']))


def render(instructions, rows):
    if not rows:
        return
    planner = ['Open outcomes remain open even with an empty queue. Continue unrelated approved '
               'work now. Reuse existing links. Recovery is advice, never a grant.']
    watch = ['Verify the actual remedy, not another note. Never allocate. Deduplicate by episode; '
             'escalate only to the named audience when due. Preserve the original deadline.']
    for action in sorted({r['action'] for r in rows}):
        planner.append(action + ': ' + _GUIDE[action])
    for item in rows:
        line = ('Data: {key} owner={owner} action={action} evidence={evidence} '
                'since={since} deadline={deadline} escalation_due={escalation_due} '
                'audience={audience} escalate={escalate} '
                'episode={episode}').format(**item)
        if item['decision']:
            line += ' decision=' + item['decision']
        if item['alternative'] and item['action'] == 'evaluate-alternative':
            line += ' alternative=' + item['alternative']
        planner.append(line)
        watch.append(line)
    instructions['planner'] += '\n' + '\n'.join(planner)
    instructions['watch'] += '\n' + '\n'.join(watch)
