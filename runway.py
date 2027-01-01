"""Shared-team runway. POSIX, Python 3.10+, no third-party dependencies."""

import argparse
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys

if __package__:
    from . import ready_gate
else:
    import ready_gate
import tempfile
import time
from contextlib import closing, contextmanager
from pathlib import Path


def home():
    return Path(os.environ.get("HERMES_HOME", Path.home() / ".hermes")) / "staff-runway"


def load(root):
    cfg = json.loads((root / "config.json").read_text())
    ready_gate.mode(cfg)
    if not cfg["boards"] or not cfg["staff"] or not 1 <= cfg["target"] <= 10:
        raise ValueError("Invalid roster or target")
    for key in [*cfg["boards"], *cfg["staff"], cfg["coordinator"]]:
        if not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_-]*", key):
            raise ValueError("Invalid name")
    if len({Path(b["db"]).resolve() for b in cfg["boards"].values()}) != len(
        cfg["boards"]
    ):
        raise ValueError("Duplicate board")
    return cfg


@contextmanager
def locked(root):
    with (root / "lock").open("a") as fp:
        fcntl.flock(fp, fcntl.LOCK_EX)
        yield


def save(path, data):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as fp:
        json.dump(data, fp, sort_keys=True)
        fp.flush()
        os.fsync(fp.fileno())
    os.replace(fp.name, path)


def read(path):
    return json.loads(path.read_text()) if path.exists() else {}


def connect(spec):
    return sqlite3.connect(Path(spec["db"]).as_uri() + "?mode=ro", uri=True, timeout=2)


def snapshot(cfg):
    jobs = {}
    edges = {}
    missing = 0
    for board, spec in cfg["boards"].items():
        with closing(connect(spec)) as db:
            db.execute("BEGIN")
            for task, status, owner in db.execute(
                "SELECT id,status,assignee FROM tasks WHERE status NOT IN ('done','archived')"
            ):
                if not owner:
                    missing += 1
                jobs[board, task] = (status, owner)
            for child, parent in db.execute(
                "SELECT l.child_id,l.parent_id FROM task_links l LEFT JOIN tasks p ON p.id=l.parent_id WHERE p.status IS NOT 'done'"
            ):
                edges.setdefault((board, child), set()).add((board, parent))
    return jobs, edges, missing


def _review_root(root, cfg, board):
    policy = cfg.get('managed_ready', {})
    if (not root or root.resolve() != root.absolute() or root.stat().st_uid != os.geteuid()
            or root.stat().st_mode & 0o022 or board not in cfg['boards']
            or board not in policy.get('boards', []) or policy.get('snapshot_reviews') is not True):
        raise ValueError('No private review scope')
    scope = ready_gate._digest([board, cfg['boards'][board], policy['epoch']])
    folder = root / ('reviews-' + scope)
    if folder.is_symlink():
        raise ValueError('Noncanonical review folder')
    return folder


def prepare_review(root, board, artifact, digest):
    """Make a private copy of a named artifact. Never execute or extract it."""
    if (not re.fullmatch('[a-f0-9]{64}', digest) or artifact.resolve() != artifact.absolute()
            or not artifact.is_file() or artifact.stat().st_size > 64 * 1024 * 1024):
        raise ValueError('Expected canonical artifact and SHA256')
    with locked(root):
        cfg = load(root)
        folder = _review_root(root, cfg, board)
        if (os.environ.get('HERMES_PROFILE') not in (None, '', cfg['coordinator'])
                or any(os.environ.get(k) for k in ('HERMES_KANBAN_TASK', 'HERMES_KANBAN_DB',
                                                   'HERMES_KANBAN_BOARD', 'HERMES_KANBAN_HOME'))):
            raise ValueError('Requires portfolio coordinator')
        with artifact.open('rb') as stream:
            data = stream.read(64 * 1024 * 1024 + 1)
        if len(data) > 64 * 1024 * 1024 or hashlib.sha256(data).hexdigest() != digest:
            raise ValueError('Artifact changed')
        folder.mkdir(mode=0o700, exist_ok=True)
        if folder.stat().st_uid != os.geteuid() or folder.stat().st_mode & 0o077:
            raise ValueError('Nonprivate review folder')
        work = Path(tempfile.mkdtemp(dir=folder, prefix='review-'))
        (work / 'scratch').mkdir(mode=0o700)
        with (work / 'input').open('xb') as stream:
            stream.write(data)
            os.fchmod(stream.fileno(), 0o400)
        return dict(workspace=str(work), artifact=digest, authorized=False)


def verify_snapshot(root, cfg, board, work, digest):
    folder = _review_root(root, cfg, board)
    work = Path(work)
    if work.parent != folder or not re.fullmatch('review-[a-z0-9_]{8}', work.name):
        raise ValueError('Unknown workspace')
    for path in (folder, work, work / 'scratch'):
        if (path.is_symlink() or not path.is_dir() or path.stat().st_uid != os.geteuid()
                or path.stat().st_mode & 0o077):
            raise ValueError('Unsafe workspace')
    artifact = work / 'input'
    if (artifact.is_symlink() or not artifact.is_file() or artifact.stat().st_nlink != 1
            or artifact.stat().st_mode & 0o277 or artifact.stat().st_size > 64 * 1024 * 1024):
        raise ValueError('Invalid snapshot')
    with artifact.open('rb') as stream:
        if hashlib.sha256(stream.read(64 * 1024 * 1024 + 1)).hexdigest() != digest:
            raise ValueError('Snapshot changed')


def fingerprint(cfg, board, task, *, coordinator_only=False, root=None, artifact=None):
    spec = cfg["boards"][board]
    if spec.get("release") is not (not coordinator_only) or not re.fullmatch("t_[a-f0-9]{8,64}", task):
        raise ValueError("Not eligible")
    with closing(connect(spec)) as db:
        db.execute("BEGIN")
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT * FROM tasks WHERE id=?", (task,)).fetchone()
        events = [
            tuple(e)
            for e in db.execute(
                "SELECT id,kind FROM task_events WHERE task_id=? ORDER BY id", (task,)
            )
        ]
        links = [
            tuple(e)
            for e in db.execute(
                "SELECT parent_id,child_id FROM task_links WHERE child_id=? OR parent_id=? ORDER BY 1,2",
                (task, task),
            )
        ]
        if (
            not row
            or row["status"] != "blocked"
            or row["created_by"] != cfg["coordinator"]
            or row["started_at"] is not None
            or not row["title"].startswith("[runway] ")
            or not row["body"]
            or row["assignee"] not in cfg["staff"]
        ):
            raise ValueError("Not a fresh coordinator reserve")
        if (
            not spec["project"]
            or row["project_id"] != spec["project"]
            or row["workspace_kind"] != "dir"
            or (artifact is None and row["workspace_path"] != spec["workspace"])
            or not Path(spec["workspace"]).is_dir()
            or not 0 < (row["max_runtime_seconds"] or 0) <= 7200
        ):
            raise ValueError("Project, workspace or runtime mismatch")
        snapshot = None
        if artifact is not None:
            verify_snapshot(root, cfg, board, row['workspace_path'], artifact)
            # Use the same normalized path that verification checked for capacity
            # identity. The original task spelling remains in the row digest.
            snapshot = str(Path(row['workspace_path']))
        if [e[1] for e in events] != ["created", "blocked"]:
            raise ValueError("Not an untouched staged root")
        for parent, child in links:
            if child != task:
                continue
            if not coordinator_only or not db.execute(
                    "SELECT 1 FROM tasks WHERE id=? AND project_id=? AND status='done'",
                    (parent, spec['project'])).fetchone():
                raise ValueError('Unresolved or out-of-scope prerequisite')
        digest = hashlib.sha256(
            json.dumps([dict(row), events, links], sort_keys=True).encode()
        ).hexdigest()
        return {
            "board": board,
            "task": task,
            "owner": row["assignee"],
            "digest": digest,
            **({'snapshot': snapshot} if snapshot is not None else {}),
            **({"coordinator_only": True} if coordinator_only else {}),
        }


def hold_review(root, board, task, artifact, author):
    """Account for a separate coordinator decision. Never release or enroll this task."""
    with locked(root):
        cfg = load(root)
        if (board not in cfg['boards'] or 'boards' not in cfg.get('managed_ready', {})
                or os.environ.get('HERMES_PROFILE') not in (None, '', cfg['coordinator'])
                or any(os.environ.get(k) for k in ('HERMES_KANBAN_DB', 'HERMES_KANBAN_TASK',
                                                   'HERMES_KANBAN_BOARD', 'HERMES_KANBAN_HOME'))):
            raise ValueError('Requires portfolio coordinator')
        snapshot = artifact if cfg['managed_ready'].get('snapshot_reviews') else None
        pin = fingerprint(cfg, board, task, coordinator_only=True, root=root, artifact=snapshot)
        pin = ready_gate.review_pin(sys.modules[__name__], cfg, pin, (artifact, author))
        if cfg != load(root) or not ready_gate.reserve(sys.modules[__name__], cfg, root, pin):
            raise ValueError('Capacity, scope or inventory not verified')
        return dict(task=task, board=board, capacity_recorded=True, authorized=False,
                    released=False, next='verify-separate-coordinator-action')


def reserve(cfg, root, board, task, review=None, recover_from=None, *,
            implementation=None, writes=(), reads=()):
    with locked(root):
        snapshot = review[0] if review and cfg.get('managed_ready', {}).get('snapshot_reviews') else None
        if implementation is not None:
            if (review is not None or recover_from is not None or load(root) != cfg
                    or os.environ.get('HERMES_PROFILE') not in (None, '', cfg['coordinator'])
                    or any(os.environ.get(k) for k in ('HERMES_KANBAN_TASK', 'HERMES_KANBAN_BOARD',
                                                       'HERMES_KANBAN_DB', 'HERMES_KANBAN_HOME'))):
                raise ValueError('Only a current coordinator may register an implementation')
            snapshot = implementation
        elif writes or reads:
            raise ValueError('Resources require an implementation approval')
        pin = fingerprint(cfg, board, task, root=root, artifact=snapshot)
        if implementation is not None:
            pin = ready_gate.implementation_pin(sys.modules[__name__], cfg, pin, implementation, writes, reads)
        if review is not None:
            if (os.environ.get('HERMES_KANBAN_TASK') or os.environ.get('HERMES_KANBAN_BOARD')
                    or os.environ.get('HERMES_PROFILE') not in (None, '', cfg['coordinator'])):
                raise ValueError('Only the coordinator can register a review')
            pin = ready_gate.review_pin(sys.modules[__name__], cfg, pin, review)
        path = root / "reserves.json"
        pool = read(path)
        key = board + ":" + task
        if recover_from is not None:
            if (os.environ.get('HERMES_KANBAN_TASK') or os.environ.get('HERMES_KANBAN_BOARD')
                    or os.environ.get('HERMES_PROFILE') not in (None, '', cfg['coordinator'])
                    or load(root) != cfg):
                raise ValueError('Current coordinator approval required')
            permit = _recovery().authorization(sys.modules[__name__], cfg, root, pin,
                                                recover_from, int(time.time()))
            if any(k != key and v.get('recovery', {}).get('key') == permit['key']
                   for k, v in pool.items()):
                raise ValueError('Duplicate recovery')
            pin = dict(pin, recovery=permit)
        if key in pool and pool[key] != pin:
            raise ValueError("Changed reserve")
        pool[key] = pin
        save(path, pool)


_NEXT = {
    'link-correction': 'Shared planner: check history and reuse or stage one linked correction for the '
                       'original producer within authority. If unavailable, record the owner, missing '
                       'decision and wake condition. Never assign work to the watch or retry rejected bytes.',
    'resolve-blocker': 'Name the unmet prerequisite, responsible owner and wake condition on the existing card.',
    'reconcile-owner': 'Shared planner: verify the original producer and resolve the existing route now. '
                       'Use authorized direct producer work or immediately escalate the missing executor '
                       'with a wake condition. Do not duplicate the assignment or wait for the watch.',
    'verify-pickup': 'Check dispatch and the exact claim and worker bind. Do not start another attempt.',
    'verify-return': 'Verify the active correction returns changed evidence before scheduling review.',
    'verify-correction': 'Verify changed pins and independent review or link a fresh independent recheck.',
    'verify-verdict': 'Verify the exact independent verdict and disposition; never infer acceptance.',
}


def _route(db, item, project, coordinator, now):
    key = item['key']
    for review in (False, True):
        route = key + '-review' if review else key
        rows = db.execute('SELECT * FROM tasks WHERE idempotency_key=? LIMIT 2', (route,)).fetchall()
        if not rows:
            return 'verify-correction' if review else 'link-correction'
        row = rows[0]
        if (len(rows) != 1 or row['project_id'] != project or row['created_by'] != coordinator
                or not row['assignee']
                or row['id'] == item['task'] or row['status'] == 'archived'):
            return 'reconcile-owner'
        if review and row['assignee'] == producer:
            return 'reconcile-owner'
        item['linked'] = row['id']
        item['assigned'] = row['assignee']
        if row['assignee'] == coordinator and (review or row['status'] != 'done'):
            return 'reconcile-owner'
        if row['status'] == 'running':
            if _doctor()._bound(db, row['id'], row['current_run_id'], now):
                return 'verify-return'
            return 'verify-pickup'
        if row['status'] == 'ready':
            return 'verify-pickup'
        if row['status'] != 'done':
            return 'resolve-blocker'
        if review:
            return 'verify-verdict'
        producer = row['assignee']


def _review_flow(cfg, now):
    """Derive unresolved returns every pass, without trusting free text or comments."""
    items = []
    for board, spec in cfg['boards'].items():
        with closing(connect(spec)) as db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN')
            columns = {row['name'] for row in db.execute('PRAGMA table_info(task_runs)')}
            if not {'summary', 'ended_at', 'profile', 'id', 'task_id', 'status'} <= columns:
                continue  # Legacy boards have no structured result history.
            rows = db.execute("""SELECT t.id AS card, r.id AS attempt, r.ended_at AS since,
                       r.summary FROM tasks t JOIN task_runs r ON t.id=r.task_id
                WHERE t.project_id=? AND t.created_by=? AND t.status='blocked'
                  AND r.status='blocked' AND r.ended_at IS NOT NULL
                  AND r.id=(SELECT max(id) FROM task_runs WHERE task_id=t.id)""",
                              (spec['project'], cfg['coordinator']))
            for row in rows:
                if not isinstance(row['summary'], str) or len(row['summary']) > 65536:
                    continue
                try:
                    result = json.loads(row['summary'], object_pairs_hook=_doctor().unique)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(result, dict) or result.get('passed') is not False:
                    continue
                since = row['since']
                identity = [board, spec['project'], row['card'], row['attempt']]
                key = 'correction-' + hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:32]
                item = dict(board=board, task=row['card'], run=row['attempt'], since=since,
                            key=key, owner=cfg['coordinator'], action='link-correction',
                            allocator='shared-planner', watch='verify-only', review_key=key + '-review',
                            overdue=now >= since + 600, authorized=False)
                item['action'] = _route(db, item, spec['project'], cfg['coordinator'], now)
                item['next'] = _NEXT[item['action']]
                items.append(item)
    return sorted(items, key=lambda item: (item['since'], item['key']))


def _recovery():
    if __package__:
        from . import provider_recovery
    else:
        import provider_recovery
    return provider_recovery


def provider_incidents(cfg, now):
    return _recovery().incidents(sys.modules[__name__], cfg, now)


def review_actions(cfg, at, incidents):
    failed = {(i['board'], i['task']) for i in incidents}
    return [x for x in _review_flow(cfg, at) if (x['board'], x['task']) not in failed]


def assess(cfg, root, now=None):
    """Compute coverage across boards without releasing any work."""
    jobs, edges, missing = snapshot(cfg)
    available = []
    invalid = 0
    for pin in read(root / "reserves.json").values():
        board, task = pin["board"], pin["task"]
        if jobs.get((board, task), (None,))[0] in ("ready", "running"):
            continue
        try:
            if 'coordinator_only' in pin or cfg['boards'][board].get('release') is not True:
                raise ValueError('Coordinator claims are never reserves')
            normal = dict(pin)
            permit = normal.pop('recovery', None)
            ready_gate.verify_pin(sys.modules[__name__], cfg, normal, root=root)
            if 'recovery' in pin and (not permit or not _recovery().eligible(
                    sys.modules[__name__], cfg, root, normal, permit,
                    int(time.time()) if now is None else now)):
                continue
        except (KeyError, ValueError):
            invalid += 1
            continue
        available.append(pin)
    execution, paired = ready_gate.execution(sys.modules[__name__], cfg, root, jobs)
    staff = {}
    for owner in cfg["staff"]:
        work = {k: v[0] for k, v in jobs.items() if v[1] == owner}
        runs = {k for k, v in work.items() if v == "running"}
        ready = {k for k, v in work.items() if v == "ready" and not edges.get(k)}
        # Only count a serial chain. External parents and fan-out aren't guaranteed runway.
        cursor = runs or ready
        depth = 0
        fork = False
        while len(cursor) == 1 and depth < cfg["target"]:
            children = {
                k for k, v in work.items() if v == "todo" and edges.get(k) == cursor
            }
            if len(children) > 1:
                fork = True
                break
            if not children:
                break
            depth += 1
            cursor = children
        bank = sum(p["owner"] == owner for p in available)
        nxt = depth if "managed_ready" in cfg else depth + bank
        if owner in paired and not fork:
            state = "parallel" if len(runs) > 1 else ("low" if runs else "queued")
        elif len(runs) > 1:
            state = "conflict"
        elif len(ready) > 1 or (runs and ready) or fork:
            state = "collision-risk"
        elif not runs:
            state = "queued" if ready else "idle"
        else:
            state = "covered" if nxt >= cfg["target"] else "low"
        staff[owner] = {
            "status": state,
            "running": len(runs),
            "ready": len(ready),
            "next": nxt,
            "reserve": bank,
        }
    gap = missing or invalid or any(s["status"] != "covered" for s in staff.values())
    summary = {
        "execution": execution,
        "wakeAgent": bool(gap),
        "staff": staff,
        "unowned": missing,
        "invalid": invalid,
    }
    at = int(time.time()) if now is None else now
    incidents = provider_incidents(cfg, at)
    _recovery().annotate(sys.modules[__name__], cfg, root, incidents, at)
    escalated = [item for item in incidents if item['recovery_state'] == 'escalate']
    if escalated:
        summary['provider_escalations'] = [dict(key=i['key'], owner=i['owner'], since=i['since'],
                                                reason=i['reason']) for i in escalated[:32]]
    if incidents:
        summary.update(wakeAgent=True, provider_recovery=incidents[:32],
                       provider_recovery_total=len(incidents))
    flow = review_actions(cfg, at, incidents)
    if flow:
        summary.update(wakeAgent=True, review_flow=flow[:32], review_flow_total=len(flow))
        gaps = [dict(key=i['key'], owner=i['owner'], since=i['since'],
                     reason='executor-required' if i['action']=='reconcile-owner' else i['action'])
                for i in flow if i['action'] == 'reconcile-owner' or
                (i['overdue'] and i['action'] not in ('verify-return', 'verify-verdict'))]
        if gaps:
            summary['correction_escalations'] = gaps[:32]
    drift = _doctor().policy_drift(root, cfg)
    if drift:
        summary.update(wakeAgent=True, policy_drift=drift)
    return summary, available


def report(cfg, root, now=None):
    return assess(cfg, root, now)[0]


def trusted_cli(cfg):
    """Resolve only the coordinator's installed CLI, never a path from task data."""
    base = Path.home()
    cli = base / '.local' / 'bin' / 'hermes'
    if cfg.get('cli') != str(cli) or not cli.is_file() or not os.access(cli, os.X_OK):
        raise ValueError('Expected the local Hermes executable')
    for path in (base, cli.parent.parent, cli.parent, cli):
        info = path.lstat()
        if path.is_symlink() or info.st_uid not in (0, os.geteuid()) or info.st_mode & 0o022:
            raise ValueError('Untrusted Hermes executable or directory')
    if any(os.environ.get(k) for k in ('HERMES_KANBAN_DB', 'HERMES_KANBAN_TASK',
                                       'HERMES_KANBAN_BOARD', 'HERMES_KANBAN_HOME')):
        raise ValueError('Worker or pinned board context')
    if os.environ.get('HERMES_PROFILE') not in (None, '', cfg['coordinator']):
        raise ValueError('Wrong coordinator')
    return str(cli)


def checked_cli(cfg, board):
    base = Path.home()
    cli = trusted_cli(cfg)
    if cfg['boards'].get(board, {}).get('release') is not True:
        raise ValueError('Board is not enabled for release')
    if not re.fullmatch('[a-z0-9][a-z0-9_-]{0,63}', board):
        raise ValueError('Expected a canonical board slug')
    if not re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_-]*', cfg['coordinator']):
        raise ValueError('Invalid coordinator')
    if any(os.environ.get(k) for k in ('HERMES_KANBAN_DB', 'HERMES_KANBAN_TASK', 'HERMES_KANBAN_BOARD')):
        raise ValueError('Worker or pinned board context')
    # Standard local named boards only. Listing boards opens unrelated databases.
    root = base / '.hermes'
    profile = cfg['coordinator']
    if (os.environ.get('HERMES_KANBAN_HOME') or board == 'default'
            or os.environ.get('HERMES_PROFILE') not in (None, '', profile)
            or os.environ.get('HERMES_HOME') not in (None, str(root), str(root / 'profiles' / profile))):
        raise ValueError('Unsupported home or profile')
    folder = root / 'kanban' / 'boards' / board
    db, meta = folder / 'kanban.db', folder / 'board.json'
    spec = cfg['boards'][board]
    workspace = Path(spec['workspace'])
    if not workspace.is_absolute() or not workspace.is_dir() or str(workspace.resolve()) != spec['workspace']:
        raise ValueError('Expected an existing canonical workspace directory')
    if (spec['db'] != str(db) or db.resolve() != db or not db.is_file()
            or not meta.is_file() or meta.is_symlink()):
        raise ValueError('Board destination mismatch')
    row = json.loads(meta.read_text(encoding='utf-8-sig'))
    if (not isinstance(row, dict) or row.get('archived', False) is not False
            or row.get('slug', board) != board or not spec['project']
            or row.get('project_id') not in (None, spec['project'])
            or row.get('project_profile') not in (None, profile)
            or row.get('default_workdir') not in (None, spec['workspace'])):
        raise ValueError('Board metadata mismatch')
    return str(cli)


def release(cfg, pin):
    if not re.fullmatch('t_[a-f0-9]{8,64}', pin['task']):
        raise ValueError('Invalid task')
    subprocess.run(
        [
            checked_cli(cfg, pin['board']),
            "-p",
            cfg["coordinator"],
            "kanban",
            "--board",
            pin["board"],
            "unblock",
            pin["task"],
            "--reason",
            "Runway: approved resource claim" if "managed_ready" in cfg else "Runway: approved reserve, owner free",
        ],
        check=True,
        timeout=35,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def plan(cfg, root, board, stamp):
    """Only create the fixed read-only planning brief, never execute its proposals."""
    cli = checked_cli(cfg, board)
    spec = cfg["boards"][board]
    for name in (cfg['planner'], spec['project']):
        if not re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_-]*', name):
            raise ValueError('Invalid planning argument')
    title = "[runway] Plan the next approved handoffs · " + str(int(stamp))
    body = (
        "Read the workspace rules. Planning only for this board. "
        + spec["planning"]
        + " Inspect recent outcomes and open dependencies. Return up to two useful, nonduplicate "
        "next assignments per eligible role with prerequisite IDs, paths, evidence, reviewer and "
        "scope source. Report constraints and decision owner instead of filler. Private handoff "
        "only. No file edits, board management, execution of proposals, commits, publishing, "
        "hardware, live records, services or external calls. No public update."
    )
    cmd = [
        cli,
        "-p",
        cfg["coordinator"],
        "kanban",
        "--board",
        board,
        "create",
        title,
        "--project",
        spec["project"],
        "--workspace",
        "dir:" + spec["workspace"],
        "--initial-status",
        "blocked",
        "--assignee",
        cfg["planner"],
        "--priority",
        "40",
        "--created-by",
        cfg["coordinator"],
        "--idempotency-key",
        "runway-plan-" + board + "-" + str(int(stamp)),
        "--max-runtime",
        "30m",
        "--body",
        body,
        "--json",
    ]
    task = json.loads(
        subprocess.check_output(cmd, timeout=45, stderr=subprocess.DEVNULL)
    )["id"]
    with closing(connect(spec)) as db:
        if db.execute(
            "SELECT title,body,assignee FROM tasks WHERE id=?", (task,)
        ).fetchone() != (title, body, cfg["planner"]):
            raise ValueError("Plan mismatch")
    pin = fingerprint(cfg, board, task)
    path = root / "reserves.json"
    pins = read(path)
    pins[board + ":" + task] = pin
    save(path, pins)


def request_plan(cfg, root, data, now):
    pm = cfg.get("planner")
    if not pm or data["invalid"] or data["unowned"]:
        return
    planner = data["staff"][pm]
    if planner["status"] != "idle" or planner["reserve"]:
        return
    if not any(
        v["status"] in ("idle", "low") and not v["reserve"]
        for o, v in data["staff"].items()
        if o != pm
    ):
        return
    path = root / "planning.json"
    ledger = read(path)
    choices = []
    for board, spec in cfg["boards"].items():
        if spec.get("release") is not True or not spec.get("planning"):
            continue
        with closing(connect(spec)) as db:
            if db.execute(
                "SELECT 1 FROM tasks WHERE title LIKE '[runway] Plan the next approved handoffs%' AND status NOT IN ('done','archived')"
            ).fetchone():
                continue
            stamp = db.execute(
                "SELECT max(completed_at) FROM tasks WHERE status='done' AND project_id=? AND assignee NOT IN (?,?)",
                (spec["project"], pm, cfg["coordinator"]),
            ).fetchone()[0]
        prev = ledger.get(board)
        if not stamp or not 0 <= now - stamp < 86400:
            continue
        if prev and (
            stamp <= prev["stamp"] or now - prev["at"] < cfg.get("plan_cooldown", 7200)
        ):
            continue
        choices.append((prev["at"] if prev else 0, board, stamp))
    if choices:
        _, board, stamp = min(choices)
        plan(cfg, root, board, stamp)
        ledger[board] = {"stamp": stamp, "at": now}
        save(path, ledger)


def admit(cfg, root):
    """Admit pinned reserves under the caller’s existing coordinator lock."""
    data, pool = assess(cfg, root)
    if "managed_ready" not in cfg and (root / ready_gate.JOURNAL).exists():
        raise RuntimeError("Reconcile managed Ready claims before reverting to serial admission")
    # Bound CLI latency. Recheck portfolio and pin immediately before admission.
    admitted = set()
    deadline = time.monotonic() + 75
    for pin in pool:
        if time.monotonic() >= deadline:
            break
        managed = "managed_ready" in cfg
        if (root / 'config.json').exists() and load(root) != cfg:
            raise RuntimeError('Execution policy changed; recheck before admission')
        if data['execution']['effective'] == 'blocked':
            break
        if not managed and (pin["owner"] in admitted or data["staff"][pin["owner"]]["status"] != "idle"):
            continue
        fresh, valid = assess(cfg, root)
        if pin not in valid:
            continue
        pin = dict(pin)
        permit = pin.pop('recovery', None)
        if permit and (fresh['invalid'] or fresh['unowned']):
            continue
        def confirm_recovery():
            return _recovery().eligible(sys.modules[__name__], cfg, root, pin, permit,
                                        int(time.time()), charge=True)

        if managed:
            if fresh["invalid"] or not ready_gate.reserve(
                    sys.modules[__name__], cfg, root, pin,
                    before_release=confirm_recovery if permit else None):
                continue
        elif fresh["staff"][pin["owner"]]["status"] != "idle":
            continue
        elif permit and not confirm_recovery():
            continue
        release(cfg, pin)
        key = pin["board"], pin["task"]
        with closing(connect(cfg["boards"][key[0]])) as db:
            row = db.execute(
                "SELECT status,assignee FROM tasks WHERE id=?", (key[1],)
            ).fetchone()
        if (
            not row
            or row[0] not in ("ready", "running", "done")
            or row[1] != pin["owner"]
        ):
            raise RuntimeError("Admission not confirmed")
        path = root / "reserves.json"
        pins = read(path)
        pins.pop(":".join(key))
        save(path, pins)
        admitted.add(pin["owner"])
        data = report(cfg, root)
    return data


def tick(cfg, root, now):
    """Run one live planning and admission cycle under the coordinator lock."""
    with locked(root):
        _recovery().advance(sys.modules[__name__], cfg, root, now)
        request_plan(cfg, root, report(cfg, root), now)
        event = root / "completion"
        observed = event.stat().st_mtime_ns if event.exists() else 0
        data = admit(cfg, root)
        path = root / "gaps.json"
        prev = read(path)
        current = {}
        for owner, item in data["staff"].items():
            if item["status"] == "covered":
                continue
            old = prev.get(owner, {})
            start = old.get("since", now) if old.get("state") == item["status"] else now
            current[owner] = {"since": min(start, now), "state": item["status"]}
        save(path, current)
        data["overdue"] = [
            o
            for o, v in current.items()
            if now - v["since"] >= cfg.get("escalate_seconds", 600)
        ]
        last = root / "last.json"
        previous = read(last)
        known = {item['key'] for item in previous.get('provider_escalations', [])}
        new = any(item['key'] not in known for item in data.get('provider_escalations', []))
        previous_keys = {i['key'] for i in previous.get('review_flow', [])}
        previous_gaps = {i['key'] for i in previous.get('correction_escalations', [])}
        correction = (any(i['key'] not in previous_keys for i in data.get('review_flow', [])) or
                      any(i['key'] not in previous_gaps for i in data.get('correction_escalations', [])))
        data["transition"] = new or correction or observed > previous.get("observed", 0)
        save(last, dict(data, checked=now, observed=observed))
        return data


def _doctor():
    if __package__:
        from . import upgrade_doctor
    else:
        import upgrade_doctor
    return upgrade_doctor


def set_mode(root, value):
    """Change only the preference between coordinator cycles; never grant capacity."""
    ready_gate.mode({'execution_mode': value})
    if (root.resolve() != root.absolute() or root.stat().st_uid != os.geteuid()
            or root.stat().st_mode & 0o022 or (root / 'lock').is_symlink()
            or any(os.environ.get(key) for key in ('HERMES_KANBAN_TASK', 'HERMES_KANBAN_BOARD',
                                                   'HERMES_KANBAN_DB', 'HERMES_KANBAN_HOME'))):
        raise ValueError('Use a private coordinator profile outside a worker')
    path = root / 'config.json'
    doctor = _doctor()
    with locked(root):
        original = doctor._config(path)
        cfg = doctor._decode(original)
        if cfg != load(root) or os.environ.get('HERMES_PROFILE') not in (None, '', cfg['coordinator']):
            raise ValueError('Check the coordinator profile and configuration')
        if cfg.get('execution_mode') == value:
            return
        updated = dict(cfg, execution_mode=value)
        raw = (json.dumps(updated, sort_keys=True, allow_nan=False) + '\n').encode()
        if doctor._decode(raw) != updated or len(raw) > doctor.LIMIT:
            raise ValueError('Invalid updated configuration')
        staged = doctor._stage(root, raw)
        try:
            if doctor._config(path) != original or doctor._config(staged) != raw:
                raise ValueError('Concurrent configuration change')
            os.replace(staged, path)
            if doctor._config(path) != raw or load(root) != updated:
                raise RuntimeError('Check the stored execution mode')
        finally:
            staged.unlink(missing_ok=True)


def args(parser):
    commands = parser.add_subparsers(dest='operation')
    commands.add_parser('status', help='Report staffing (default)')
    mode = commands.add_parser('mode', help='Show or set execution preference; never dispatch')
    mode.add_argument('value', nargs='?', choices=['parallel', 'serial'])
    prep = commands.add_parser('prepare-review', help='Create an isolated review input copy and scratch')
    for field in ('board', 'artifact', 'digest'):
        prep.add_argument(field)
    hold = commands.add_parser('hold-review', help='Record coordinator review capacity without releasing')
    for field in ('board', 'task', 'artifact', 'author'):
        hold.add_argument(field)
    commands.add_parser('tick', help='Run a coordinator cycle')
    reserve_parser = commands.add_parser('reserve', help='Register an approved reserve')
    reserve_parser.add_argument('board')
    reserve_parser.add_argument('task')
    reserve_parser.add_argument('--recover-from', nargs=2, metavar=('SOURCE', 'RUN'),
                                help='Authorize one reconciled, idempotent successor after a primary check')
    reserve_parser.add_argument('--implementation', metavar='SHA256', help='Approved private base snapshot')
    reserve_parser.add_argument('--write', action='append', default=[], help='Exclusive global resource ID')
    reserve_parser.add_argument('--read', action='append', default=[], help='Shared global resource ID')
    reserve_parser.add_argument('--review', nargs=2, metavar=('SHA256', 'AUTHOR'),
                                help='Register verified read-only work against the approved review template')
    doctor = commands.add_parser('doctor', help='Diagnose the current installation or apply safe repairs')
    _doctor().setup(doctor)
    doctor.set_defaults(runway_doctor=True)


def run(ns):
    if ns.operation == 'doctor':
        return _doctor().run(ns)
    root = home()
    if ns.operation == 'prepare-review':
        print(json.dumps(prepare_review(root, ns.board, Path(ns.artifact), ns.digest), sort_keys=True))
        return
    if ns.operation == 'hold-review':
        print(json.dumps(hold_review(root, ns.board, ns.task, ns.artifact, ns.author), sort_keys=True))
        return
    if ns.operation == 'mode':
        if ns.value is not None:
            set_mode(root, ns.value)
        cfg = load(root)
        print(json.dumps(report(cfg, root)['execution'], sort_keys=True))
        return
    cfg = load(root)
    if ns.operation == "reserve":
        reserve(cfg, root, ns.board, ns.task, review=ns.review, recover_from=ns.recover_from,
                implementation=ns.implementation, writes=ns.write, reads=ns.read)
    result = (
        tick(cfg, root, int(time.time()))
        if ns.operation == "tick"
        else report(cfg, root)
    )
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    args(parser)
    run(parser.parse_args())
