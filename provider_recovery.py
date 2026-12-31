"""Scope a failed provider attempt without making calls or granting authority."""
from contextlib import closing
import hashlib
from itertools import groupby
import json
import re
import sqlite3


_SIGNALS = {
    'transient': r'\bhttp(?: error)? (?:429|502|503|504)\b|rate_limit_exceeded|provider timeout',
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
                for row in attempts:
                    observed = _causes(row['error'])
                    extra = _record(row['details']).get('provider_failures')
                    if type(extra) is list:
                        observed.extend(extra)
                    signals = [kind for kind in _SIGNALS if kind in observed]
                    if extra is not None and (not isinstance(extra, list) or not extra or any(
                            not isinstance(kind, str) or kind not in _SIGNALS for kind in extra)):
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
                item.update(action=action, next=_NEXT[action])
                items.append(item)
    return sorted(items, key=lambda item: (item['since'], item['key']))
