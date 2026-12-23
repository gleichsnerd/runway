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


@router.get('/overview')
def overview(response: Response):
    response.headers['Cache-Control'] = 'no-store'
    opt, db, inbox = context()
    try:
        with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True, timeout=2)) as conn:
            rows = conn.execute('''SELECT t.id,t.title,t.assignee,t.status,t.completed_at,
                EXISTS (SELECT 1 FROM task_runs r JOIN task_events e
                        ON e.run_id=r.id AND e.task_id=r.task_id
                        WHERE r.task_id=t.id AND r.id=t.current_run_id
                        AND trim(t.assignee)!='' AND r.profile=t.assignee
                        AND r.status='running' AND r.ended_at IS NULL
                        AND e.kind='worker_bound' AND typeof(e.created_at)='integer'
                        AND typeof(r.started_at)='integer' AND r.started_at>0
                        AND e.created_at BETWEEN r.started_at AND CAST(strftime('%s','now') AS INTEGER))
                FROM tasks t WHERE t.project_id=? AND t.status!='archived'
                ORDER BY t.status='done', t.completed_at DESC, t.id LIMIT 501''', (opt['project'],)).fetchall()
        tasks = []
        for key, title, owner, state, ended, bound in rows[:500]:
            if state == 'running':
                state = 'started' if bound else 'claimed'
            tasks.append(dict(id=key, title=title, owner=owner, state=state, ended=ended))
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
        return dict(board=opt['board'], tasks=tasks, ideas=ideas[:100], checked=int(time.time()),
                    truncated=len(rows)>500 or len(ideas)>100)
    except INVALID:
        raise HTTPException(503, 'Project data needs reconciliation') from None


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
