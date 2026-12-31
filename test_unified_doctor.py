"""Exercise routing and read-only observation in isolated homes."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest


HERE = Path(__file__).resolve().parent


class Unified(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.state = self.root / 'staff-runway'
        self.state.mkdir(mode=0o700)
        self.config = self.state / 'config.json'
        self.db = self.root / 'lab.db'
        self.cfg = dict(boards=dict(lab=dict(db=str(self.db), project='demo', release=False)),
                        coordinator='lead', staff=['worker'], target=2)
        self.config.write_text(json.dumps(self.cfg))

    def invoke(self, *args, status=0, data='', legacy=False):
        command = ['upgrade_doctor.py'] if legacy else ['runway.py', 'doctor']
        proc = subprocess.run([sys.executable, '-B', str(HERE / command[0]), *command[1:], *args],
                              cwd=self.root, input=data, text=True, capture_output=True, timeout=35,
                              env=dict(os.environ, HOME=str(self.root), HERMES_HOME=str(self.root)))
        self.assertEqual(proc.returncode, status, proc.stderr[-240:])
        self.assertNotIn('CANARY', proc.stdout + proc.stderr)
        report = json.loads(proc.stdout)
        self.assertFalse(report['authorized'])
        return report

    def test_old_and_new_snapshot_paths_agree(self):
        payload = (HERE / 'upgrade.parallel.example.json').read_text()
        old = self.invoke(legacy=True, status=1, data=payload)
        self.assertEqual(self.invoke('--stdin', data=payload, status=1), old)

    def test_default_refuses_missing_board_without_creating_it(self):
        report = self.invoke(status=2)
        self.assertEqual(report['mode'], 'live')
        self.assertFalse(report['activation']['configured'])
        self.assertFalse(report['activation']['enabled'])
        self.assertFalse(report['activation']['operationally_verified'])
        self.assertIn('not-configured', [x['code'] for x in report['findings']])
        self.assertFalse(self.db.exists())
        self.assertEqual(list(self.state.iterdir()), [self.config])

    def test_missing_config_not_a_success(self):
        self.config.unlink()
        self.assertIn('config-unavailable', [x['code'] for x in self.invoke(status=2)['findings']])
        self.assertFalse(list(self.state.iterdir()))

    def test_expired_policy_is_not_enabled(self):
        self.cfg['managed_ready'] = dict(exclusive=True, board='lab', until=1,
                                         epoch='demo', permits={}, limits=dict(cpu=2, slots=2))
        self.config.write_text(json.dumps(self.cfg))
        report = self.invoke(status=2)
        self.assertTrue(report['activation']['configured'])
        self.assertFalse(report['activation']['enabled'])
        self.assertIn('expired-policy', [x['code'] for x in report['findings']])

    def test_repair_cannot_use_stdin_or_live(self):
        for args in (('--stdin', '--fix'), ('--live', '--fix'), ('--live', '--dry-run'),
                     ('--file', str(self.config), '--live'), ('--stdin', '--live')):
            self.invoke(*args, status=2)
        self.assertEqual(json.loads(self.config.read_bytes()), self.cfg)

    def test_live_requires_current_bound_run_not_ready_or_old_event(self):
        db = sqlite3.connect(self.db)
        db.executescript("""
            CREATE TABLE tasks(id,status,assignee,current_run_id);
            CREATE TABLE task_runs(id,task_id,profile,status,ended_at);
            CREATE TABLE task_events(task_id,run_id,kind);
            INSERT INTO tasks VALUES('a','running','CANARY',2),('b','ready','CANARY',NULL);
            INSERT INTO task_runs VALUES(2,'a','CANARY','running',NULL);
            INSERT INTO task_events VALUES('a',1,'worker_bound');
            ALTER TABLE tasks ADD COLUMN claim_lock DEFAULT 'test';
            ALTER TABLE task_runs ADD COLUMN claim_lock DEFAULT 'test';
            ALTER TABLE task_events ADD COLUMN id;
            ALTER TABLE task_events ADD COLUMN created_at;
            ALTER TABLE task_events ADD COLUMN payload;
        """)
        db.close()
        original = self.db.read_bytes()
        files = set(self.root.rglob('*'))
        report = self.invoke(status=1)
        self.assertEqual(report['observed'], dict(ready=1, running=1, bound=0, parallel_owners=0))
        self.assertIn('missing-bind', {f['code'] for f in report['findings']})
        self.assertEqual(self.db.read_bytes(), original)
        self.assertEqual(files, set(self.root.rglob('*')))
        db = sqlite3.connect(self.db)
        db.executescript("""
            UPDATE tasks SET status='running',current_run_id=3 WHERE id='b';
            INSERT INTO task_runs VALUES(3,'b','CANARY','running',NULL,'test');
            ALTER TABLE task_runs ADD COLUMN started_at DEFAULT 100;
            INSERT INTO task_events VALUES
              ('a',2,'claimed',1,100,'{"lock":"test","run_id":2}'),
              ('a',2,'worker_bound',2,100,'{"claim_lock":"test"}'),
              ('b',3,'claimed',3,100,'{"lock":"test","run_id":3}'),
              ('b',3,'worker_bound',4,101,'{"claim_lock":"test"}');
        """)
        db.close()
        report = self.invoke('--live', status=1)
        self.assertEqual(report['observed'], dict(ready=0, running=2, bound=2, parallel_owners=1))
        self.assertFalse(report['activation']['operationally_verified'])
        self.assertIn('serial-conflict', {f['code'] for f in report['findings']})

    def test_unreadable_board_fails_without_creating_it(self):
        result = self.invoke('--live', status=2)
        self.assertNotIn('observed', result)
        self.assertFalse(self.db.exists())
        self.assertIn('inventory-unavailable', {f['code'] for f in result['findings']})

    def empty_board(self):
        db = sqlite3.connect(self.db)
        db.executescript("""CREATE TABLE tasks(id,status,assignee,current_run_id);
            CREATE TABLE task_runs(id,task_id,profile,status,ended_at);
            CREATE TABLE task_events(task_id,run_id,kind);""")
        db.close()

    def test_live_by_default_with_no_bundle(self):
        self.empty_board()
        report = self.invoke(status=1)
        self.assertEqual(report['mode'], 'live')
        self.assertTrue(report['version'].startswith('1.1.0-rc.'))
        self.assertEqual(report['observed']['bound'], 0)
        self.assertEqual(report, self.invoke('--live', status=1))
        self.assertFalse((self.root / 'runway-upgrade.json').exists())

    def test_no_filename_repairs_real_profile_defaults_only(self):
        self.empty_board()
        self.cfg['plan_cooldown'] = 900
        self.cfg['custom'] = 'CANARY'
        self.config.write_text(json.dumps(self.cfg))
        old = self.config.read_bytes()
        unrelated = self.root / 'runway-upgrade.json'
        unrelated.write_text('not a snapshot')
        before = set(self.root.rglob('*'))
        preview = self.invoke('--fix', '--dry-run', status=1)
        self.assertEqual(preview['changes'], [{'source': 'config', 'code': 'default-escalate_seconds'}])
        self.assertEqual(set(self.root.rglob('*')), before)
        self.assertEqual(self.config.read_bytes(), old)
        applied = self.invoke('--fix', status=1)
        self.assertEqual(applied['repair'], 'applied')
        self.assertEqual(applied['changes'], preview['changes'])
        self.assertEqual(json.loads(self.config.read_bytes()), dict(self.cfg, escalate_seconds=600))
        self.assertEqual((self.state / applied['backup']).read_bytes(), old)
        self.assertEqual(self.invoke('--fix', status=1)['changes'], [])
        self.assertEqual(unrelated.read_text(), 'not a snapshot')

    def test_incomplete_inventory_prevents_repair(self):
        before = self.config.read_bytes()
        self.invoke('--fix', status=2)
        self.assertEqual(self.config.read_bytes(), before)
        self.assertEqual(list(self.state.iterdir()), [self.config])

    def test_active_policy_and_unmarked_job_never_rewritten(self):
        self.empty_board()
        workspace = self.root / 'project'
        workspace.mkdir()
        (workspace / 'AGENTS.md').write_text('Target: parallel reviews. CANARY')
        self.cfg['boards']['lab']['workspace'] = str(workspace)
        self.config.write_text(json.dumps(self.cfg))
        cron = self.root / 'cron'
        cron.mkdir()
        store = cron / 'jobs.json'
        store.write_text(json.dumps(dict(jobs=[
            dict(id='x', script='parallel_capacity.py', prompt='One active assignment per specialist.'),
            dict(id='y', script='portfolio_watch.py', prompt='Keep the live one-active ceiling.'),
            dict(id='z', script='custom.py', prompt='CANARY')])) )
        old = store.read_bytes()
        result = self.invoke('--fix', status=1)
        sources = {f['source'] for f in result['findings'] if f['code'] == 'serial-policy'}
        self.assertEqual(sources, {'planner', 'watch'})
        self.assertEqual(store.read_bytes(), old)

    def test_interrupted_attempt_and_no_next_work_are_findings(self):
        self.empty_board()
        db = sqlite3.connect(self.db)
        db.executescript("""INSERT INTO tasks VALUES('a','blocked','worker',NULL);
            INSERT INTO task_runs VALUES(1,'a','worker','interrupted',42);""")
        db.close()
        report = self.invoke(status=1)
        self.assertIn('interrupted-work', {f['code'] for f in report['findings']})
        self.assertEqual(report['capacity']['without_ready_or_running'], 1)
        self.assertNotIn('task_id', json.dumps(report))

    @unittest.skipUnless(__import__('importlib.util', fromlist=['find_spec']).find_spec('cron'),
                         'Host scheduler required')
    def test_owned_active_job_only(self):
        self.empty_board()
        home = dict(os.environ, HOME=str(self.root), HERMES_HOME=str(self.root))
        prompt = 'CANARY\n[runway:watch]\nPreserve serial admission.\n[/runway:watch]'
        subprocess.run([sys.executable, '-B', '-c',
                        'from cron.jobs import create_job; import sys; '
                        'create_job(sys.argv[1], "every 5m", owner_plugin="staff-runway")', prompt],
                       cwd=self.root, env=home, capture_output=True, check=True)
        store = self.root / 'cron' / 'jobs.json'
        before = store.read_bytes()
        preview = self.invoke('--fix', '--dry-run', status=1)
        self.assertIn('watch', [change['source'] for change in preview['changes']])
        self.assertEqual(store.read_bytes(), before)
        report = self.invoke('--fix', status=1)
        self.assertEqual(report['repair'], 'applied')
        old = json.loads(before)['jobs'][0]
        current = json.loads(store.read_bytes())['jobs'][0]
        self.assertEqual(current, dict(old, prompt=prompt.replace('Preserve serial',
                         'Check overdue intake each pass.\nPreserve serial')))
        self.assertEqual(self.invoke('--fix', status=1)['changes'], [])
        self.assertTrue((self.state / report['prompt_backup']).is_file())

    def test_user_report(self):
        import upgrade_doctor
        self.assertTrue(hasattr(upgrade_doctor, 'render'))
        render = upgrade_doctor.render
        self.empty_board()
        report = self.invoke(status=1)
        message = render(report)
        self.assertIn('Runway Doctor', message)
        self.assertIn('1 board', message)
        self.assertIn('hermes runway doctor --fix --dry-run', message)
        self.assertNotIn('CANARY', message)

    def test_verify_failure_restores_configuration(self):
        import upgrade_doctor as doctor
        from unittest.mock import patch
        self.empty_board()
        old = self.config.read_bytes()
        real = doctor._runtime

        def fail_after_write(api, root, cfg):
            if 'escalate_seconds' in cfg:
                raise ValueError('injected verification failure')
            return real(api, root, cfg)

        with patch.dict(os.environ, HERMES_HOME=str(self.root)), patch.object(
                doctor, '_runtime', side_effect=fail_after_write):
            with self.assertRaises(ValueError):
                doctor._current(True, False)
        self.assertEqual(self.config.read_bytes(), old)

    def test_return_without_successor_is_a_check_not_a_proven_orphan(self):
        self.empty_board()
        db = sqlite3.connect(self.db)
        db.executescript("""CREATE TABLE task_links(parent_id,child_id);
            INSERT INTO tasks VALUES('a','done','worker',NULL);
            INSERT INTO task_runs VALUES(1,'a','worker','done',42);""")
        db.close()
        report = self.invoke(status=1)
        self.assertEqual(report['capacity']['terminal_without_successor'], 1)
        self.assertIn('successor-check', {f['code'] for f in report['findings']})
        db = sqlite3.connect(self.db)
        db.executescript("""INSERT INTO tasks VALUES('b','ready','worker',NULL);
            INSERT INTO task_links VALUES('a','b');""")
        db.close()
        report = self.invoke(status=1)
        self.assertEqual(report['capacity']['terminal_without_successor'], 0)

    def test_failed_prompt_transaction_restores_both_files(self):
        if not __import__('importlib.util', fromlist=['find_spec']).find_spec('cron'):
            self.skipTest('Host scheduler required')
        self.empty_board()
        code = """
from cron.jobs import create_job, get_job
from unittest.mock import patch
import upgrade_doctor as doctor
import runway
prompt = '[runway:watch]\\nPreserve serial admission.\\n[/runway:watch]'
job = create_job(prompt, 'every 5m', owner_plugin='staff-runway')
real = doctor._runtime

def fail(api, root, cfg):
    if 'escalate_seconds' in cfg:
        raise ValueError('injected failure')
    return real(api, root, cfg)

with patch.object(doctor, '_runtime', side_effect=fail):
    try:
        doctor._current(True, False)
    except ValueError as exc:
        assert 'injected failure' in str(exc)
    else:
        raise AssertionError('missing failure')
assert get_job(job['id'])['prompt'] == prompt
"""
        old = self.config.read_bytes()
        proc = subprocess.run([sys.executable, '-B', '-c', code], cwd=HERE,
                              env=dict(os.environ, HOME=str(self.root), HERMES_HOME=str(self.root)),
                              capture_output=True, text=True, timeout=45)
        self.assertEqual(proc.returncode, 0, proc.stderr[-350:])
        self.assertEqual(self.config.read_bytes(), old)

    def test_ordered_native_bind(self):
        self.empty_board()
        db = sqlite3.connect(self.db)
        self.addCleanup(db.close)
        db.executescript("""
            ALTER TABLE tasks ADD COLUMN claim_lock;
            ALTER TABLE task_runs ADD COLUMN claim_lock;
            DROP TABLE task_events;
            CREATE TABLE task_events(id INTEGER PRIMARY KEY, task_id,run_id,kind,created_at,payload);
            INSERT INTO tasks VALUES('a','running','worker',2,'CANARY');
            INSERT INTO task_runs VALUES(2,'a','worker','running',NULL,'CANARY');
            ALTER TABLE task_runs ADD COLUMN started_at DEFAULT 10;
        """)
        claim = ('claimed', 10, dict(lock='CANARY', run_id=2))
        bound = ('worker_bound', 11, dict(claim_lock='CANARY'))
        for events, expected in [([claim, bound], 1), ([bound, claim], 0), ([bound], 0),
                                 ([claim, ('worker_bound', 9, bound[2])], 0),
                                 ([('claimed', 5, claim[2]), ('worker_bound', 6, bound[2])], 0),
                                 ([claim, ('worker_bound', 9999999999, bound[2])], 0),
                                 ([claim, ('worker_bound', 11, dict(claim_lock='other'))], 0),
                                 ([claim, claim, bound], 0), ([claim, bound, bound], 0)]:
            with self.subTest(events=events):
                with db:
                    db.execute('DELETE FROM task_events')
                    db.executemany("INSERT INTO task_events(task_id,run_id,kind,created_at,payload) "
                                   "VALUES ('a',2,?,?,?)", [(k, at, json.dumps(v)) for k, at, v in events])
                report = self.invoke(status=1)
                self.assertEqual(report['observed']['bound'], expected)
                self.assertEqual('missing-bind' in {f['code'] for f in report['findings']}, not expected)
