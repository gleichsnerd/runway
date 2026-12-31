"""Read-only incident reports plus bounded, separately authorized coordinator preflight."""
from contextlib import closing
import datetime
import subprocess
import hashlib
from itertools import groupby
import json
import re
import sqlite3


_SIGNALS = {
    'transient': r'\bhttp(?: error)? (?:429|502|503|504)\b|rate_limit_exceeded|provider timeout|servers are currently overloaded',
    'content': r'content (?:was )?flagged|content[_ -](?:policy|filter|refusal)|safety refusal',
    'authentication': r'invalid x-api-key|authentication_error|http 401\b',
    'billing': r'credit balance is too low|insufficient[_ ](?:credits|quota)|billing_error',
}


def _causes(error):
    if not isinstance(error, str):
        return []
    return [name for name, pattern in _SIGNALS.items() if re.search(pattern, error, re.I)]


_NEXT = {
    'verify-evidence': 'Verify ambiguous provider evidence and reconcile effects. Do not retry.',
    'await-disposition': 'Verify a scoped assessment result. Original attempt remains stopped.',
    'wait-backoff': 'Respect provider Retry-After and the local cooldown. Recheck without starting a worker.',
    'reconcile-effects': 'Verify termination, idempotency, absence of duplicate effects and fresh '
                         'authority before considering another attempt. No blind retries.',
    'reassess': 'Coordinator: stop the original attempt. Reuse or link one result-only reassessment '
                'under this key. Decide if the underlying goal has a distinct permitted solution. '
                'No retry, workaround or provider switch. Continue unrelated authorized work.',
    'verify-reassessment': 'Verify the linked assessment actually starts and returns. Do not duplicate it.',
    'verify-disposition': 'Obtain a current scoped assessment with a reason and evidence.',
    'review-alternative': 'Independently check the proposed method is permitted and in scope before '
                          'considering separate work. The refused task stays stopped.',
    'decision-needed': 'Record the constraint and route the specific unresolved decision to its owner.',
    'verify-route': 'Keep the affected route out of use pending verified provider recovery. '
                    'Do not change credentials or infer a worker-wide outage.',
}


def _record(raw):
    if not isinstance(raw, str) or len(raw) > 65536:
        return {}
    def unique(pairs):
        if len(pairs) != len(dict(pairs)):
            raise ValueError
        return dict(pairs)
    try:
        record = json.loads(raw, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        return {}
    return record if isinstance(record, dict) else {}


def _assessment(api, db, item, project, now):
    links = db.execute('SELECT id,status,project_id,assignee,created_by,current_run_id FROM tasks '
                       'WHERE idempotency_key=? LIMIT 2', (item['key'],)).fetchall()
    if not links:
        return 'reassess'
    task, state, scope, owner, creator, attempt = links[0]
    if (len(links) != 1 or task == item['task'] or creator != item['owner']
            or scope != project or not owner or state == 'archived'):
        return 'verify-disposition'
    item['linked'] = task
    if state != 'done':
        item['owner'] = owner
        if state == 'running' and api._doctor()._bound(db, task, attempt, now):
            return 'await-disposition'
        return 'verify-reassessment'
    latest = db.execute('SELECT status,profile,ended_at,summary FROM task_runs WHERE task_id=? '
                        'ORDER BY id DESC LIMIT 1', (task,)).fetchone()
    if (not latest or latest[0] != 'done' or latest[1] != owner or type(latest[2]) is not int
            or not item['since'] <= latest[2] <= now):
        return 'verify-disposition'
    result = _record(latest[3])
    ref = result.get('evidence')
    if (result.get('episode') != item['key'] or not isinstance(ref, str)
            or not re.fullmatch('[a-z0-9_-]{1,64}', ref)):
        return 'verify-disposition'
    if result.get('disposition') == 'alternative':
        return 'review-alternative'
    if result.get('disposition') == 'cannot-proceed':
        return 'decision-needed'
    return 'verify-disposition'


def incidents(api, cfg, now):
    items = []
    for board, spec in cfg['boards'].items():
        with closing(api.connect(spec)) as db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN')
            cols = {row['name'] for row in db.execute('PRAGMA table_info(task_runs)')}
            if not {'id', 'task_id', 'status', 'ended_at', 'profile', 'error'} <= cols:
                continue
            metadata = 'r.metadata' if 'metadata' in cols else 'NULL'
            rows = db.execute(f"""SELECT t.id AS card, r.id AS run, r.profile, r.ended_at, r.error,
                       {metadata} AS details
                FROM tasks t JOIN task_runs r ON r.task_id=t.id
                WHERE t.project_id=? AND t.created_by=? AND t.status='blocked'
                  AND r.id > COALESCE((SELECT max(id) FROM task_runs
                                       WHERE task_id=t.id AND status='done'),0)
                ORDER BY t.id,r.id""", (spec['project'], cfg['coordinator']))
            for card, attempts in groupby(rows, key=lambda row: row['card']):
                failures = []
                not_before = 0
                for row in attempts:
                    observed = _causes(row['error'])
                    meta = _record(row['details'])
                    malformed = (not meta and row['details'] is not None and
                                 (not isinstance(row['details'], str) or
                                  row['details'].strip() not in ('{}', 'null')))
                    observed.extend(_causes(meta.get('worker_output')))
                    delay = meta.get('retry_after', 0)
                    if type(delay) is int and delay >= 0 and type(row['ended_at']) is int:
                        not_before = max(not_before, row['ended_at'] + delay)
                    for field in ('primary_failure', 'fallback_failure'):
                        if field in meta:
                            observed.append(meta[field])
                    extra = meta.get('provider_failures')
                    if type(extra) is list:
                        observed.extend(extra)
                    signals = [kind for kind in _SIGNALS if kind in observed]
                    if extra is not None and (not isinstance(extra, list) or not extra or any(
                            not isinstance(kind, str) or kind not in _SIGNALS for kind in extra)):
                        signals.append('unknown')
                    if signals and (malformed or type(delay) is not int or delay < 0 or any(
                            not isinstance(v, str) or v not in _SIGNALS for v in observed)):
                        if 'unknown' not in signals:
                            signals.append('unknown')
                    if signals and type(row['ended_at']) is int and row['ended_at'] >= 0:
                        failures.append((row['run'], row['ended_at'], signals))
                if not failures:
                    continue
                causes = [kind for kind in (*_SIGNALS, 'unknown') if any(kind in f[2] for f in failures)]
                run = next((item[0] for item in failures if 'content' in item[2]), failures[0][0])
                identity = [board, spec['project'], card, run]
                key = 'reassess-' + hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:32]
                since = failures[0][1]
                item = dict(board=board, task=card, run=run, key=key,
                            since=since, overdue=now >= since + 600, causes=causes,
                            route_hold=bool({'billing', 'authentication'}.intersection(causes)),
                            owner=cfg['coordinator'], authorized=False)
                item.update(attempts=[dict(run=attempt, ended=end, causes=signals)
                                      for attempt, end, signals in failures[-16:]],
                            attempt_count=len(failures), retry_authorized=False, fallback_authorized=False)
                if 'content' in causes:
                    action = _assessment(api, db, item, spec['project'], now)
                elif 'unknown' in causes:
                    action = 'verify-evidence'
                elif item['route_hold']:
                    action = 'verify-route'
                elif len(failures) >= 3:
                    action = 'decision-needed'
                else:
                    item['recheck_at'] = failures[-1][1] + 60 * len(failures)
                    action = 'wait-backoff' if now < item['recheck_at'] else 'reconcile-effects'
                exhausted = db.execute('SELECT 1 FROM task_events WHERE task_id=? AND (run_id IS NULL OR run_id>=?) '
                                       "AND kind='gave_up' LIMIT 1", (card, failures[0][0])).fetchone()
                item.update(action=action, next=_NEXT[action], exhausted=bool(exhausted),
                            profile=row['profile'], latest_run=row['run'], not_before=not_before)
                items.append(item)
    return sorted(items, key=lambda item: (item['since'], item['key']))

JOURNAL = 'provider-checks.json'


def _route(cfg, item, now):
    profile = item['profile']
    routes = cfg.get('provider_checks')
    if (not isinstance(routes, dict) or profile not in cfg['staff'] or not isinstance(profile, str)
            or not re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}', profile)):
        return None
    route = routes.get(profile)
    if (not isinstance(route, dict) or type(route.get('until')) is not int or now >= route['until']
            or route.get('primary') not in ('openai-codex', 'anthropic', 'openrouter')):
        return None
    return route['primary']


def _probe(api, cfg, item, provider):
    """Fixed profile usage query. Never submit task content or call the fallback."""
    try:
        cli = api.trusted_cli(cfg)
        proc = subprocess.run([cli, '-p', item['profile'], 'usage', '--provider', provider, '--json'],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              text=True, timeout=15, check=True)
        result = _record(proc.stdout)
        fetched = datetime.datetime.fromisoformat(result['fetched_at'].replace('Z', '+00:00'))
        windows = result['windows']
        valid = bool(result['provider'] == provider and not result['unavailable_reason']
                    and fetched.tzinfo and 0 <= api.time.time() - fetched.timestamp() < 90
                    and isinstance(windows, list) and windows and all(
                        type(w['used_percent']) in (float, int) and 0 <= w['used_percent'] < 100
                        for w in windows))
        return fetched.timestamp() if valid else False
    except (KeyError, ValueError, TypeError, AttributeError, OSError, OverflowError, subprocess.SubprocessError):
        return False


def _fresh(record, now):
    sample = record.get('sample_at')
    return (record.get('available') is True and type(sample) in (int, float)
            and type(record.get('at')) is int and 0 <= now - record['at'] < 90
            and 0 <= now - sample < 90)


def _state(cfg, item, record, now):
    primary = _route(cfg, item, now)
    attempts = record.get('checks', 0)
    if 'content' in item['causes']:
        return 'reassess', 'refused'
    if 'unknown' in item['causes'] or item['latest_run'] != item['attempts'][-1]['run']:
        return 'escalate', 'ambiguous-evidence'
    if item['exhausted'] and (not primary or attempts or item['overdue']):
        return 'escalate', 'attempt-exhausted'
    if not primary:
        return 'escalate', 'no-authorized-primary-route'
    if record and (record['primary'] != primary or record['profile'] != item['profile']):
        return 'escalate', 'route-changed'
    if record.get('checking'):
        return 'escalate', 'interrupted-probe'
    if record.get('intent'):
        return 'escalate', 'reconcile-pickup'
    if attempts and 'transient' not in item['causes']:
        return 'escalate', 'verify-account'
    if item['overdue']:
        return 'escalate', 'deadline'
    if _fresh(record, now) and record['run'] == item['latest_run']:
        return 'reconcile', 'check-effects-and-authority'
    if attempts >= 3:
        return 'escalate', 'check-budget'
    if now < max(item['not_before'], item['attempts'][-1]['ended'] + 60, record.get('next', 0)):
        return 'waiting', 'cooldown'
    return 'due', 'check-primary'


def annotate(api, cfg, root, items, now):
    if not items:
        return
    journal = api.read(root / JOURNAL)
    for item in items:
        record = journal.get(item['key'], {})
        state, reason = _state(cfg, item, record, now)
        item.update(recovery_state=state, reason=reason, checks=record.get('checks', 0),
                    primary_check=('available' if _fresh(record, now) else
                                   'unavailable' if record.get('checks') else 'not-checked'))
        if reason == 'reconcile-pickup':
            item['successor'] = record['intent']
            spec = cfg['boards'][item['board']]
            with closing(api.connect(spec)) as db:
                linked = db.execute('SELECT status, current_run_id FROM tasks WHERE id=? AND '
                                    'project_id=? AND assignee=? AND created_by=?',
                                    (record['intent'], spec['project'], record['profile'],
                                     cfg['coordinator'])).fetchone()
                if linked and linked[0] in ('ready', 'running'):
                    if linked[0] == 'running' and api._doctor()._bound(db, record['intent'], linked[1], now):
                        item.update(recovery_state='started', reason='verify-return')
                    elif item['overdue']:
                        item.update(reason='pickup-overdue')
                    else:
                        item.update(recovery_state='await-pickup', reason='verify-bind')
                elif linked and linked[0] == 'done':
                    item.update(recovery_state='verify-result', reason='independent-verdict-required')
        if state == 'waiting':
            item['recheck_at'] = max(item['not_before'], record.get('next', 0), item['attempts'][-1]['ended'] + 60)


def advance(api, cfg, root, now):
    """Under the coordinator lock. Charge at most one probe per existing cycle."""
    items = incidents(api, cfg, now)
    path = root / JOURNAL
    journal = api.read(path)
    for item in items:
        key = item['key']
        old = journal.get(key, {})
        state, _ = _state(cfg, item, old, now)
        if state != 'due' or api.load(root) != cfg:
            continue
        primary = _route(cfg, item, now)
        count = old.get('checks', 0) + 1
        record = dict(primary=primary, profile=item['profile'], run=item['latest_run'],
                      checks=count, at=now, checking=True, next=now + 60 * 2 ** count)
        journal[key] = record
        api.save(path, journal)
        available = _probe(api, cfg, item, primary)
        valid = type(available) in (int, float)
        record.update(checking=False, available=valid, sample_at=available if valid else None)
        api.save(path, journal)
        return

def authorization(api, cfg, root, pin, source, now):
    """Pin the failed attempt and its history, not a permission from its text."""
    board, owner = pin['board'], pin['owner']
    task, run = source
    if (not re.fullmatch('t_[a-f0-9]{8,64}', task) or not re.fullmatch('[1-9][0-9]{0,17}', run)
            or task == pin['task'] or cfg['boards'][board].get('release') is not True):
        raise ValueError('Invalid recovery source')
    item, = [i for i in incidents(api, cfg, now) if i['board'] == board and i['task'] == task]
    key = item['key']
    route = _route(cfg, item, now)
    if (not route or item['profile'] != owner or item['latest_run'] != int(run)
            or cfg['provider_checks'][owner].get('primary_only') is not True
            or item['attempt_count'] != 1 or item['attempts'][0]['ended'] > now
            or item['overdue'] or item['exhausted'] or 'transient' not in item['causes']
            or 'content' in item['causes'] or 'unknown' in item['causes']
            or api.read(root / JOURNAL).get(key, {}).get('intent')):
        raise ValueError('Unverified, exhausted or protected recovery')
    spec = cfg['boards'][board]
    with closing(api.connect(spec)) as db:
        db.execute('BEGIN')
        row = db.execute('SELECT status,assignee,current_run_id,project_id,created_by FROM tasks '
                         'WHERE id=?', (task,)).fetchone()
        failed = db.execute('SELECT status,ended_at,error,metadata FROM task_runs WHERE id=? '
                            'AND task_id=?', (int(run), task)).fetchone()
        if (row != ('blocked', owner, None, spec['project'], cfg['coordinator']) or not failed
                or failed[0] not in ('crashed', 'spawn_failed') or failed[1] != item['since']
                or db.execute('SELECT 1 FROM task_runs WHERE task_id=? AND ended_at IS NULL',
                              (task,)).fetchone()):
            raise ValueError('Not a terminated worker')
        history = db.execute('SELECT id,kind,run_id FROM task_events WHERE task_id=? ORDER BY id',
                             (task,)).fetchall()
        if not history or history[-1][1:] != (failed[0], int(run)):
            raise ValueError('New event or uncertain history')
        if item['route_hold']:
            meta = _record(failed[3])
            if (meta.get('primary_provider') != route or meta.get('primary_failure') != 'transient'
                    or meta.get('fallback_failure') not in ('authentication', 'billing')):
                raise ValueError('Unverified primary failure')
        digest = api.ready_gate._digest([spec, cfg['provider_checks'][owner], pin, history, failed])
    return dict(key=key, source=[task, run], digest=digest)


def eligible(api, cfg, root, pin, permit, now, charge=False):
    if authorization(api, cfg, root, pin, permit['source'], now) != permit:
        raise ValueError('Recovery target changed')
    path = root / JOURNAL
    journal = api.read(path)
    record = journal.get(permit['key'], {})
    if record.get('available') is not True or type(record.get('at')) is not int:
        return False
    if (record['run'] != int(permit['source'][1]) or record['profile'] != pin['owner']
            or record['primary'] != cfg['provider_checks'][pin['owner']]['primary']
            or not _fresh(record, api.time.time() if charge else now) or record.get('checking')):
        return False
    if charge:
        # Serial admission must also reconcile the run side of observe-only boards.
        try:
            jobs, edges, missing = api.snapshot(cfg)
            api.ready_gate._verify_occupancy(api, cfg['boards'], jobs)
            if missing or edges.get((pin['board'], pin['task'])) or cfg != api.load(root):
                return False
            if 'managed_ready' not in cfg and any(
                    status in ('running', 'ready', 'review') and owner == pin['owner']
                    for status, owner in jobs.values()):
                return False
        except api.ready_gate.INVALID:
            return False
        if not _fresh(record, api.time.time()):
            return False
        record['intent'] = pin['task']
        api.save(path, journal)
    return True
