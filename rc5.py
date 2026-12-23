"""Offline advice. One UTF-8 JSON object on stdin, 64 KiB maximum.

Identity is this module's source file sampled at import, not an attestation
of a loader, cached bytecode or any other module. No caller-selected paths.
"""
from graphlib import TopologicalSorter
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
import unicodedata


def _identity():
    try:
        return sha256(Path(__file__).read_bytes()).digest()
    except (OSError, NameError, ValueError):
        return None


_LOADED = _identity()


class _Stop(ValueError):
    """Only constant reason codes may cross the output boundary."""


def _require(ok, reason='invalid'):
    if not ok:
        raise _Stop(reason)


def _fields(row, names, reason='invalid'):
    _require(type(row) is dict and row.keys() == set(names.split()), reason)


def _ref(value):
    return type(value) is str and re.fullmatch('[a-zA-Z0-9_-]{1,64}', value)


_REFUSED = {'Cc', 'Cf', 'Cs', 'Co', 'Zl', 'Zp'}


def _char(c):
    """Shared page/server rule. Unassigned (Cn) passes: browsers may know newer Unicode."""
    point, kind = ord(c), unicodedata.category(c)
    if kind in _REFUSED or (kind == 'Zs' and c != ' '):
        return False
    return not (0xFDD0 <= point <= 0xFDEF or point & 0xFFFE == 0xFFFE)


def _text(value):
    return (type(value) is str and 1 <= len(value) <= 256 and value.strip(' ') != ''
            and all(map(_char, value)))


def _complete(request):
    _fields(request, 'op graph target')
    graph, target = request['graph'], request['target']
    _require(type(graph) is dict and len(graph) <= 128 and target in graph)
    order = TopologicalSorter()
    for key, row in graph.items():
        _fields(row, 'parents done held')
        _require(_ref(key) and type(row['done']) is bool and type(row['held']) is bool)
        parents = row['parents']
        _require(type(parents) is list and len(parents) == len(set(parents)))
        _require(all(p in graph for p in parents))
        order.add(key, *parents)
    order.prepare()  # Reject cycles even outside the target's component.
    new, held, outstanding = [], [], {}
    if not graph[target]['done']:
        for key in sorted(graph):
            row = graph[key]
            if row['done'] or target not in row['parents']:
                continue
            pending = [p for p in row['parents'] if p != target and not graph[p]['done']]
            if row['held']:
                held.append(key)
            if pending:
                outstanding[key] = sorted(pending)
            if not pending and not row['held']:
                new.append(key)
    return dict(new=new, held=held, outstanding=outstanding)


def _compare(request):
    _fields(request, 'op left right')
    left, right = request['left'], request['right']
    keys = {'newest first': 'date', 'descending date': 'date', 'descending price': 'price'}
    for row in (left, right):
        _fields(row, 'project board text')
        _require(_ref(row['project']) and _ref(row['board']) and _text(row['text']))
    if any(left[k] != right[k] for k in ('project', 'board')):
        return {'status': 'different_scope'}
    a, b = (keys.get(' '.join(row['text'].lower().split())) for row in (left, right))
    if not a or not b:
        return {'status': 'unknown'}
    return {'status': 'match' if a == b else 'distinct'}


def _decisions(request):
    _fields(request, 'op before after')
    before, after = request['before'], request['after']
    categories = {'protected', 'prerequisite', 'hold', 'capacity', 'scope', 'review'}
    for row in (before, after):
        _fields(row, 'project board item reasons')
        _require(all(_ref(row[k]) and row[k] == before[k] for k in ('project', 'board', 'item')))
        reasons = row['reasons']
        _require(type(reasons) is list and len(reasons) == len(set(reasons)) and set(reasons) <= categories)
    old, new = set(before['reasons']), set(after['reasons'])
    return dict(added=sorted(new - old), removed=sorted(old - new))


def _time(value):
    return type(value) is int and 0 <= value < 2**63


def _hash(value):
    return type(value) is str and re.fullmatch('[0-9a-f]{64}', value)


def _advice(stage, owner, action, evidence, blocker=None):
    return dict(stage=stage, owner=owner, action=action, blocker=blocker, evidence=evidence)


def _digest(row):
    raw = json.dumps(row, sort_keys=True, separators=(',', ':')).encode('ascii')
    return sha256(raw).hexdigest()


def _selection(data):
    _fields(data, 'op record now continuous criteria grant gates capacity build checks review current verdict routed',
            'snapshot')
    record, now = data['record'], data['now']
    _fields(record, 'project board source item opened need acceptance', 'record')
    _require(_time(now) and _time(record['opened']) and record['opened'] <= now, 'clock')
    for key in ('project', 'board', 'source', 'item'):
        _require(_ref(record[key]) and record[key] == record[key].lower(), 'record')
    # Exactly '' means not yet refined; any other non-text acceptance is invalid.
    _require(_text(record['need']) and (record['acceptance'] == '' or _text(record['acceptance'])), 'record')
    gates = data['gates']
    _fields(gates, 'at hold promotion enrolled prerequisites unchanged', 'gates')
    _require(gates['hold'] is False, 'hold')
    _require(_time(gates['at']) and gates['at'] >= record['opened']
             and 0 <= now - gates['at'] < 360, 'gates')
    _require(data['continuous'] is True, 'history')
    for key in ('promotion', 'enrolled', 'prerequisites', 'unchanged'):
        _require(gates[key] is True, key)
    return _digest(record)


def _authority(data, selected):
    grant, record = data['grant'], data['record']
    _fields(grant, 'project board record criteria build review approved', 'grant')
    _require(grant['approved'] is True, 'grant')
    _require(grant['record'] == selected and grant['project'] == record['project']
             and grant['board'] == record['board'], 'scope')
    _require(_hash(data['criteria']) and grant['criteria'] == data['criteria'], 'criteria')
    for pin in (grant['build'], grant['review']):
        _fields(pin, 'board task owner attempt', 'assignment')
        _require(pin['board'] == record['board'] and all(_ref(v) and v == v.lower()
                                                       for v in pin.values()), 'assignment')
    _require(grant['review']['owner'] not in (grant['build']['owner'], 'coordinator', 'refiner'), 'independence')
    _require(grant['review']['attempt'] != grant['build']['attempt'], 'attempt')


def _capacity(row, owner, earliest, now):
    _fields(row, 'owner at complete active', 'capacity')
    _require(row['owner'] == owner and row['complete'] is True
             and type(row['active']) is int and row['active'] == 0, 'capacity')
    _require(_time(row['at']) and earliest <= row['at'] <= now, 'capacity')
    return row['at']


def _handoff(data, phase, earliest, evidence):
    """One immutable timeline per phase. Return waiting advice or a proven start."""
    pin, row, now = data['grant'][phase], data[phase], data['now']
    owner = pin['owner']
    evidence.update(phase=phase, specialist=owner, attempt=pin['attempt'])
    if row is None:
        _capacity(data['capacity'], owner, max(earliest, now - 359), now)
        stage = 'refined' if phase == 'build' else 'checked'
        return _advice(stage, 'coordinator', 'check_eligibility', evidence)

    fields = 'original eligible offered released bind escalated'
    if phase == 'review':
        fields += ' files'
        _require(type(row) is dict and row.get('files') == evidence['files'], 'artifacts')
    _fields(row, fields, 'history')
    _require(row['original'] == pin, 'original')
    last = opened = _capacity(row['eligible'], owner, earliest, now)
    stage, action = 'eligible', 'consider_offer'
    if row['offered'] is not None:
        last = _capacity(row['offered'], owner, last, now)
        stage, action = 'offered', 'consider_release'
    if row['released'] is not None:
        _require(stage == 'offered', 'history')
        last = _capacity(row['released'], owner, last, now)
        stage, action = 'released', 'follow_pickup'

    due, notice = opened + 600, row['escalated']
    evidence.update(eligible=opened, due=due, escalated=notice)
    _require(notice is None or (_time(notice) and due <= notice <= now), 'escalation')
    bind = row['bind']
    if bind is not None:
        _fields(bind, 'board task owner attempt event at', 'bind')
        at = bind['at']
        _require(stage == 'released' and _time(at) and last <= at <= now
                 and bind == dict(pin, event='worker_bound', at=at), 'bind')
        _require(notice is None or notice < at, 'escalation')
        evidence.update(bound=at, missed=at > due)
        return None

    evidence.update(missed=now >= due, next_check=min(now + 300, due) if now < due else now + 300)
    if now >= due and notice is None:
        return _advice(stage, 'coordinator', 'escalate_private', evidence, 'await_bind')
    if stage != 'released':
        _capacity(data['capacity'], owner, max(last, now - 359), now)
    return _advice(stage, 'coordinator', action, evidence, 'await_bind' if stage == 'released' else None)


def _artifacts(files, criteria):
    _fields(files, 'criteria implementation tests', 'artifacts')
    _require(files['criteria'] == criteria and all(_hash(v) for v in files.values()), 'artifacts')


def _checked(data, build):
    checks = data['checks']
    _fields(checks, 'build at passed files baseline rejected', 'checks')
    _require(checks['build'] == data['grant']['build'] and checks['passed'] is True
             and _time(checks['at']) and build['bound'] < checks['at'] <= data['now'], 'checks')
    files = checks['files']
    _artifacts(files, data['criteria'])
    _require(data['current'] == files, 'artifacts')
    _artifacts(checks['baseline'], data['criteria'])
    _require(files != checks['baseline'], 'unchanged_build')
    _require(type(checks['rejected']) is list and len(checks['rejected']) <= 64, 'history')
    for prior in checks['rejected']:
        _fields(prior, 'files finding', 'history')
        _artifacts(prior['files'], data['criteria'])
        _require(_hash(prior['finding']), 'finding')
        _require(files != prior['files'], 'unchanged_rejection')
    _require(data['gates']['at'] >= checks['at'], 'gates')
    return dict(build=build, files=files.copy(), checked=checks['at'])


def _verdict(data, evidence):
    row, grant = data['verdict'], data['grant']
    _fields(row, 'review build record files checked at result finding', 'verdict')
    _require(row['files'] == evidence['files'], 'artifacts')
    _require(row['record'] == grant['record'] and row['build'] == grant['build']
             and row['review'] == grant['review'], 'verdict')
    _require(_time(row['checked']) and row['checked'] == evidence['checked']
             and _time(row['at']) and evidence['bound'] < row['at']
             and 0 <= data['now'] - row['at'] < 360, 'verdict')
    _require(data['gates']['at'] >= row['at'], 'gates')
    evidence['verdict_at'] = row['at']
    if row['result'] == 'PASS':
        _require(data['routed'] is None, 'history')
        _require(row['finding'] is None, 'finding')
        return _advice('verified', 'coordinator', 'consider_acceptance', evidence)
    _require(row['result'] == 'REJECT', 'verdict')
    _require(_hash(row['finding']), 'finding')
    evidence['finding'] = row['finding']
    if any(prior['finding'] == row['finding'] for prior in data['checks']['rejected']):
        _require(data['routed'] is None, 'history')
        return _advice('rejected', 'coordinator', 'design_review', evidence, 'no_progress')
    owner = grant['build']['owner']
    evidence.update(return_to=owner, rejection=_digest(row))
    routed = data['routed']
    if routed is not None:
        _fields(routed, 'verdict capacity', 'history')
        _require(routed['verdict'] == evidence['rejection'], 'history')
        _capacity(routed['capacity'], owner, row['at'], data['now'])
        return _advice('correction_routed', 'coordinator', 'follow_correction', evidence, 'await_correction')
    _capacity(data['capacity'], owner, row['at'], data['now'])
    return _advice('rejected', 'coordinator', 'route_one_correction', evidence, 'finding')


def _progress(data):
    """Coordinator assertions, not authentication. Times are injected seconds.

    continuous covers history since opening; grant pins the selected record,
    refinement and both original assignments. Each transition contains its own
    simultaneous free-portfolio observation. capacity is for the next handoff.
    Persist actual notices in escalated; replay never records or sends one.
    """
    selected = _selection(data)
    if data['checks'] is None:
        _require(data['current'] is None, 'history')
    if data['verdict'] is None:
        _require(data['routed'] is None, 'history')
    evidence = dict(record=selected, opened=data['record']['opened'])
    if data['record']['acceptance'] == '':
        stray = [k for k in ('grant', 'build', 'checks', 'review', 'verdict') if data[k] is not None]
        if stray:
            evidence['stray'] = stray  # Visible inconsistency; still never past refine.
        return _advice('proposal', 'refiner', 'refine', evidence, 'unrefined')
    if data['criteria'] is None:
        _require(all(data[k] is None for k in ('grant', 'build', 'checks', 'review', 'verdict')), 'criteria')
        return _advice('proposal', 'refiner', 'refine', evidence)
    _authority(data, selected)
    evidence['criteria'] = data['criteria']
    pending = _handoff(data, 'build', evidence['opened'], evidence)
    if pending or data['checks'] is None:
        _require(all(data[k] is None for k in ('checks', 'review', 'verdict')), 'history')
        return pending or _advice('started', evidence['specialist'], 'provide_checks', evidence)
    evidence = _checked(data, evidence)
    pending = _handoff(data, 'review', evidence['checked'] + 1, evidence)
    if pending or data['verdict'] is None:
        _require(data['verdict'] is None, 'history')
        return pending or _advice('started', evidence['specialist'], 'provide_verdict', evidence)
    return _verdict(data, evidence)


def evaluate(request):
    op = None
    try:
        op = request['op']
        if op == 'progress':
            try:
                return _progress(request)
            except _Stop as exc:
                return _advice('stopped', 'coordinator', 'reconcile', {'failed': str(exc)}, str(exc))
        if op == 'complete':
            return _complete(request)
        if op == 'compare':
            return _compare(request)
        if op == 'decisions':
            return _decisions(request)
        if op == 'identity':
            _fields(request, 'op')
            current = _identity()
            if not current or not _LOADED:
                return {'status': 'unknown'}
            return {'status': 'match' if current == _LOADED else 'different'}
    except (KeyError, TypeError, ValueError, RecursionError):
        if op == 'decisions':
            return {'status': 'insufficient_evidence'}
    return {'status': 'invalid'}


def _unique(pairs):
    row = dict(pairs)
    _require(len(row) == len(pairs))
    return row


def _invalid_number(_value):
    raise ValueError('integer required')


def main():
    try:
        raw = sys.stdin.buffer.read(65537)
        _require(len(raw) <= 65536)
        request = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique,
                             parse_constant=_invalid_number, parse_float=_invalid_number)
        result = evaluate(request)
    except (ValueError, RecursionError, OSError):
        result = {'status': 'invalid'}
    print(json.dumps(result, sort_keys=True))
    return 2 if result.get('status') == 'invalid' else 0


if __name__ == '__main__':
    sys.exit(main())
