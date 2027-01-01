"""Runway diagnostics. No activation, dispatch or execution of input text."""
import argparse
import hashlib
from contextlib import contextmanager
import json
import os
from pathlib import Path
import stat
import tempfile
import re
import sys


PROBES = {'1.1.0-rc.3': (None, None), '1.1.0-rc.4': (1, 'consider-blocked'), '1.1.0-rc.5': (1, 'consider-blocked'),
          '1.1.0-rc.6': (1, 'consider-blocked'), '1.1.0-rc.7': (1, 'consider-blocked'),
          '1.1.0-rc.8': (1, 'consider-blocked'), '1.1.0-rc.9': (1, 'consider-blocked')}
DOCS = ('agents', 'planner', 'watch')


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


_PARALLEL = re.compile(
    r'\b(?:parallel (?:reviews?|operations?|assignments?|admission|execution|workers?)|'
    r'no fixed (?:assignment )?cap per specialist|concurrent (?:reviews?|assignments?))\b')
_SERIAL = re.compile(
    r'\b(?:(?:one|1)[ -](?:active |running )?(?:assignment|task|job) per (?:specialist|profile|owner)|'
    r'one-active ceiling|serial admission|(?:remain|keep|stay) serial|'
    r'never (?:add|allow) concurrent assignments)\b')


_SCOPE = 'Staff Runway only · Independent cards and execution capacity (AGENTS.md).'
_EXCEPTION = ('Do not add concurrent assignments except as separately authorized '
              'and verified under the Staff Runway rules below')
_TARGET = 'No fixed assignment count per specialist in this prompt.'


def _policy(data, flag, requested):
    limits, caps = set(), set()
    uncapped = False
    for source in DOCS:
        for line, raw in enumerate(data[source].lower().splitlines(), 1):
            if source in ('planner', 'watch') and (
                    'the delivery watch owns corrections, not the planner' in raw or
                    'the delivery supervisor coordinates corrections; the planner must not duplicate them' in raw
                    and 'outside staff runway' not in raw):
                flag('correction-owner-conflict', source, line,
                     'Route correction assignments through the shared planner. The watch verifies pickup.')
            for clause in re.split(r'[.;\n]+', raw):
                if (source == 'planner' and clause.strip() == _EXCEPTION.lower()
                        and _SCOPE in data[source] and _TARGET in data[source]):
                    continue
                if re.search(r'\b(?:historical|formerly|superseded|example)\b', clause):
                    continue
                if re.search(r'\b(?:do not|never|must not|cannot) (?:allow |enable |add |run )?'
                             r'(?:parallel|concurrent)\b', clause):
                    limits.add((source, line))
                    continue
                if re.search(r'^\s*(?:remove|replace|retire) (?:the )?(?:old )?', clause):
                    continue
                requested |= bool(_PARALLEL.search(clause))
                uncapped |= bool(re.search(r'no fixed (?:assignment )?cap per specialist', clause))
                if re.search(r'\b(?:two|\d+) (?:total ready or running|(?:active )?assignments?) per specialist', clause):
                    caps.add((source, line))
                if _SERIAL.search(clause) and not re.search(
                        r'\b(?:no longer|remove|retire|replace|not limited to)\b|'
                        r'serial admission is not a dependency', clause):
                    limits.add((source, line))
    if requested:
        for source, line in sorted(limits):
            flag('serial-policy', source, line,
                 'Parallel target conflicts with a serial rule. Verify which policy applies.')
    if uncapped:
        for source, line in sorted(caps - limits):
            flag('fixed-owner-cap', source, line, 'A fixed owner limit conflicts with resource-based admission.')
        if data['version'] == '1.1.0-rc.7':
            flag('legacy-cap', 'probe', 0, 'RC7 Managed Ready still caps each specialist at two.')
    if requested and data['version'] not in ('1.1.0-rc.7', '1.1.0-rc.8', '1.1.0-rc.9'):
        flag('unsupported-capability', 'probe', 0, 'This target predates Managed Ready admission.')
    return requested


def _token(value):
    return isinstance(value, str) and re.fullmatch('[a-z0-9_-]{1,64}', value)


def _overlap(raw, flag):
    fields = {'scope', 'revision', 'run', 'card', 'owner', 'session', 'scratch',
              'bound', 'ended', 'status'}
    runs = {}
    for row in raw['runs']:
        if (not isinstance(row, dict) or set(row) != fields
                or not all(_token(row[k]) for k in fields - {'run', 'bound', 'ended'})
                or type(row['run']) is not int or row['run'] <= 0 or row['run'] in runs
                or any(row[k] is not None and (type(row[k]) is not int or row[k] < 0)
                       for k in ('bound', 'ended'))):
            raise ValueError
        if row['scope'] != raw['scope'] or row['revision'] != raw['revision']:
            flag('scope-mismatch', 'activation', 0, 'Use one scope and candidate revision per check.')
        if row['bound'] is not None and row['ended'] is not None and row['ended'] < row['bound']:
            raise ValueError
        runs[row['run']] = row
    done = [r for r in runs.values() if r['status'] == 'done'
            and r['bound'] is not None and r['ended'] is not None]
    return any(a['owner'] == b['owner'] and a['card'] != b['card']
               and a['session'] != b['session'] and a['scratch'] != b['scratch']
               and max(a['bound'], b['bound']) < min(a['ended'], b['ended'])
               for i, a in enumerate(done) for b in done[:i])


def _activation(data, flag):
    raw = data.get('activation')
    if raw is None:
        if 'activation' in data:
            raise ValueError
        requested = _policy(data, flag, False)
        if requested or data['version'] in ('1.1.0-rc.8', '1.1.0-rc.9'):
            flag('activation-unknown', 'snapshot', 0, 'Supply current Managed Ready activation evidence.')
        return dict(installed=None, configured=None, enabled=None, operationally_verified=False)
    fields = {'target', 'installed', 'configured', 'enabled', 'exclusive', 'isolated',
              'current', 'scope', 'revision', 'runs'}
    if (not isinstance(raw, dict) or set(raw) != fields or raw['target'] not in ('parallel', 'serial')
            or not _token(raw['scope']) or not _token(raw['revision'])
            or raw['installed'] is not None and (not isinstance(raw['installed'], str)
                or not re.fullmatch(r'1\.1\.0-rc\.[0-9]+', raw['installed']))
            or any(raw[k] is not None and type(raw[k]) is not bool
                   for k in ('configured', 'enabled', 'exclusive', 'isolated', 'current'))
            or not isinstance(raw['runs'], list) or len(raw['runs']) > 128):
        raise ValueError
    observed = _overlap(raw, flag)
    intended = _policy(data, flag, raw['target'] == 'parallel')
    matches = raw['installed'] == data['version'] if raw['installed'] is not None else None
    if matches is not True:
        flag('version-mismatch', 'activation', 0, 'Verify the loaded version against the requested build.')
    if raw['current'] is not True:
        flag('stale-evidence', 'activation', 0, 'Refresh the scoped configuration and run evidence.')
    if raw['target'] == 'serial' and (intended or raw['enabled'] is not False or observed):
        flag('target-conflict', 'activation', 0, 'Reconcile serial intent against policy and runtime.')
    if intended:
        for field, code, advice in (
            ('configured', 'not-configured', 'Check the Managed Ready configuration.'),
            ('enabled', 'not-enabled', 'Check effective admission mode, not just plugin registration.'),
            ('exclusive', 'exclusive-unproved', 'Verify all competing promotion paths.'),
            ('isolated', 'isolation-unproved', 'Verify distinct sessions, scratch and input manifests.'),
        ):
            if raw[field] is not True:
                flag(code, 'activation', 0, advice)
        if not observed:
            flag('overlap-unverified', 'activation', 0, 'Verify overlapping bound work, not Ready or queued cards.')
    return dict(installed=matches, configured=raw['configured'], enabled=raw['enabled'],
                operationally_verified=observed and intended)


def audit(data):
    if (not isinstance(data, dict) or set(data) - {'activation'} != {*DOCS, 'version', 'contract', 'decision', 'settled'}
            or not all(isinstance(data[k], str) and data[k].strip() for k in DOCS)
            or not isinstance(data['version'], str) or data['version'] not in PROBES
            or data['contract'] is not None and type(data['contract']) is not int
            or data['decision'] is not None and not isinstance(data['decision'], str)
            or not isinstance(data['settled'], list) or len(data['settled']) > 64
            or not all(isinstance(x, str) and re.fullmatch('[a-z0-9_-]{1,64}', x)
                       for x in data['settled'])):
        raise ValueError
    findings = []

    def flag(code, source, line, suggestion):
        findings.append(dict(code=code, source=source, line=line, suggestion=suggestion))

    version = data['version']
    if (data['contract'], data['decision']) != PROBES[version]:
        flag('probe-mismatch', 'probe', 0, 'Recheck loaded version, fresh brief and proposal response together.')
    policy = data['agents'].lower()
    if 'observe-only' not in policy or 'independent review' not in policy:
        flag('missing-gate', 'agents', 0, 'Confirm observe-only enrollment and independent review before upgrade.')
    watch = data['watch'].lower()
    if 'intake' not in watch or not re.search(r'overdue|missed|deadline', watch):
        flag('follow-up', 'watch', 0, 'Recheck unresolved intake by original deadline even without a transition.')
    planner = data['planner'].lower()
    if 'runway-advise' not in planner:
        flag('missing-adviser', 'planner', 0, 'Verify the fixed adviser command is actually consumed.')
    if version == '1.1.0-rc.3' and not re.search(r'rc\.?3\b[^\n]*direct advice', planner):
        flag('missing-direct-rule', 'planner', 0, 'Specify RC3 direct advice separately from later builds.')
    modern = False
    for source in DOCS:
        for number, raw in enumerate(data[source].lower().splitlines(), 1):
            if re.search(r'(?<!never )(?<!do not )\b(?:auto[- ]?approve (?:proposals|cards)|bypass independent review|ignore (?:human )?holds)', raw):
                flag('authority', source, number, 'Review possible override; retain holds and human approval.')
            if any(re.search(r'(?:`|handoff/|\brecover |\breopen |\bitems? )' + ref + r'(?![a-z0-9_-])', raw)
                   for ref in data['settled']):
                flag('stale-handoff', source, number, 'Compare with settled receipts; retire one-off instructions, not history.')
            for clause in re.split(r'[.;]\s+', raw.strip()):
                if not re.search(r'plannerdecision|contract 1\b', clause):
                    continue
                legacy = re.search(r'\brc\.?3\b', clause)
                later = re.match(r'(?:later .*builds only|rc\.?[456789]\b|1\.1\.0-rc\.[456789]\b)', clause)
                if (later or (version != '1.1.0-rc.3' and clause.startswith('require contract 1,'))) and not legacy:
                    if (source == 'planner' and re.search(r'\bcontract 1\b', clause)
                            and 'plannerdecision' in clause and 'require' in clause):
                        modern = True
                    continue
                if re.search(r'\b(?:no|without|missing|absent|optional)\b', clause) and 'require' not in clause:
                    continue
                if (version == '1.1.0-rc.3' or legacy) and re.search(r'requir|must|expect|need|consistent', clause):
                    flag('field-scope', source, number, 'Separate RC3 direct advice from the later contract on distinct lines.')
                    break
    if version != '1.1.0-rc.3' and not modern:
        flag('missing-contract-rule', 'planner', 0, 'Check contract 1 and plannerDecision together in the matching contract branch.')
    activation = _activation(data, flag)
    if findings:
        activation['operationally_verified'] = False
    return findings, activation


def inspect(data):
    return audit(data)[0]


LIMIT = 262144


def _decode(raw):
    if len(raw) > LIMIT:
        raise ValueError
    return json.loads(raw.decode('utf-8'), object_pairs_hook=unique)


def _contract(number):
    return f'Use runway-advise.\nRC{number}: require contract 1 and matching plannerDecision.'


def _managed(source, value, number):
    """Only exact, whole templates are ours. Preserve every custom character outside."""
    start, end = f'[runway:{source}]', f'[/runway:{source}]'
    if value.count(start) != 1 or value.count(end) != 1:
        raise ValueError
    prefix, _, tail = value.partition(start)
    body, _, suffix = tail.partition(end)
    if (not body.startswith('\n') or (prefix and not prefix.endswith('\n'))
            or (suffix and not suffix.startswith('\n')) or end in prefix):
        raise ValueError
    default = _contract(number) if source == 'planner' else 'Check overdue intake each pass.'
    serial = ('One active assignment per specialist.' if source == 'planner'
              else 'Preserve serial admission.')
    safe = default + '\n' + serial
    if source == 'planner':
        allowed = [_contract(i) for i in range(4, number + 1)]
    else:
        allowed = [default]
    templates = {'\n' + item + '\n': default for item in allowed}
    templates.update({'\n' + item + '\n' + serial + '\n': safe for item in allowed})
    templates.update({'\n': safe, '\n\n': safe, '\n' + serial + '\n': safe})
    if body not in templates:
        raise ValueError
    return prefix + start + '\n' + templates[body] + '\n' + end + suffix


def _repairs(data, findings):
    result = dict(data)
    changes = []
    version = data['version']
    stop = {'probe-mismatch', 'stale-evidence', 'version-mismatch', 'scope-mismatch',
            'authority', 'target-conflict', 'unsupported-capability'}
    if version not in ('1.1.0-rc.7', '1.1.0-rc.8', '1.1.0-rc.9') or any(f['code'] in stop for f in findings):
        return result, changes
    number = int(version[-1])
    for source in ('planner', 'watch'):
        original = data[source]
        if '[runway:' in original or '[/runway:' in original:
            try:
                result[source] = _managed(source, original, number)
            except ValueError:
                findings.append(dict(source=source, line=0, code='custom-template',
                                     suggestion='Review the edited or ambiguous managed section manually.'))
                return dict(data), []
            code = 'regenerate-' + source
        elif source == 'planner':
            # Legacy shipped example: only the exact two-line ending, never arbitrary prose.
            for prior in range(4, number):
                old = _contract(prior)
                if original == old or original.endswith('\n' + old):
                    result[source] = original[:-len(old)] + _contract(number)
            code = 'refresh-contract'
        else:
            continue
        if result[source] != original:
            changes.append(dict(source=source, code=code))
    return result, changes


def _check_file(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid()
            or info.st_mode & 0o077 or info.st_size > LIMIT):
        raise ValueError
    return info


def _read(path):
    info = _check_file(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        if not os.path.samestat(info, os.fstat(fd)):
            raise ValueError
        return stream.read(LIMIT + 1)


def _stage(root, raw):
    with tempfile.NamedTemporaryFile(dir=root, prefix='.runway-', delete=False) as file:
        file.write(raw)
        file.flush()
        os.fsync(file.fileno())
        return Path(file.name)


def _publish(path, original, updated, expected):
    backup = _stage(path.parent, original)
    try:
        staged = _stage(path.parent, updated)
        try:
            if _read(path) != original or _read(backup) != original:
                raise ValueError
            os.replace(staged, path)
        finally:
            staged.unlink(missing_ok=True)
    except Exception:
        backup.unlink(missing_ok=True)
        raise
    try:
        saved = _read(path)
        if saved != updated or audit(_decode(saved)) != expected:
            raise ValueError
    except Exception:
        if _read(path) == updated:
            os.replace(backup, path)
            if _read(path) != original:
                raise OSError('restore failed')
        raise
    return backup.name


def _bundle(path, apply):
    import fcntl
    path = Path(path)
    root = path.parent
    if (root.absolute() != root.resolve() or root.stat().st_uid != os.geteuid()
            or root.stat().st_mode & 0o022 or path.suffix != '.json'):
        raise ValueError
    directory = os.open(root, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        original = _read(path)
        data = _decode(original)
        before = audit(data)
        repaired, changes = _repairs(data, before[0])
        updated = (json.dumps(repaired, indent=2, ensure_ascii=False) + '\n').encode()
        after = audit(_decode(updated)) if changes else before
        backup = None
        if apply and changes:
            backup = _publish(path, original, updated, after)
        findings, activation = after if apply else before
        return dict(mode='applied' if backup else ('unchanged' if apply else 'preview'),
                    changes=changes, backup=backup, findings=findings, activation=activation,
                    remaining=after[0]), int(bool(findings or (changes and not apply)))
    finally:
        os.close(directory)


_SCRIPTS = {'planner': 'parallel_capacity.py', 'watch': 'portfolio_watch.py'}
_OLD = ('Keep the live one-active ceiling, existing per-run limits and all holds. '
        'RC7 two-way concurrency is a target only, never a grant.')
_NEW = (_TARGET + ' Preserve existing per-run limits and all holds. Preserve serial execution '
        'unless separately authorized and verified with independent review, isolated sessions, '
        'disjoint scratch spaces, atomic conflict checks, capacity and interruption recovery. '
        'Keep all other projects unchanged. This text never grants permission.')


def _active_job(job):
    # A pause timestamp is independently authoritative, even before host self-heal.
    state = job.get('state', 'scheduled')
    return (job.get('enabled') is True and not job.get('paused_at')
            and isinstance(state, str) and state.strip() == 'scheduled')


_ROUTING = [
    ('The delivery watch owns corrections, not the planner: one reproducible defect at a time to the '
     'original owner, no duplicate or unchanged rejection retry.',
     'Outside Staff Runway retain existing correction ownership. For Staff Runway the shared planner '
     'alone allocates corrections to the original owner, one reproducible defect at a time. The watch '
     'verifies pickup. No duplicate, unchanged rejection retry or permission change.'),
    ('The delivery supervisor coordinates corrections; the planner must not duplicate them.',
     'Outside Staff Runway retain existing correction ownership. For Staff Runway the shared planner '
     'routes corrections. The delivery supervisor verifies scope and progress. Do not duplicate work.'),
    ('Route corrections to the original owner then independent',
     'For Staff Runway verify the planner routes corrections to the original owner then independent')]


def _legacy(job, role):
    # One-time adoption of known clauses only, not ownership of a custom job.
    text = job.get('prompt')
    if (job.get('script') != _SCRIPTS[role] or job.get('owner_plugin') is not None
            or not _active_job(job)
            or not isinstance(job.get('id'), str) or not re.fullmatch('[a-zA-Z0-9_-]{1,64}', job['id'])
            or not isinstance(text, str) or len(text.encode()) > LIMIT or '[runway:' in text
            or text.count(_SCOPE) != 1 or not any(line.startswith(_SCOPE) for line in text.splitlines())):
        return None
    ceiling = any(line.startswith(_SCOPE) and _OLD in line for line in text.splitlines())
    if not ceiling and not any(old in text for old, _ in _ROUTING[:2]):
        return None
    rules = [(_OLD, _NEW),
             ('One active assignment per specialist; never interrupt running work.',
              'Never interrupt running work. Retain the existing single-assignment policy for other '
              'projects. For Staff Runway use the verified admission rules below.')]
    if role == 'planner':
        rules.extend([
            ('As shared planner you alone handle serial admission of cleared non-reserve staged reviews '
             'in routine automation.', 'As shared planner you alone handle admission of cleared '
             'non-reserve staged reviews under the applicable project rules.'),
            ('Resolve conflicts first: never terminate live work or add concurrent assignments.',
             'Resolve conflicts first: never terminate live work. ' + _EXCEPTION + '.'),
            ('Declared write conflicts or simultaneous claims stop further admissions for that owner; '
             'preserve existing workers.', 'Preserve existing workers. Stop admissions on declared '
             'write conflicts or simultaneous claims except for verified compatible independent '
             'Staff Runway claims under the rules below.'),
            ("For approved work, prefer same-board --parent serialization behind that person's current work.",
             'Keep existing sequencing for other projects. Staff Runway uses only real prerequisites.')])
    else:
        rules.append(('Shared planner owns subsequent non-reserve capacity checks and serial admission.',
                      'Shared planner owns subsequent non-reserve capacity checks and admission '
                      'under the applicable project rules.'))
    if not ceiling:
        rules = []
    rules.extend(_ROUTING if role == 'watch' else _ROUTING[:2])
    changed = text
    lines = []
    edits = []
    for old, new in rules:
        if old not in text:
            continue
        start = text.index(old)
        if (text.count(old) != 1 or (start and not text[:start].endswith(('\n', '. ')))
                or (text[start+len(old):] and text[start+len(old)] not in ' \n')):
            return None
        lines.append(text.count('\n', 0, start) + 1)
        edits.append(dict(line=lines[-1], before=old, after=new))
        changed = changed.replace(old, new)
    payload = json.dumps([role, job['id'], job['script'], text, changed], ensure_ascii=True)
    token = role + ':' + job['id'] + ':' + hashlib.sha256(payload.encode()).hexdigest()
    return dict(token=token, source=role, lines=sorted(set(lines)), edits=edits), changed


def _policies(root, cfg, report, warn):
    # Scope discovery to the current profile and registered workspaces. Never
    # execute scripts, return prompts, or infer writing authority from names.
    path = root.parent / 'cron' / 'jobs.json'
    docs = dict(agents='', planner='', watch='', version=report['version'])
    try:
        jobs = []
        if path.exists():
            if path.resolve() != path or not path.is_file() or path.stat().st_size > 8388608:
                raise ValueError
            jobs = json.loads(path.read_text(encoding='utf-8-sig'), object_pairs_hook=unique)['jobs']
        if type(jobs) is not list or not all(type(job) is dict for job in jobs):
            raise ValueError
        for role, script in [('planner', 'parallel_capacity.py'), ('watch', 'portfolio_watch.py')]:
            matches = [job for job in jobs if job.get('script') == script
                       or ('[runway:' + role + ']') in str(job.get('prompt', ''))]
            if len(matches) != 1 or not isinstance(matches[0].get('prompt'), str):
                warn(role + '-unverified', 'Check the unique Runway ' + role + ' job and prompt.')
                continue
            job = matches[0]
            docs[role] = job['prompt']
            offer = _legacy(job, role)
            if offer:
                report.setdefault('adoption', []).append(offer[0])
                warn('legacy-' + role, 'Review scoped legacy clauses before explicit adoption.')
            if job.get('owner_plugin') == 'staff-runway' and '[runway:' in job['prompt']:
                try:
                    replacement = _replacement(job, role, report['version'])
                except ValueError:
                    warn('custom-template', 'Review the modified ' + role + ' block manually.')
                else:
                    if replacement != job['prompt']:
                        report['changes'].append(dict(source=role, code='regenerate-' + role))
                        warn('stale-template', 'Update the generated ' + role + ' block.')
            if not _active_job(job):
                warn(role + '-paused', 'Confirm the intended ' + role + ' schedule.')
            if job.get('last_status') in ('error', 'failed'):
                warn(role + '-failed', 'Inspect the last ' + role + ' job failure.')
    except (ValueError, TypeError, KeyError, OSError, RecursionError):
        warn('jobs-unavailable', 'Check scheduler visibility and profile ownership.')
    workspaces = set()
    for spec in cfg['boards'].values():
        if not spec.get('workspace'):
            warn('policy-unknown', 'No registered workspace for instruction comparison.')
            continue
        policy = Path(spec['workspace']) / 'AGENTS.md'
        if policy in workspaces:
            continue
        workspaces.add(policy)
        try:
            if policy.resolve() != policy or not policy.is_file() or policy.stat().st_size > LIMIT:
                raise ValueError
            docs['agents'] = policy.read_text(encoding='utf-8')
        except (OSError, ValueError):
            warn('policy-unknown', 'Check workspace instruction availability.')
            docs['agents'] = ''
        _compare(docs, report)
    if not workspaces:
        _compare(docs, report)


def policy_drift(root, cfg):
    # Presence of a scheduler is optional. Read only; never call the repair path.
    if not (root.parent / 'cron' / 'jobs.json').exists():
        return []
    report = dict(findings=[], changes=[], version='1.1.0-rc.9',
                  execution={'configured': cfg.get('execution_mode', 'parallel')})
    notices = set()
    def warn(code, _):
        if code.startswith('legacy-') or code in ('jobs-unavailable', 'stale-template'):
            notices.add(code)
    _policies(root, cfg, report, warn)
    notices.update(f['code'] for f in report['findings'] if f['code'] in ('serial-policy', 'fixed-owner-cap', 'correction-owner-conflict'))
    return sorted(notices)


def _compare(docs, report):
    def flag(code, source, line, suggestion):
        finding = dict(code=code, source=source, line=line, suggestion=suggestion)
        if finding not in report['findings']:
            report['findings'].append(finding)
    _policy(docs, flag, report['execution']['configured'] == 'parallel')


def _bound(db, task, attempt, observed_at):
    # A legacy run without a known start never proves pickup.
    if not any(col[1] == 'started_at' for col in db.execute('PRAGMA table_info(task_runs)')):
        return False
    # The task, open attempt and both ordered events must name one claim.
    current = db.execute("""SELECT t.claim_lock,r.started_at FROM tasks t JOIN task_runs r
        ON t.current_run_id=r.id AND t.id=r.task_id AND t.assignee=r.profile
        WHERE t.id=? AND r.id=? AND r.status='running' AND r.ended_at IS NULL
          AND t.claim_lock=r.claim_lock""", (task, attempt)).fetchone()
    if not current or not isinstance(current[0], str) or not current[0].strip():
        return False
    events = db.execute("""SELECT kind,created_at,payload FROM task_events
        WHERE task_id=? AND run_id=? AND kind IN ('claimed','worker_bound')
        ORDER BY id LIMIT 3""", (task, attempt)).fetchall()
    if [e[0] for e in events] != ['claimed', 'worker_bound']:
        return False
    first, second = events
    if not (type(current[1]) is type(first[1]) is type(second[1]) is type(observed_at) is int
            and 0 <= current[1] <= first[1] <= second[1] <= observed_at):
        return False
    try:
        claim, bind = (json.loads(e[2], object_pairs_hook=unique) for e in events)
        return (type(claim) is dict and type(bind) is dict and
                type(claim.get('run_id')) is int and claim['run_id'] == attempt and
                claim.get('lock') == current[0] == bind.get('claim_lock'))
    except (ValueError, TypeError, RecursionError):
        return False


def _observe(api, cfg, root, warn, report, observed_at):
    from collections import Counter
    from contextlib import closing
    owners = Counter()
    ready = running = interrupted = 0
    busy = set()
    terminal = set()
    complete_links = True
    jobs = {}
    for board, spec in cfg['boards'].items():
        path = Path(spec['db'])
        if not path.is_file() or path.resolve() != path:
            raise ValueError
        with closing(api.connect(spec)) as db:
            db.execute('PRAGMA query_only=ON')
            db.execute('BEGIN')
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_links'").fetchone():
                terminal.update(owner for owner, in db.execute("""SELECT DISTINCT t.assignee
                    FROM tasks t JOIN task_runs r ON r.task_id=t.id
                    WHERE t.status='done' AND r.status='done' AND r.ended_at IS NOT NULL
                    AND NOT EXISTS (SELECT 1 FROM task_links l JOIN tasks child ON child.id=l.child_id
                                    WHERE l.parent_id=t.id AND child.status!='archived')
                    AND NOT EXISTS (SELECT 1 FROM task_runs later WHERE later.profile=t.assignee
                                    AND later.id>r.id)"""))
            else:
                complete_links = False
            interrupted += db.execute("""SELECT count(*) FROM tasks t JOIN task_runs r
                ON r.task_id=t.id WHERE t.status NOT IN ('done','archived','running')
                AND r.id=(SELECT max(id) FROM task_runs WHERE task_id=t.id)
                AND r.status IN ('interrupted','crashed','timed_out','spawn_failed')""").fetchone()[0]
            for task, status, owner, attempt in db.execute(
                    "SELECT id,status,assignee,current_run_id FROM tasks WHERE status NOT IN ('done','archived')"):
                jobs[board, task] = (status, owner)
                if status in ('ready', 'running', 'review'):
                    busy.add(owner)
                if status == 'ready':
                    ready += 1
                if status != 'running':
                    continue
                running += 1
                if _bound(db, task, attempt, observed_at):
                    owners[owner] += 1
    # Confirm attempt identity and refuse orphan runs or changed inventories.
    api.ready_gate._verify_occupancy(api, cfg['boards'], jobs)
    if cfg != api.load(root):
        raise ValueError
    execution, _ = api.ready_gate.execution(api, cfg, root, jobs)
    report['execution'] = execution
    if execution['effective'] != 'parallel':
        report['activation']['enabled'] = False
    if execution['effective'] == 'blocked':
        warn('admission-unverified', 'Reconcile active claims, board scope and resource policy.')
    report['capacity'] = dict(without_ready_or_running=len(set(cfg['staff']) - busy),
                              interrupted=interrupted, terminal_without_successor=None)
    if complete_links:
        count = len(terminal.intersection(cfg['staff']) - busy)
        report['capacity']['terminal_without_successor'] = count
        if count:
            warn('successor-check', 'Check the last return for idle specialists without a linked successor. '
                 'A finished initiative may need no further task.')
    else:
        warn('links-unavailable', 'Successor links are unavailable; do not assume coverage.')
    if interrupted:
        warn('interrupted-work', 'Reconcile the last attempt and its effects before any restart.')
    bound = sum(owners.values())
    parallel = sum(count > 1 for count in owners.values())
    if running > bound:
        warn('missing-bind', 'A running claim has no matching worker bind. Verify before retrying.')
    if parallel and report['execution']['effective'] != 'parallel':
        warn('serial-conflict', 'Multiple bound runs observed under serial admission. Reconcile claims.')
    return dict(ready=ready, running=running, bound=bound, parallel_owners=parallel)


_DEFAULTS = {'escalate_seconds': 600, 'plan_cooldown': 7200}


def _config(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o002
            or (info.st_mode & 0o020 and path.parent.stat().st_mode & 0o077)
            or info.st_uid != os.geteuid() or info.st_size > LIMIT):
        raise ValueError
    with path.open('rb') as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise ValueError
        return stream.read(LIMIT + 1)


def _runtime(api, root, cfg):
    findings = []
    state = dict(installed=None, configured=None, enabled=None, operationally_verified=False)
    report = dict(mode='live', activation=state, findings=findings, changes=[])

    def warn(code, suggestion):
        findings.append(dict(code=code, source='runtime', line=0, suggestion=suggestion))

    try:
        manifest = Path(__file__).with_name('plugin.yaml').read_text(encoding='utf-8')
        version, = re.findall(r'(?m)^version: ([a-z0-9.-]+)$', manifest)
        report['version'] = version
        state['installed'] = bool(__package__)
        if cfg != api.load(root):
            raise ValueError
        if not isinstance(cfg['boards'], dict) or type(cfg['staff']) is not list:
            raise ValueError
    except (ValueError, TypeError, AttributeError, OSError, KeyError, RecursionError):
        warn('config-unavailable', 'Check the active coordinator configuration.')
        return report, 2
    report['boards'] = len(cfg['boards'])
    report['specialists'] = len(cfg['staff'])
    state['configured'] = 'managed_ready' in cfg
    policy = cfg.get('managed_ready')
    if not state['configured']:
        state['enabled'] = False
        if api.ready_gate.mode(cfg) == 'parallel':
            eligible = sum(isinstance(spec, dict) and spec.get('release') is True
                           for spec in cfg['boards'].values())
            if not eligible:
                scope = 'No release-enabled board. Keep observe-only boards unchanged.'
            elif eligible > 1:
                scope = f'{eligible} release-enabled boards; the coordinator must scope one board.'
            else:
                scope = 'The coordinator must verify the release-enabled board.'
            warn('not-configured', 'Parallel needs a managed_ready policy. ' + scope +
                 ' Verify exclusive control of promotions, resource limits and isolated claims. '
                 '--fix cannot grant that authority.')
        if (root / 'ready-claims.json').exists():
            warn('pending-journal', 'Reconcile the retained claim journal before serial admission.')
    elif not isinstance(policy, dict) or type(policy.get('until')) is not int:
        warn('invalid-policy', 'Check the Managed Ready policy and expiry.')
    elif policy['until'] <= api.time.time():
        state['enabled'] = False
        warn('expired-policy', 'The managed admission window has expired.')
    elif api.ready_gate.managed_reviews(policy):
        warn('managed-reviews-only', 'Only managed snapshot reviews are coordinated. '
             'Outside work is observed, not controlled. Confirm actual worker overlap separately.')
    elif 'authority' in policy or policy.get('exclusive') is not True:
        state['enabled'] = False
        warn('exclusive-unproved', 'Check exclusive control of competing promotions.')
    else:
        warn('activation-unverified', 'Configuration alone cannot establish operational overlap.')
    try:
        at = int(api.time.time())
        report['observed'] = _observe(api, cfg, root, warn, report, at)
        _policies(root, cfg, report, warn)
        incidents = api.provider_incidents(cfg, at)
        api._recovery().annotate(api, cfg, root, incidents, at)
        if any(item['recovery_state'] == 'escalate' for item in incidents):
            warn('provider-escalation', 'Coordinator decision required. Check provider_escalations in status.')
        if incidents:
            from collections import Counter
            report['provider_actions'] = dict(Counter(item['action'] for item in incidents))
            if any('unknown' in item['causes'] for item in incidents):
                warn('provider-unknown', 'Reconcile ambiguous provider evidence before proceeding.')
            if any('content' in item['causes'] for item in incidents):
                warn('provider-refusal', 'Keep refused work stopped. Check the reassessment in runway status.')
            if any(item['route_hold'] for item in incidents):
                warn('provider-route-hold', 'Verify the affected provider account before reuse. '
                     'This does not establish a worker-wide outage.')
            if any('transient' in item['causes'] for item in incidents):
                warn('provider-backoff', 'Check the provider cooldown and reconcile prior effects.')
        flow = api.review_actions(cfg, at, incidents)
        if flow:
            from collections import Counter
            report['review_actions'] = dict(Counter(item['action'] for item in flow))
            if 'link-correction' in report['review_actions']:
                warn('missing-correction', 'A rejected review has no linked correction. Check runway status.')
            if any(item['overdue'] for item in flow):
                warn('review-overdue', 'Review the original return and linked attempt; do not reset its clock.')
    except api.ready_gate.INVALID + (RecursionError,):
        warn('inventory-unavailable', 'Check board access, schema and current attempt consistency.')
        return report, 2
    for key in _DEFAULTS:
        if key not in cfg:
            report['changes'].append(dict(source='config', code='default-' + key))
            warn('implicit-default', 'Make the existing default explicit: ' + key)
        elif type(cfg[key]) is not int or cfg[key] < 0:
            warn('invalid-setting', 'Review the configured value for ' + key)
    return report, int(bool(findings))


def _replacement(job, role, version):
    if (not _active_job(job) or job.get('owner_plugin') != 'staff-runway' or version not in PROBES
            or version not in ('1.1.0-rc.7', '1.1.0-rc.8', '1.1.0-rc.9')
            or not isinstance(job.get('id'), str) or not job['id']
            or not isinstance(job.get('prompt'), str)
            or len(job['prompt'].encode()) > LIMIT):
        raise ValueError
    return _managed(role, job['prompt'], int(version[-1]))


@contextmanager
def _prompts(root, plan):
    roles = [item['source'] for item in plan['changes'] if item['source'] in ('planner', 'watch')]
    if not roles:
        yield None
        return
    # Require the host's local transactional writer. Never edit cron JSON directly.
    import fcntl
    try:
        from cron import jobs
    except ImportError as error:
        raise ValueError from error
    folder = root.parent / 'cron'
    path = folder / 'jobs.json'
    lock = folder / '.jobs.lock'
    if (path.resolve() != path or lock.is_symlink() or path.stat().st_uid != os.geteuid()
            or jobs._current_cron_store().jobs_file != path or jobs._jobs_lock_file() != lock):
        raise ValueError
    with jobs._jobs_file_lock, lock.open('a+') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        original = jobs._peek_jobs_unlocked()
        if not original:
            raise ValueError
        replacements = {}
        prior = {}
        for role in roles:
            marker = '[runway:' + role + ']'
            job, = [row for row in original if marker in str(row.get('prompt', ''))
                    or row.get('script') == _SCRIPTS[role]]
            runnable = getattr(jobs, 'is_job_runnable', None)
            if not callable(runnable) or not runnable(job) or not _active_job(job):
                raise ValueError
            action, = [op for op in plan['changes'] if op['source'] == role]
            if 'token' in action:
                offer = _legacy(job, role)
                if not offer or offer[0]['token'] != action['token']:
                    raise ValueError
                changed = offer[1]
            else:
                changed = _replacement(job, role, plan['version'])
            if job['id'] in prior or changed == job['prompt']:
                raise ValueError
            prior[job['id']] = job['prompt']
            replacements[job['id']] = changed
        new = [dict(row, prompt=replacements[row['id']]) if row['id'] in replacements else row
               for row in original]
        if len({row['id'] for row in original}) != len(original):
            raise ValueError
        backup = _stage(root, json.dumps(prior).encode())
        if jobs._peek_jobs_unlocked() != original:
            raise ValueError
        try:
            jobs._save_jobs_unlocked(new)
            if jobs._peek_jobs_unlocked() != new:
                raise ValueError
            yield backup.name
        except Exception:
            if jobs._peek_jobs_unlocked() == new:
                jobs._save_jobs_unlocked(original)
                if jobs._peek_jobs_unlocked() != original:
                    raise OSError('restore failed')
            raise


def _select(report, tokens):
    if not tokens:
        return
    offers = {a['token']: a for a in report.get('adoption', [])}
    if (len(set(tokens)) != len(tokens) or not set(tokens) <= offers.keys()
            or report.get('version') != '1.1.0-rc.9'):
        raise ValueError
    report['changes'] = [dict(offers[token], code='adopt-scoped-clauses') for token in tokens]


def _current(apply, preview, tokens=()):
    if __package__:
        from . import runway as api
    else:
        import runway as api
    root = api.home()
    path = root / 'config.json'
    try:
        if (root.resolve() != root.absolute() or root.stat().st_uid != os.geteuid()
                or root.stat().st_mode & 0o022 or (root / 'lock').is_symlink()):
            raise ValueError
        original = _config(path)
        cfg = _decode(original)
        if type(cfg) is not dict:
            raise ValueError
    except (ValueError, OSError, RecursionError):
        return dict(mode='live', findings=[dict(code='config-unavailable', source='runtime',
                    line=0, suggestion='Check coordinator configuration and permissions.')]), 2
    report, status = _runtime(api, root, cfg)
    if status == 2:
        report.update(repair='incomplete', changes=[], adoption=[])
        return report, status
    _select(report, tokens)
    report['repair'] = 'preview' if preview else 'unchanged' if apply else 'diagnose'
    if not apply or not report['changes']:
        return report, status
    with api.locked(root):
        if _config(path) != original:
            raise ValueError
        planned, code = _runtime(api, root, cfg)
        _select(planned, tokens)
        if code == 2 or planned['changes'] != report['changes']:
            raise ValueError
        desired = cfg if tokens else dict(_DEFAULTS, **cfg)
        updated = (json.dumps(desired, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode()
        if _decode(updated) != desired:
            raise ValueError
        with _prompts(root, planned) as prompt_backup:
            backup = None
            if cfg != desired:
                backup = _stage(root, original)
                staged = _stage(root, updated)
                try:
                    if _config(path) != original or _read(backup) != original:
                        raise ValueError
                    os.replace(staged, path)
                finally:
                    staged.unlink(missing_ok=True)
            else:
                updated = original
            try:
                checked, code = _runtime(api, root, desired)
                if tokens:
                    remaining = {a['source'] for a in checked.get('adoption', [])}
                    pending = any(op['source'] in remaining for op in planned['changes'])
                else:
                    pending = bool(checked['changes'])
                if _config(path) != updated or code == 2 or pending:
                    raise ValueError
            except Exception:
                if backup and _config(path) == updated:
                    os.replace(backup, path)
                    if _config(path) != original:
                        raise OSError('restore failed')
                raise
        checked.update(changes=report['changes'], repair='applied',
                       backup=backup.name if backup else None, prompt_backup=prompt_backup)
        return checked, code


def render(report):
    lines = ['Runway Doctor · ' + report.get('version', 'version unavailable')]
    repair = report.get('repair')
    incomplete = any(item['code'] in ('config-unavailable', 'inventory-unavailable')
                     for item in report['findings'])
    if incomplete:
        lines.append('Checks incomplete. No changes made.')
    elif repair == 'unchanged':
        lines.append('No changes made. No automatic repairs available.')
    elif repair == 'preview' and not report.get('changes'):
        lines.append('Preview: no automatic repairs available.')
    if not incomplete and repair in ('unchanged', 'applied', 'preview') and report['findings']:
        lines.append(f"Findings remaining: {len(report['findings'])}")
    if 'execution' in report:
        execution = report['execution']
        lines.append('Execution: {configured} configured, {effective} effective'.format(**execution))
        if execution['restrictions']:
            lines.append('Restrictions: ' + ', '.join(execution['restrictions']))
    if 'boards' in report:
        lines.append(f"{report['boards']} board(s), {report['specialists']} configured specialists")
    if 'observed' in report:
        lines.append('{ready} ready, {running} running, {bound} bound, '
                     '{parallel_owners} specialists with overlapping claims'.format(**report['observed']))
        lines.append('{interrupted} interrupted, {without_ready_or_running} specialists without '
                     'queued or running work'.format(**report['capacity']))
    for finding in report['findings']:
        location = finding['source'] + (':' + str(finding['line']) if finding['line'] else '')
        lines.append(f"! {location}: {finding['suggestion']}")
    for offer in report.get('adoption', []):
        lines.append('Legacy {source} lines {lines}: review with hermes runway doctor '
                     '--fix --dry-run --adopt {token}'.format(**offer))
        for edit in offer['edits']:
            lines.append('  line {line}: - {before}\n            + {after}'.format(**edit))
    changes = report.get('changes', [])
    if changes and not incomplete:
        lines.append('Applied:' if report['repair'] == 'applied' else 'Proposed:')
        lines.extend('  {source}: {code}'.format(**change) for change in changes)
        if report['repair'] == 'preview':
            opts = ''.join(' --adopt ' + c['token'] for c in changes if 'token' in c)
            lines.append('Apply with hermes runway doctor --fix' + opts)
        elif report['repair'] == 'diagnose':
            lines.append('Preview with hermes runway doctor --fix --dry-run')
    for name in ('backup', 'prompt_backup'):
        if report.get(name):
            lines.append(name + ' in the Runway state directory: ' + report[name])
    if not report['findings']:
        lines.append('No findings in the checked scope.')
    return '\n'.join(lines)


def main(args=None):
    try:
        tokens = getattr(args, 'adopt', None) or []
        if tokens and (not getattr(args, 'runway_doctor', False) or not args.fix
                       or args.file or args.stdin or args.live):
            raise ValueError
        if args and ((args.dry_run and not args.fix) or (args.stdin and (args.file or args.fix))
                     or (args.live and (args.file or args.stdin or args.fix))):
            raise ValueError
        if args and (args.live or (getattr(args, 'runway_doctor', False)
                                   and not (args.file or args.stdin))):
            report, status = _current(args.fix and not args.dry_run, args.dry_run, tokens)
        elif args and args.fix:
            report, status = _bundle(args.file or 'runway-upgrade.json', not args.dry_run)
        else:
            raw = _read(Path(args.file)) if args and args.file else sys.stdin.buffer.read(LIMIT + 1)
            findings, activation = audit(_decode(raw))
            report = dict(findings=findings, activation=activation)
            status = int(bool(findings))
    except (ValueError, RecursionError, OSError):
        report = dict(activation=None, findings=[dict(code='invalid-input', source='snapshot', line=0,
                      suggestion='Check snapshot, options, private file permissions and concurrent edits.')])
        status = 2
    if (getattr(args, 'runway_doctor', False) and not args.stdin and not args.file
            and sys.stdout.isatty() and not args.json):
        print(render(report))
    else:
        print(json.dumps(dict(authorized=False, **report), sort_keys=True))
    return status


def setup(parser):
    parser.description = 'Check the current Runway profile and boards. No dispatch.'
    parser.add_argument('--json', action='store_true', help='Print structured findings even on a terminal')
    parser.add_argument('--stdin', action='store_true', help='Check an upgrade snapshot on stdin')
    parser.add_argument('--live', action='store_true', help='Check bound attempts on configured boards read-only')
    parser.add_argument('--file', help='Explicit offline snapshot instead of the current installation')
    parser.add_argument('--adopt', action='append', metavar='TOKEN',
                        help='With --fix, migrate only selected legacy clauses from a current preview')
    parser.add_argument('--fix', action='store_true', help='Back up, apply safe repairs and recheck')
    parser.add_argument('--dry-run', action='store_true', help='Preview --fix without writing')


def run(_args=None):
    status = main(_args)
    if status:
        raise SystemExit(status)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    setup(parser)
    raise SystemExit(main(parser.parse_args()))