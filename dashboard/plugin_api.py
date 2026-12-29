"""Optional single-coordinator Hermes Desktop backend. No dispatch or policy writes."""
from contextlib import closing
import importlib.util
import json
from pathlib import Path
import re
import sqlite3
import time

from fastapi import APIRouter, HTTPException, Request, Response
from hermes_constants import get_hermes_home

spec = importlib.util.spec_from_file_location('runway_intake', Path(__file__).resolve().parents[1] / 'intake.py')
box = importlib.util.module_from_spec(spec)
spec.loader.exec_module(box)
spec = importlib.util.spec_from_file_location('runway_rc6_projection',
                                             Path(__file__).resolve().parents[1] / 'rc6_projection.py')
projection = importlib.util.module_from_spec(spec)
spec.loader.exec_module(projection)
router = APIRouter()
INVALID = (ValueError, TypeError, OSError, KeyError, RecursionError, sqlite3.Error)


def context():
    root = Path(get_hermes_home()) / 'staff-runway'
    try:
        opt = box.decode((root / 'desktop.json').read_bytes())
        cfg = json.loads((root / 'config.json').read_text(), object_pairs_hook=box.unique)
        target = cfg['boards'][opt['board']]
        box.require(all(box.ref(opt[k]) for k in ('scope', 'slug')))
        box.require(opt['project'] and opt['project'] == target['project'])
        workspace = Path(opt['workspace'])
        box.require(workspace.is_absolute() and workspace.is_dir() and
                    workspace.resolve() == workspace == Path(target['workspace']))
        db = Path(target['db'])
        box.require(db.is_absolute() and db.is_file() and db.resolve() == db)
        inbox = workspace / 'Intake'
        box.require(not inbox.is_symlink())
        return opt, db, inbox
    except INVALID:
        raise HTTPException(503, 'Coordinator setup unavailable') from None


def _pickup(conn, task, owner, run_id, checked):
    """Prove a recorded pickup, not liveness, in the caller's read snapshot."""
    if not isinstance(owner, str) or not owner.strip() or type(run_id) is not int or run_id <= 0:
        return None
    runs = conn.execute('''SELECT r.task_id,r.profile,r.status,r.started_at,r.ended_at,
        EXISTS (SELECT 1 FROM task_runs other WHERE other.task_id=r.task_id AND other.id!=r.id
                AND other.status='running' AND other.ended_at IS NULL)
        FROM task_runs r WHERE r.id=? LIMIT 2''', (run_id,)).fetchall()
    if len(runs) != 1:
        return None
    run_task, profile, state, started, ended, competing = runs[0]
    if (competing or (run_task, profile, state, ended) != (task, owner, 'running', None)
            or type(started) is not int or not 0 < started <= checked):
        return None
    events = conn.execute('''SELECT id,kind,created_at FROM task_events
        WHERE task_id=? AND run_id=? AND kind IN ('claimed','worker_bound')
        ORDER BY id LIMIT 3''', (task, run_id)).fetchall()
    if len(events) != 2:
        return None
    (claim_id, claim_kind, claim_at), (bind_id, bind_kind, bind_at) = events
    if ((claim_kind, bind_kind) != ('claimed', 'worker_bound')
            or not all(type(value) is int for value in (claim_id, bind_id, claim_at, bind_at))
            or not 0 < claim_id < bind_id or not started == claim_at <= bind_at <= checked):
        return None
    # A later claim supersedes this one even if the task pointer is stale.
    # Blocking can end the run via dependency_wait or block_loop_detected;
    # task-level terminal transitions may not carry a run ID at all.
    invalidated = conn.execute('''SELECT 1 FROM task_events WHERE task_id=? AND (
        (id>? AND kind='claimed') OR
        (kind IN ('completed','blocked','failed','released','reclaimed','archived','review_requested',
                  'dependency_wait','block_loop_detected')
            AND (run_id=? OR (run_id IS NULL AND id>?)))) LIMIT 1''',
        (task, claim_id, run_id, claim_id)).fetchone()
    if invalidated:
        return None
    return dict(run_id=run_id, claim_id=claim_id, bind_id=bind_id, pickup_at=bind_at)


@router.get('/overview')
def overview(request: Request, response: Response):
    """Bare GET is the legacy pin; selector=1 opts into the scoped view.

    Select with both ref and generation, or omit both for Portfolio. Only a
    server-registered projection can verify either. The disposable adapter can
    supply an expected stamp in private ASGI scope metadata, never an HTTP
    request header, query value or profile. An alias and epoch opt into a
    sealed-fixture lookup through that same ref. No evidence source is registered here.
    """
    headers = {'Cache-Control': 'no-store'}
    response.headers.update(headers)
    query = request.query_params
    alias_keys = {'alias', 'epoch'}
    selector_keys = {'selector', 'ref', 'generation'} | alias_keys
    if selector_keys.intersection(query):
        # Selector intent is a separate read, never a fallback to the pinned rows.
        tracer = getattr(request.app.state, 'runway_selector', None)
        if (query.getlist('selector') != ['1'] or not set(query) <= selector_keys
                or not isinstance(tracer, projection.SelectorProjection)):
            return {'selector': projection.unavailable()}
        has_ref, has_generation = 'ref' in query, 'generation' in query
        if has_ref != has_generation or (has_ref and any(
                len(query.getlist(key)) != 1 or not re.fullmatch('[0-9a-f]{32}', query[key])
                for key in ('ref', 'generation'))):
            return {'selector': projection.unavailable()}
        # The old reader slot can only disable the package reader. Never pass
        # its value into projection or inspect the supplied object.
        proof = dict(expected_activation=request.scope.get('staff_runway.selector_activation'),
                     alias_veto=getattr(request.app.state, 'runway_alias_adapter', None) is not None)
        if alias_keys.intersection(query):
            if (not has_ref or any(len(query.getlist(key)) != 1 for key in alias_keys)
                    or not re.fullmatch('[1-9][0-9]{0,15}', query['epoch'])):
                return {'selector': projection.unavailable()}
            epoch = int(query['epoch'])
            if epoch > projection.MAX_VIEW_EPOCH:
                return {'selector': projection.unavailable()}
            return tracer.lookup_alias(query['ref'], query['generation'], epoch, query['alias'], **proof)
        dto, activation = tracer.project(query.get('ref'), query.get('generation'), **proof)
        if activation is not None:
            response.headers['X-Runway-Selector-Activation'] = activation
        return {'selector': dto}
    try:
        opt, db, inbox = context()
        if not isinstance(opt['project'], str) or not opt['project'].strip():
            raise HTTPException(503, 'Coordinator setup unavailable')
        checked = int(time.time())
        tasks = []
        with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True, timeout=2)) as conn:
            # Keep task pointers, run rows and ordered events in one read snapshot.
            conn.execute('BEGIN')
            rows = conn.execute('''SELECT id,title,assignee,status,completed_at,current_run_id
                FROM tasks WHERE project_id=? AND status!='archived'
                ORDER BY status='done', completed_at DESC, id LIMIT 501''', (opt['project'],)).fetchall()
            for key, title, owner, state, ended, run_id in rows[:500]:
                task = dict(id=key, title=title, owner=owner, state=state, ended=ended)
                if state == 'running':
                    pickup = _pickup(conn, key, owner, run_id, checked)
                    task['state'] = 'started' if pickup else 'claimed'
                    if pickup:
                        task['pickup'] = pickup
                tasks.append(task)
        ideas = []
        if inbox.exists():
            for folder in (inbox / 'items', inbox / 'receipts'):
                box.require(not folder.is_symlink() and folder.is_dir())
            for path in (inbox / 'receipts').glob('*.json'):
                box.require((inbox / 'items' / path.name).is_file())
            for path in (inbox / 'items').glob('*.json'):
                row = box.read(path)
                key = box.identity(row, opt['scope'], opt['slug'])
                box.require(key == path.stem)
                receipt = inbox / 'receipts' / path.name
                state, evidence = 'pending', None
                if receipt.exists() or receipt.is_symlink():
                    record = box.read(receipt)
                    box.require(record.pop('content') == box.digest(row) and box.disposition(record) == key)
                    state, evidence = record['disposition'], record['evidence']
                ideas.append(dict(need=row['need'], opened=row['opened'], state=state, evidence=evidence,
                                  id=key, item=row['item']))
        ideas.sort(key=lambda i: (i['state'] != 'pending', -i['opened']))
        return dict(board=opt['board'], selected=dict(board=opt['board'], project=opt['project']),
                    tasks=tasks, ideas=ideas[:100], checked=checked,
                    availability=dict(aliases='unavailable', switching='unavailable',
                                      requests='unavailable', reply_to_resume='unavailable'),
                    truncated=len(rows)>500 or len(ideas)>100)
    except HTTPException as error:
        error.headers = headers
        raise
    except INVALID:
        raise HTTPException(503, 'Project data needs reconciliation', headers=headers) from None


@router.post('/ideas')
async def submit(request: Request):
    opt, _, inbox = context()
    if request.headers.get('content-type','').split(';')[0].strip() != 'application/json':
        raise HTTPException(415, 'JSON required')
    try:
        raw = bytearray()
        async for part in request.stream():
            box.require(len(raw)+len(part) <= 8192)
            raw.extend(part)
        data = box.decode(raw)
        box.require(set(data) == {'item', 'idea'} and isinstance(data['idea'], str))
        box.require(isinstance(data['item'], str) and re.fullmatch('[a-f0-9]{32}', data['item']))
        # One freeform entry; the planner and refinement supply acceptance criteria later.
        # Collapse Python whitespace first; the page mirrors this and intake.acceptable().
        row = dict(item=data['item'], need=' '.join(data['idea'].split()), acceptance='',
                   project=opt['scope'], board=opt['slug'], source='desktop', opened=int(time.time()))
        point = box.refused(row['need'])
        if point is not None:
            # Only a code point is echoed, never submitted text.
            raise HTTPException(400, f"Contains a character Runway can't accept (U+{point:04X})")
        key = box.identity(row, opt['scope'], opt['slug'])
    except INVALID:
        raise HTTPException(400, 'Invalid idea') from None
    try:
        path = inbox / 'items' / (key + '.json')
        box.require(not path.parent.is_symlink())
        if path.exists():
            row['opened'] = box.read(path)['opened']
        result = box.execute(inbox, opt['scope'], opt['slug'], 'submit', submission=row)
        return dict(result, authorized=False)
    except INVALID:
        raise HTTPException(409, 'Reconcile the existing inbox before retrying') from None
