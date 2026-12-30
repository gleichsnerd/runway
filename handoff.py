"""Read-only handoff projection. Never an admission grant."""


import hashlib
import json
import re


STAGES = ('refinement', 'design', 'implementation', 'review')


def _require(valid):
    if not valid:
        raise ValueError('invalid or stale handoff')


def _fields(row, names):
    _require(type(row) is dict and set(row) == set(names.split()))


def _ref(value):
    _require(type(value) is str and re.fullmatch('[a-z0-9_-]{1,64}', value))


def _policy(row):
    fields = 'domain board project workspace revision enrollment autonomy stages current'
    parallel = isinstance(row, dict) and 'concurrency' in row
    _fields(row, fields + (' concurrency limits' if parallel else ''))
    if parallel:
        _require(row['concurrency'] == 'resource-v1')
    for name in ('domain', 'board', 'project', 'workspace'):
        _ref(row[name])
    _require(row['current'] is True and type(row['revision']) is int and row['revision'] > 0)
    _require(row['enrollment'] in ('managed', 'observe-only'))
    _require(row['autonomy'] in ('proposal-only', 'delegated', 'reserved'))
    stages = row['stages']
    _require(type(stages) is list and all(s in STAGES for s in stages))
    _require(len(set(stages)) == len(stages))
    if parallel:
        from .resource_plan import amounts
        amounts(row['limits'])


def _instructions(policy):
    base = (f"Project {policy['project']} revision {policy['revision']}; "
            f"{policy['enrollment']}, {policy['autonomy']}. Advice only. "
            "Recheck current scope and all holds; no automatic admission or release. ")
    fingerprint = hashlib.sha256(json.dumps(policy, sort_keys=True).encode()).hexdigest()
    base += (f"Renderer 3, policy {fingerprint}. A return is not approval. "
             "Require explicit design clearance, a failing test first for implementation, "
             "and exact-artifact independent review before acceptance. ")
    if 'concurrency' in policy:
        base += ('Use a separate context per card. Share reads; serialize writes against all '
                 'other access to the same resource. Disjoint work may share a specialist. '
                 'Respect global slots and cost budgets. Revalidate and atomically reserve '
                 'the complete claim before dispatch; this preview reserves nothing. ')
    if policy['autonomy'] != 'delegated' or not policy['stages']:
        reason = ('Refer reserved decisions to the human owner.' if policy['autonomy'] == 'reserved'
                  else 'Proposals only; preserve all execution holds.')
        return dict(planner=base + reason, worker=base + 'No assignment authorized.',
                    watch=base + 'Report unresolved decisions privately; never allocate.')
    base += 'Eligible stages only: ' + ', '.join(policy['stages']) + '. '
    if policy['enrollment'] == 'observe-only':
        base += 'Coordinator-only management with separate explicit permission. '
    planner = ('In the same pass examine each independent approved stage, even behind '
               'a later implementation hold. Verify live and archived links before staging. '
               'Recheck portfolio capacity and record the exact coordinator decision before '
               'advancing any staging-only card. Preserve originals and independent review. ')
    if 'design' in policy['stages']:
        planner += ('For design-verdict inspect the full result and current product decisions. '
                    'Record a reasoned pass, revision or hold. If blocked, name the specific '
                    'prerequisite, owner and next check; continue unrelated approved work. ')
    if 'implementation' in policy['stages']:
        planner += ('Only after separate implementation approval, name the producer, disjoint '
                    'source and test paths, acceptance checks and distinct reviewer. Reuse or '
                    'stage the linked build in the same pass under existing limits. Verify '
                    'the transition and actual pickup. For verify-manifest inspect RED/GREEN '
                    'evidence, dependencies and file hashes. Missing proof blocks review. ')
        if 'review' in policy['stages']:
            planner += 'Reuse or stage the linked blocked review alongside the build in the same pass. '
        else:
            planner += 'Preserve the separate review gate for its authorized owner. '
    if 'review' in policy['stages']:
        if 'concurrency' in policy:
            planner += ('check-review-claim requires a separate review card and resource claim. '
                        'Reuse its existing link when present. Never borrow a producer context. ')
        planner += ('Keep review blocked until the build returns. Recheck RED/GREEN evidence, '
                    'dependencies, reviewer capacity, independence and exact hashes before '
                    'a separate clearance to route independent review. Never retry unchanged '
                    'rejected bytes or treat clearance as a verdict. ')
    planner += ('Prepare useful successors without competing starts. Recheck all returns '
                'before ending the pass; do not defer a delegated decision to yourself.')
    return dict(
        planner=base + planner,
        worker=base + 'Do only separately assigned named work. For builds return RED/GREEN '
        'commands and outcomes, changed paths, hashes, limits and next owner. For independent '
        'review verify the exact hashes before and after checks; report PASS or HOLD.',
        watch=base + 'Verify actual worker starts; never allocate. Treat a design return without '
        'a verdict or specific impediment as a missed decision. Verify linked builds, RED/GREEN '
        'evidence and independent verdicts on matching hashes. Retain original times and '
        'escalate unresolved gaps privately at ten minutes, including after restart.')


ACTIVE = ('ready', 'claimed', 'running')


def _validate(step, now):
    fields = 'key owner stage since state approved prerequisites hold attempt bound reviewer exact'
    _require(type(step) is dict)
    review = step.get('stage') == 'review'
    _fields(step, fields + (' author' if review else ''))
    for name in ('key', 'owner', 'reviewer'):
        _ref(step[name])
    if review:
        _ref(step['author'])
    _require(step['stage'] in STAGES)
    _require(type(step['since']) is int and 0 <= step['since'] <= now)
    for name in ('approved', 'prerequisites', 'hold', 'exact'):
        _require(type(step[name]) is bool)
    _require(step['state'] in ACTIVE + ('missing', 'staged', 'returned'))
    if step['state'] == 'missing':
        _require(step['attempt'] is None)
    else:
        _ref(step['attempt'])
    if step['bound'] is not None:
        _fields(step['bound'], 'kind project board key owner attempt at')
        for name in ('kind', 'project', 'board', 'key', 'owner', 'attempt'):
            _ref(step['bound'][name])
        _require(type(step['bound']['at']) is int and step['bound']['at'] >= 0)


def _start(policy, step, now):
    event = step['bound']
    if not event or step['state'] not in ('running', 'returned'):
        return None
    expected = dict(kind='worker_bound', board=policy['board'], project=policy['project'],
                    key=step['key'], owner=step['owner'], attempt=step['attempt'], at=event['at'])
    if event == expected and step['since'] <= event['at'] <= now:
        return event['at']
    return None


def _action(policy, step, start, busy):
    if step['state'] in ACTIVE or step['state'] == 'returned' or step['bound'] is not None:
        if start is None:
            return 'verify'
        return 'review-result' if step['state'] == 'returned' else 'started'
    if (policy['autonomy'] != 'delegated' or step['stage'] not in policy['stages']
            or step['hold'] or not step['approved'] or not step['prerequisites']):
        return 'hold'
    owner = step['owner']
    if step['stage'] == 'review':
        if not step['exact'] or owner != step['reviewer'] or owner == step['author']:
            return 'hold'
    elif owner == step['reviewer']:
        return 'hold'
    if busy:
        return 'wait'
    return 'link' if step['state'] == 'missing' else 'decide'


def _next_check(policy, step, action, reviewer_free):
    if action != 'review-result':
        return None
    if (policy['autonomy'] != 'delegated' or step['stage'] not in policy['stages']
            or step['hold'] or not step['approved'] or not step['prerequisites']):
        return 'preserve-hold'
    if step['stage'] in ('design', 'implementation') and step['reviewer'] == step['owner']:
        return 'preserve-hold'
    if step['stage'] == 'design':
        return 'design-verdict'
    if step['stage'] == 'implementation':
        if 'review' not in policy['stages']:
            return 'preserve-hold'
        if not step['exact']:
            return 'verify-manifest'
        return 'independent-review' if reviewer_free else 'wait-reviewer'
    return None


def preview(snapshot):
    parallel = isinstance(snapshot, dict) and 'portfolio' in snapshot
    tracked = isinstance(snapshot, dict) and 'blockers' in snapshot
    _fields(snapshot, 'policy context now capacity steps' + (' portfolio' if parallel else '')
            + (' blockers' if tracked else ''))
    policy = snapshot['policy']
    _policy(policy)
    _policy(snapshot['context'])
    _require(policy == snapshot['context'] and parallel == ('concurrency' in policy))
    steps, now, capacity = snapshot['steps'], snapshot['now'], snapshot['capacity']
    _require(type(now) is int and now >= 0 and type(capacity) is dict)
    for owner, status in capacity.items():
        _ref(owner)
        _require(status in ('free', 'busy', 'unknown'))
    _require(type(steps) is list and len(steps) <= 256)
    for step in steps:
        _validate(step, now)
    by_key = {s['key']: s for s in steps}
    _require(len(by_key) == len(steps))
    blocked = set()
    if tracked:
        from . import blocker_recovery
        recovery = blocker_recovery.recover(policy, snapshot['blockers'], now, by_key)
        blocked = {item['key'] for item in recovery}
    occupied = {s['key'] for s in steps if s['state'] in ACTIVE or
                ((s['state'] == 'returned' or s['bound'] is not None)
                 and _start(policy, s, now) is None)}
    if parallel:
        from .resource_plan import Plan
        plan = Plan(snapshot, occupied)
    taken = set() if parallel else {by_key[k]['owner'] for k in occupied}
    rows = []
    for step in sorted(steps, key=lambda x: (x['since'], x['key'])):
        owner = step['owner']
        start = _start(policy, step, now)
        action = _action(policy, step, start, owner in taken or capacity.get(owner) != 'free')
        if step['key'] in blocked and action in ('wait', 'link', 'decide'):
            action = 'hold'
        extra = {}
        if parallel:
            action, extra = plan.consider(step['key'], action)
        elif action in ('link', 'decide'):
            taken.add(owner)
        deadline = step['since'] + 600
        rows.append(dict(key=step['key'], owner=owner, stage=step['stage'], action=action,
                         next_check=None, **extra,
                         since=step['since'], deadline=deadline, start=start,
                         overdue=start is None and now >= deadline and action != 'hold',
                         missed=start is not None and start > deadline))
    # Account for all active and proposed work before suggesting a review, even
    # if the reviewer's own assignment sorts after the producer's return.
    for row in rows:
        step = by_key[row['key']]
        reviewer = step['reviewer']
        available = reviewer not in taken and capacity.get(reviewer) == 'free'
        if row['key'] in blocked and row['action'] == 'review-result':
            row['next_check'] = 'preserve-hold'
            continue
        row['next_check'] = _next_check(policy, step, row['action'], available)
        if row['next_check'] == 'independent-review':
            if parallel:
                # A producer's footprint cannot be reused as the reviewer's claim.
                row['next_check'] = 'check-review-claim'
            else:
                taken.add(reviewer)
    instructions = _instructions(policy)
    instructions['planner'] += (' An empty queue is not completion. Compare promised outcomes '
                                'to verified delivery. Classify gaps even without eligible cards: '
                                'internal build, external alternative or narrower scope, protected '
                                'hold, or specific human decision. After two unchanged checks '
                                'require redesign within authority, not another identical retry. '
                                'Continue independent authorized work in the same pass.')
    instructions['watch'] += (' Track unresolved outcomes across stage changes. Preserve original '
                              'times, verify real remedies and escalate privately at ten minutes. '
                              'Do not equate a recheck, an unrelated start or a component pass '
                              'with delivery of the product.')
    follow_up = ["Data only (key:stage:owner:action:deadline UTC seconds):"]
    for row in rows:
        start = row['start'] if row['start'] is not None else 'unknown'
        overdue = 'yes' if row['overdue'] else 'no'
        missed = 'yes' if row['missed'] else 'no'
        follow_up.append('{key}:{stage}:{owner}:{action}:{deadline} since={since}'.format(**row)
                         + f' start={start} overdue={overdue} missed={missed}')
        if parallel:
            follow_up[-1] += f" context={row['context']} constraint={row['constraint'] or 'none'}"
        if row['next_check']:
            follow_up[-1] += f" next={row['next_check']}"
    for role in ('planner', 'watch'):
        instructions[role] += (' Require matching worker_bound, not Ready or claimed. '
                               'Review returned results for the next decision.\n' + '\n'.join(follow_up))
    result = dict(authorized=False, steps=rows, instructions=instructions)
    if tracked:
        result['recovery'] = recovery
        blocker_recovery.render(instructions, recovery)
    return result


def _unique(pairs):
    obj = dict(pairs)
    _require(len(obj) == len(pairs))
    return obj


def _setup(parser):
    parser.description = 'Preview one synthetic project handoff snapshot from stdin (64 KiB).'


def _run(_args):
    import sys
    try:
        raw = sys.stdin.buffer.read(65537)
        _require(len(raw) <= 65536)
        output = preview(json.loads(raw.decode('utf-8'), object_pairs_hook=_unique))
    except (ValueError, RecursionError):
        print(json.dumps(dict(authorized=False, error='invalid-or-stale')))
        raise SystemExit(2) from None
    print(json.dumps(output, sort_keys=True))


def register(ctx):
    ctx.register_cli_command('runway-handoff', 'Preview handoffs and role instructions', _setup, _run)
