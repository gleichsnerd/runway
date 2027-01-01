"""Admission for a closed, coordinator-controlled inventory. Never dispatch workers."""
from collections import Counter
from contextlib import closing
import hashlib
import json
import re
import sqlite3

if __package__:
    from .resource_plan import Plan, check, reference
else:
    from resource_plan import Plan, check, reference


JOURNAL = 'ready-claims.json'


def mode(cfg):
    value = cfg.get('execution_mode', 'parallel')
    if value not in ('serial', 'parallel'):
        raise ValueError('execution_mode must be parallel or serial')
    return value


class OverCapacity(ValueError):
    """Observed charges already exceed a declared resource limit."""


def managed_reviews(policy):
    """Explicitly scoped admission, never a fallback for missing exclusive control."""
    return (policy.get('authority') == 'managed-reviews' and 'exclusive' not in policy
            and 'board' not in policy and type(policy.get('boards')) is list
            and bool(policy['boards']) and policy.get('snapshot_reviews') is True
            and policy.get('permits') == {})


def _authority(policy):
    return managed_reviews(policy) or ('authority' not in policy and policy.get('exclusive') is True)


def execution(api, cfg, root, jobs):
    """Configured preference vs effective admission. Never a dispatch grant."""
    selected = mode(cfg)
    report = dict(configured=selected, effective=selected, restrictions=[])
    issues = report['restrictions']
    if 'managed_ready' not in cfg:
        if (root / JOURNAL).exists():
            report['effective'] = 'blocked'
            issues.append('pending-journal')
        else:
            report['effective'] = 'serial'
            if selected == 'parallel':
                issues.append('resource-policy-missing')
        return report, set()
    policy = cfg['managed_ready']
    try:
        check(type(policy) is dict and type(policy.get('until')) is int)
        if policy['until'] <= api.time.time():
            issues.append('expired-policy')
        if managed_reviews(policy):
            report['authority'] = 'managed-reviews'
        if not _authority(policy):
            issues.append('exclusive-control-unverified')
        check(not issues and isinstance(policy['permits'], dict))
        owners, ledger = inventory(api, cfg, root, jobs)
        if 'boards' in policy:
            report['external_claims'] = sum(1 for (board, task), (status, _) in jobs.items()
                                            if status in ('ready', 'running', 'review')
                                            and _key(policy, board, task) not in ledger)
    except OverCapacity:
        report['effective'] = 'blocked'
        issues.append('observed-over-capacity')
        return report, set()
    except INVALID:
        report['effective'] = 'blocked'
        if not issues:
            issues.append('policy-or-occupancy-unverified')
        return report, set()
    overlap = {owner for owner, count in owners.items() if count > 1}
    if selected == 'serial' and overlap:
        issues.append('draining-overlap')
    if not policy['permits'] and not policy.get('review_template'):
        issues.append('no-authorized-claims')
        report['effective'] = 'blocked'
    if sum(owners.values()) >= policy['limits']['slots']:
        issues.append('portfolio-full')
    return report, overlap if selected == 'parallel' else set()


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _scope(policy, board):
    if 'boards' not in policy:
        check(board == policy['board'])
        return board
    boards = policy['boards']
    check('board' not in policy and type(boards) is list and board in boards
          and all(type(b) is str and b for b in boards) and len(boards) == len(set(boards)))
    scope = [board, sorted(boards)]
    if managed_reviews(policy):
        scope.append('managed-reviews')
    return scope


def _key(policy, board, task):
    return _digest(['review', board, task]) if 'boards' in policy else task


def _engineering(policy):
    return ('boards' in policy and 'authority' not in policy and policy.get('exclusive') is True
            and policy.get('snapshot_reviews') is True and policy.get('permits') == {}
            and 'implementation_cost' in policy)


def implementation_pin(api, cfg, pin, artifact, writes, reads):
    """Bind the coordinator's declared resources to this exact staged row."""
    try:
        policy = cfg['managed_ready']
        check(_engineering(policy) and api.time.time() < policy['until'])
        check(cfg['boards'][pin['board']]['release'] is True and 'coordinator_only' not in pin)
        check(re.fullmatch('[0-9a-f]{64}', artifact) and 'snapshot' in pin)
        check(type(writes) in (list, tuple) and type(reads) in (list, tuple) and writes)
        resources = {}
        for access, keys in (('write', writes), ('read', reads)):
            for key in keys:
                reference(key)
                check(key not in resources)
                resources[key] = access
        scope = _digest(['implementation', _scope(policy, pin['board']), policy['epoch'],
                         policy['implementation_cost'], pin['digest'], artifact, resources])
        issued = dict(pin, implementation=dict(artifact=artifact, resources=resources, scope=scope))
        claim = _claim(policy, issued)
        plan = Plan(dict(policy=dict(limits=policy['limits']), now=0, steps=[dict(key=pin['task'])],
                         portfolio=dict(complete=True, as_of=0, active={}, claims={pin['task']: claim})), set())
        check(plan.reserve(claim) is None)
        return issued
    except INVALID as exc:
        raise ValueError('Expected exclusive portfolio, verified snapshot and exact resource set') from exc


def _permit(policy, pin):
    scope = _scope(policy, pin['board'])
    if 'implementation' in pin:
        check(_engineering(policy) and 'review' not in pin and 'coordinator_only' not in pin)
        item = pin['implementation']
        check(item['scope'] == _digest(['implementation', scope, policy['epoch'],
              policy['implementation_cost'], pin['digest'], item['artifact'], item['resources']]))
        return dict(task=pin['task'], owner=pin['owner'], kind='implementation',
                    context=_digest(pin['snapshot']), resources=item['resources'],
                    cost=policy['implementation_cost'], scope=item['scope'])
    if 'boards' in policy:
        check('review' in pin and not policy['permits'] and policy.get('snapshot_reviews') is True)
        check('snapshot' in pin)
    if 'review' not in pin:
        return policy['permits'][pin['digest']]
    check(pin['digest'] not in policy['permits'])
    template = policy['review_template']
    check(set(template) == {'resources', 'cost'})
    review = pin['review']
    check(review['scope'] == _digest([_scope(policy, pin['board']), policy['epoch'], template, pin['digest']]))
    return dict(template, task=pin['task'], owner=pin['owner'], kind='review',
                context=_digest(pin['snapshot']) if 'boards' in policy else pin['digest'],
                artifact=review['artifact'], author=review['author'])


def review_pin(api, cfg, pin, review):
    """Coordinator supplies a verified immutable artifact and its independent author."""
    try:
        policy = cfg['managed_ready']
        check(_authority(policy) and type(policy['until']) is int and api.time.time() < policy['until'])
        reference(policy['epoch'])
        artifact, author = review
        reference(author)
        check(author.casefold() != pin['owner'].casefold())
        scope = _digest([_scope(policy, pin['board']), policy['epoch'], policy['review_template'], pin['digest']])
        issued = dict(pin, review=dict(author=author, artifact=artifact, scope=scope))
        claim = _claim(policy, issued)
        plan = Plan(dict(policy=dict(limits=policy['limits']), now=0, steps=[dict(key=pin['task'])],
                         portfolio=dict(complete=True, as_of=0, active={}, claims={pin['task']: claim})), set())
        check(plan.reserve(claim) is None)
        return issued
    except INVALID as exc:
        raise ValueError('Review requires current authority, independent author and valid read-only template') from exc


def verify_pin(api, cfg, pin, root=None):
    try:
        policy = cfg.get('managed_ready', {})
        kind = 'implementation' if 'implementation' in pin else 'review'
        digest = pin[kind]['artifact'] if policy.get('snapshot_reviews') else None
        expected = api.fingerprint(cfg, pin['board'], pin['task'], root=root,
                                   coordinator_only=pin.get('coordinator_only') is True, artifact=digest)
        if 'review' in pin:
            expected = review_pin(api, cfg, expected, (pin['review']['artifact'], pin['review']['author']))
        if 'implementation' in pin:
            item = pin['implementation']
            writes = [k for k, v in item['resources'].items() if v == 'write']
            reads = [k for k, v in item['resources'].items() if v == 'read']
            expected = implementation_pin(api, cfg, expected, digest, writes, reads)
        check(expected == pin)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError('Invalid reserve') from exc


def _claim(policy, pin):
    item = _permit(policy, pin)
    check(item['task'] == pin['task'] and item['owner'] == pin['owner'])
    reference(item['owner'])
    if item['kind'] == 'review':
        reference(item['author'])
        check(item['author'] != item['owner'] and re.fullmatch('[a-f0-9]{64}', item['artifact']))
        check(all(mode == 'read' for mode in item['resources'].values()))
    else:
        check(item['kind'] == 'implementation' and 'write' in item['resources'].values())
    return {field: item[field] for field in ('context', 'resources', 'cost')}


def _identity(api, spec, task):
    with closing(api.connect(spec)) as db:
        db.row_factory = sqlite3.Row
        row = db.execute('SELECT * FROM tasks WHERE id=?', (task,)).fetchone()
        fields = ('id', 'assignee', 'title', 'body', 'project_id', 'workspace_path',
                  'workspace_kind', 'created_by', 'max_runtime_seconds')
        return _digest([row[k] for k in fields])


def _verify_occupancy(api, boards, jobs):
    """Require a complete task view and a bijection with open attempts per board."""
    observed = {}
    for board, spec in boards.items():
        with closing(api.connect(spec)) as db:
            db.execute('BEGIN')
            running = {}
            for task, status, owner, run in db.execute(
                    'SELECT id,status,assignee,current_run_id FROM tasks'):
                check(status in ('triage', 'todo', 'scheduled', 'blocked', 'ready',
                                 'running', 'review', 'done', 'archived'))
                if status == 'running':
                    check(type(run) is int and run > 0 and run not in running)
                    running[run] = (task, owner)
                else:
                    check(run is None)
                if status not in ('done', 'archived'):
                    check(isinstance(owner, str) and owner.strip() and task)
                    observed[board, task] = (status, owner)
            # Scan from the run side too: a missing pointer cannot hide a claim.
            for run, task, profile, status, end in db.execute(
                    "SELECT id,task_id,profile,status,ended_at FROM task_runs "
                    "WHERE ended_at IS NULL OR status='running'"):
                check(status == 'running' and end is None)
                check(running.pop(run, None) == (task, profile))
            check(not running)
    check(observed == jobs)


def _validate_managed_envelopes(cfg, policy):
    """Validate all configured envelopes before any admission, even for idle boards."""
    occupancy = policy.get('occupancy', {})
    check(type(occupancy) is dict and occupancy.keys() <= cfg['boards'].keys())
    claims = {}
    for board, envelope in occupancy.items():
        check(type(envelope) is dict and set(envelope) == {'project', 'owner', 'resources', 'cost'})
        check(envelope['project'] == cfg['boards'][board]['project'] and envelope['owner'] in cfg['staff'])
        key = _digest(['envelope', board])
        claims[key] = dict(context=key, resources=envelope['resources'], cost=envelope['cost'])
    Plan(dict(policy=dict(limits=policy['limits']), now=0, steps=[dict(key=k) for k in claims],
              portfolio=dict(complete=True, as_of=0, active={}, claims=claims)), set())


def _external(api, cfg, policy, board, task, status, owner):
    """Charge a trusted worst-case workload envelope. Never grant or release work."""
    check('boards' in policy and owner in cfg['staff'])
    spec = cfg['boards'][board]
    envelope = policy['occupancy'][board]
    check(set(envelope) == {'project', 'owner', 'resources', 'cost'})
    check(envelope['project'] == spec['project'] and envelope['owner'] == owner)
    if managed_reviews(policy):
        check(all(access == 'read' for access in envelope['resources'].values()))
    with closing(api.connect(spec)) as db:
        observed = db.execute('SELECT status,assignee,project_id,workspace_kind,workspace_path '
                              'FROM tasks WHERE id=?', (task,)).fetchone()
    check(observed == (status, owner, spec['project'], 'dir', spec['workspace']))
    return dict(context=_digest(['external', board, task]), resources=envelope['resources'],
                cost=envelope['cost'])


def inventory(api, cfg, root, jobs, candidate=None, *, pending=None):
    policy = cfg['managed_ready']
    check(_authority(policy) and type(policy['until']) is int)
    check(api.time.time() < policy['until'])
    reference(policy['epoch'])
    if 'implementation_cost' in policy:
        check(_engineering(policy))
        _validate_managed_envelopes(cfg, policy)
        sample = dict(context='writer', resources={'workspace': 'write'}, cost=policy['implementation_cost'])
        probe = Plan(dict(policy=dict(limits=policy['limits']), now=0, steps=[dict(key='writer')],
                          portfolio=dict(complete=True, as_of=0, active={}, claims={'writer': sample})), set())
        check(probe.reserve(sample) is None)
    if 'boards' in policy:
        check(policy.get('snapshot_reviews') is True)
        template = policy['review_template']
        check(set(template) == {'resources', 'cost'} and all(
            access == 'read' for access in template['resources'].values()))
        capacity = dict(template, context='template')
        probe = Plan(dict(policy=dict(limits=policy['limits']), now=0, steps=[dict(key='template')],
                          portfolio=dict(complete=True, as_of=0, active={}, claims={'template': capacity})), set())
        check(probe.reserve(capacity) is None)
        check(set(policy['boards']) == set(cfg['boards']) and not policy['permits'])
        for board, spec in cfg['boards'].items():
            _scope(policy, board)
            check(type(spec['release']) is bool)
        if managed_reviews(policy):
            _validate_managed_envelopes(cfg, policy)
    else:
        check(cfg['boards'][policy['board']]['release'] is True)
    _verify_occupancy(api, cfg['boards'], jobs)
    ledger = api.read(root / JOURNAL)
    if pending is not None:
        check(ledger == pending and candidate is not None)
        ledger = dict(ledger)
        del ledger[_key(policy, candidate['board'], candidate['task'])]
    active, owners = {}, Counter()
    for key, entry in ledger.items():
        pin = entry['pin']
        board, task = pin['board'], pin['task']
        spec = cfg['boards'][board]
        _scope(policy, board)
        check(key == _key(policy, board, task))
        check(spec['release'] is True or ('boards' in policy and pin.get('coordinator_only') is True))
        status, owner = jobs.get((board, task), (None, None))
        if status is None:
            with closing(api.connect(spec)) as db:
                row = db.execute('SELECT status,assignee FROM tasks WHERE id=?', (task,)).fetchone()
                check(row == ('done', pin['owner']))
            continue
        check(status in ('running', 'ready') and owner == pin['owner'])
        check(entry['identity'] == _identity(api, spec, task))
        check(entry['scope'] == _digest([cfg['boards'], cfg['coordinator'], policy['epoch']]))
        claim = _claim(policy, pin)
        if policy.get('snapshot_reviews'):
            kind = 'implementation' if 'implementation' in pin else 'review'
            api.verify_snapshot(root, cfg, board, pin['snapshot'], pin[kind]['artifact'])
        check(entry['permit'] == _digest(_permit(policy, pin)))
        active[key] = claim
        owners[owner] += 1
    for (scope, task), (status, owner) in jobs.items():
        if status in ('ready', 'running', 'review'):
            key = _key(policy, scope, task)
            if key in ledger:
                check(key in active and ledger[key]['pin']['board'] == scope)
            else:
                # Engineering requires a closed inventory, not an outside-work estimate.
                check(not _engineering(policy))
                active[key] = _external(api, cfg, policy, scope, task, status, owner)
                owners[owner] += 1
    if managed_reviews(policy):
        charges = Counter(slots=len(active))
        for item in active.values():
            for name, amount in item['cost'].items():
                check(name != 'slots' and type(amount) is int and amount > 0)
                charges[name] += amount
        if any(total > policy['limits'][name] for name, total in charges.items()):
            raise OverCapacity
    proposals = {}
    if candidate:
        proposal = _key(policy, candidate['board'], candidate['task'])
        check(proposal not in ledger)
        check(mode(cfg) == 'parallel' or not owners[candidate['owner']])
        # The next scan must be able to validate the entire projected portfolio.
        check(len(active) < 256)  # resource_plan.Plan inventory bound, not an owner cap
        proposals[proposal] = _claim(policy, candidate)
    plan = Plan(dict(policy=dict(limits=policy['limits']), now=0,
                     steps=[dict(key=k) for k in proposals],
                     portfolio=dict(complete=True, as_of=0, active=active, claims=proposals)), set())
    if candidate:
        check(plan.reserve(proposals[proposal]) is None)
    return owners, ledger


INVALID = (KeyError, ValueError, TypeError, AttributeError, IndexError, OSError, sqlite3.Error)


def parallel(api, cfg, root, jobs):
    try:
        return execution(api, cfg, root, jobs)[1]
    except INVALID:
        return set()


def reserve(api, cfg, root, pin, *, before_release=None):
    """Called under the existing lock. Persist intent before crossing the CLI boundary."""
    try:
        policy = cfg['managed_ready']
        spec = cfg['boards'][pin['board']]
        jobs, edges, missing = api.snapshot(cfg)
        check(not missing and not edges.get((pin['board'], pin['task'])))
        _, ledger = inventory(api, cfg, root, jobs, pin)
        claim_id = _key(policy, pin['board'], pin['task'])
        ledger[claim_id] = dict(pin=pin, identity=_identity(api, spec, pin['task']),
                                   scope=_digest([cfg['boards'], cfg['coordinator'], policy['epoch']]),
                                   permit=_digest(_permit(policy, pin)))
        verify_pin(api, cfg, pin, root=root)
        check(api.time.time() < policy['until'])
    except INVALID:
        return False
    path = root / JOURNAL
    existed = path.exists()
    api.save(path, ledger)
    if before_release is not None or 'boards' in policy:
        # Still under the coordinator lock. No unblock has been attempted here.
        committed = False
        try:
            if 'boards' in policy:
                try:
                    fresh, deps, unowned = api.snapshot(cfg)
                    check(not unowned and not deps.get((pin['board'], pin['task'])))
                    inventory(api, cfg, root, fresh, pin, pending=ledger)
                    verify_pin(api, cfg, pin, root=root)
                    check(api.load(root) == cfg and api.time.time() < policy['until'])
                except INVALID:
                    return False
            committed = before_release is None or before_release() is True
        finally:
            if not committed:
                if api.read(path) != ledger:
                    raise RuntimeError('Claim journal changed; reconcile before admission')
                del ledger[claim_id]
                if existed or ledger:
                    api.save(path, ledger)
                else:
                    path.unlink()
                if api.read(path) != ledger:
                    raise RuntimeError('Could not verify claim withdrawal')
        return committed
    return True
