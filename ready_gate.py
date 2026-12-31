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
        if policy.get('exclusive') is not True:
            issues.append('exclusive-control-unverified')
        check(not issues and isinstance(policy['permits'], dict))
        owners, _ = inventory(api, cfg, root, jobs)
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


def _permit(policy, pin):
    if 'review' not in pin:
        return policy['permits'][pin['digest']]
    check(pin['digest'] not in policy['permits'] and pin['board'] == policy['board'])
    template = policy['review_template']
    check(set(template) == {'resources', 'cost'})
    review = pin['review']
    check(review['scope'] == _digest([policy['board'], policy['epoch'], template, pin['digest']]))
    return dict(template, task=pin['task'], owner=pin['owner'], kind='review',
                context=pin['digest'], artifact=review['artifact'], author=review['author'])


def review_pin(api, cfg, pin, review):
    """Coordinator supplies a verified immutable artifact and its independent author."""
    try:
        policy = cfg['managed_ready']
        check(policy['exclusive'] is True and type(policy['until']) is int and api.time.time() < policy['until'])
        reference(policy['epoch'])
        artifact, author = review
        reference(author)
        check(author.casefold() != pin['owner'].casefold())
        scope = _digest([policy['board'], policy['epoch'], policy['review_template'], pin['digest']])
        issued = dict(pin, review=dict(author=author, artifact=artifact, scope=scope))
        claim = _claim(policy, issued)
        plan = Plan(dict(policy=dict(limits=policy['limits']), now=0, steps=[dict(key=pin['task'])],
                         portfolio=dict(complete=True, as_of=0, active={}, claims={pin['task']: claim})), set())
        check(plan.reserve(claim) is None)
        return issued
    except INVALID as exc:
        raise ValueError('Review requires current authority, independent author and valid read-only template') from exc


def verify_pin(api, cfg, pin):
    try:
        expected = api.fingerprint(cfg, pin['board'], pin['task'])
        if 'review' in pin:
            expected = review_pin(api, cfg, expected, (pin['review']['artifact'], pin['review']['author']))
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


def inventory(api, cfg, root, jobs, candidate=None):
    policy = cfg['managed_ready']
    check(policy['exclusive'] is True and type(policy['until']) is int)
    check(api.time.time() < policy['until'])
    reference(policy['epoch'])
    board = policy['board']
    spec = cfg['boards'][board]
    check(spec['release'] is True)
    _verify_occupancy(api, cfg['boards'], jobs)
    ledger = api.read(root / JOURNAL)
    active, owners = {}, Counter()
    for key, entry in ledger.items():
        pin = entry['pin']
        check(pin['board'] == board and key == pin['task'])
        status, owner = jobs.get((board, key), (None, None))
        if status is None:
            with closing(api.connect(spec)) as db:
                row = db.execute('SELECT status,assignee FROM tasks WHERE id=?', (key,)).fetchone()
                check(row == ('done', pin['owner']))
            continue
        check(status in ('running', 'ready') and owner == pin['owner'])
        check(entry['identity'] == _identity(api, spec, key))
        check(entry['scope'] == _digest([cfg['boards'], cfg['coordinator'], policy['epoch']]))
        claim = _claim(policy, pin)
        check(entry['permit'] == _digest(_permit(policy, pin)))
        active[key] = claim
        owners[owner] += 1
    for (scope, task), (status, owner) in jobs.items():
        if status in ('ready', 'running', 'review'):
            check(scope == board and task in active)
    proposals = {}
    if candidate:
        check(candidate['board'] == board and candidate['task'] not in ledger)
        check(mode(cfg) == 'parallel' or not owners[candidate['owner']])
        # The next scan must be able to validate the entire projected portfolio.
        check(len(active) < 256)  # resource_plan.Plan inventory bound, not an owner cap
        proposals[candidate['task']] = _claim(policy, candidate)
    plan = Plan(dict(policy=dict(limits=policy['limits']), now=0,
                     steps=[dict(key=k) for k in proposals],
                     portfolio=dict(complete=True, as_of=0, active=active, claims=proposals)), set())
    if candidate:
        check(plan.reserve(proposals[candidate['task']]) is None)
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
        ledger[pin['task']] = dict(pin=pin, identity=_identity(api, spec, pin['task']),
                                   scope=_digest([cfg['boards'], cfg['coordinator'], policy['epoch']]),
                                   permit=_digest(_permit(policy, pin)))
        verify_pin(api, cfg, pin)
        check(api.time.time() < policy['until'])
    except INVALID:
        return False
    path = root / JOURNAL
    existed = path.exists()
    api.save(path, ledger)
    if before_release is not None:
        # Still under the coordinator lock. No unblock has been attempted here.
        committed = False
        try:
            committed = before_release() is True
        finally:
            if not committed:
                if api.read(path) != ledger:
                    raise RuntimeError('Claim journal changed; reconcile before admission')
                del ledger[pin['task']]
                if existed or ledger:
                    api.save(path, ledger)
                else:
                    path.unlink()
                if api.read(path) != ledger:
                    raise RuntimeError('Could not verify claim withdrawal')
        return committed
    return True
