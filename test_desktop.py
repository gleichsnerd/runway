"""Desktop adapter contract. Only disposable profiles, boards and inboxes."""
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from importlib.util import find_spec, module_from_spec, spec_from_file_location

# Optional: the Desktop API needs the Hermes host. Skip only when a host module is absent;
# any import failure inside plugin_api itself must still error.
HOST = all(find_spec(name) for name in ('fastapi', 'httpx', 'hermes_constants'))
if HOST:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    ROOT = Path(os.environ.get('RUNWAY_ARTIFACT', Path(__file__).parent)).resolve(strict=True)
    DASHBOARD = ROOT / 'dashboard'
    entry = json.loads((DASHBOARD / 'manifest.json').read_bytes())['api']
    if entry != 'plugin_api.py' or (DASHBOARD / entry).resolve(strict=True) != DASHBOARD / entry:
        raise ValueError('Unexpected dashboard API entry')
    spec = spec_from_file_location('_runway_screen_api', DASHBOARD / entry)
    api = module_from_spec(spec)
    spec.loader.exec_module(api)
    if (DASHBOARD / 'pinned_ideas.py').is_file():
        assert Path(api.pinned_ideas.__spec__.origin) == DASHBOARD / 'pinned_ideas.py'
        assert Path(api.box.__spec__.origin) == ROOT / 'intake.py'

PREFIX = '/api/plugins/staff-runway'


@unittest.skipUnless(HOST, 'Desktop API tests need the Hermes host (fastapi, httpx, hermes_constants)')
class Screen(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / 'staff-runway'
        self.root.mkdir()
        self.space = self.home / 'work'
        self.space.mkdir()
        self.db = self.home / 'board.db'
        db = sqlite3.connect(self.db)
        db.executescript('''CREATE TABLE tasks(id,title,status,assignee,project_id,current_run_id,completed_at);
        CREATE TABLE task_events(id INTEGER PRIMARY KEY,task_id,run_id,kind,created_at);
        CREATE TABLE task_runs(id, task_id, profile, status, started_at, ended_at);
        INSERT INTO task_runs VALUES (6,'t_5','eng','running',105,NULL),
        (1,'t_3','secret','running',105,NULL);
        INSERT INTO tasks VALUES ('t_1','Review','running','dev','p_test',4,NULL),
        ('t_2','Held','blocked',NULL,'p_test',NULL,NULL),('t_3','CANARY','running','secret','p_other',1,NULL),
        ('t_4','Checked','done','edit','p_test',NULL,100),('t_5','Build','running','eng','p_test',6,NULL);
        INSERT INTO task_events VALUES (9,'t_1',3,'worker_bound',105),
        (10,'t_5',6,'claimed',105),(11,'t_5',6,'worker_bound',105),
        (12,'t_3',1,'claimed',105),(13,'t_3',1,'worker_bound',105);''')
        db.close()
        spec = dict(project='p_test', db=str(self.db), workspace=str(self.space))
        (self.root / 'config.json').write_text(json.dumps(dict(boards={'team':spec})))
        self.opt = dict(board='team', project='p_test', workspace=str(self.space), scope='p01', slug='b01')
        self.enable()
        mock = patch.object(api, 'get_hermes_home', return_value=self.home)
        mock.start()
        self.addCleanup(mock.stop)
        app = FastAPI()
        app.include_router(api.router, prefix=PREFIX)
        self.client = TestClient(app, base_url=f'http://testserver{PREFIX}')
        self.idea = dict(item='a'*32, idea='Try a new view')

    def enable(self):
        (self.root / 'desktop.json').write_text(json.dumps(self.opt))

    def test_scope_and_binding(self):
        result = self.client.get('/overview')
        self.assertEqual(result.status_code, 200)
        self.assertNotIn('CANARY', result.text)
        self.assertNotIn(str(self.home), result.text)
        rows = {r['id']:r['state'] for r in result.json()['tasks']}
        self.assertEqual(rows, {'t_1':'claimed','t_2':'blocked','t_4':'done','t_5':'started'})

    def test_bad_bind(self):
        for statement in ("UPDATE tasks SET assignee=NULL WHERE id='t_5'",
                          "UPDATE tasks SET assignee='other' WHERE id='t_5'",
                          "UPDATE task_events SET created_at=99", "UPDATE task_events SET created_at=NULL",
                          "UPDATE task_events SET created_at=99999999999", "UPDATE task_runs SET ended_at=106"):
            with self.subTest(statement=statement):
                db = sqlite3.connect(self.db)
                db.execute(statement)
                db.commit()
                db.close()
                result = self.client.get('/overview').json()['tasks']
                db = sqlite3.connect(self.db)
                db.executescript("UPDATE tasks SET assignee='eng' WHERE id='t_5'; UPDATE task_events SET created_at=105; UPDATE task_runs SET ended_at=NULL;")
                db.close()
                self.assertNotIn('started', [r['state'] for r in result])

    def test_orphan_receipt(self):
        key = self.client.post('/ideas', json=self.idea).json()['key']
        root = self.space / 'Intake'
        row = api.box.read(root / 'items' / (key+'.json'))
        api.box.put(root / 'receipts' / (key+'.json'), dict(key=key, disposition='withdrawn',
                    evidence='request', content=api.box.digest(row)))
        self.assertEqual(self.client.get('/overview').json()['ideas'][0]['state'], 'withdrawn')
        (root / 'items' / (key+'.json')).unlink()
        self.assertEqual(self.client.get('/overview').status_code, 503)

    def test_wal_snapshot(self):
        db = sqlite3.connect(self.db)
        self.assertEqual(db.execute('PRAGMA journal_mode=WAL').fetchone()[0], 'wal')
        db.close()
        before = set(self.home.iterdir())
        original = self.db.read_bytes()
        self.assertEqual(self.client.get('/overview').status_code, 200)
        self.assertEqual(self.db.read_bytes(), original)
        self.assertLessEqual({p.name for p in set(self.home.iterdir()) - before},
                             {'board.db-wal', 'board.db-shm'})

    def test_freeform(self):
        first = self.client.post('/ideas', json=dict(self.idea, idea='  Preview\n\nblockers\tfirst '))
        self.assertEqual(first.status_code, 200)
        again = self.client.post('/ideas', json=dict(self.idea, idea='Preview blockers first'))
        self.assertEqual(first.json(), again.json())
        row = api.box.read(self.space / 'Intake' / 'items' / (first.json()['key']+'.json'))
        self.assertEqual((row['need'], row['acceptance'], row['source']), ('Preview blockers first', '', 'desktop'))
        self.assertEqual(self.client.get('/overview').json()['ideas'][0]['need'], 'Preview blockers first')
        self.assertEqual(self.client.get('/overview').json()['ideas'][0]['item'], self.idea['item'])

    def test_same_rules_as_page(self):
        # Shared rule: stable bad categories and noncharacters are rejected; characters this
        # Python does not know yet (newer Unicode in the browser) are accepted.
        cases = {'a\x1fb\u00a0c\u2028d\x85e': 'a b c d e', '\U0001F680'*130: '\U0001F680'*130,
                 'x'*256: 'x'*256, 'Price in \u20c1 riyal': 'Price in \u20c1 riyal'}
        for n, (text, stored) in enumerate(cases.items()):
            with self.subTest(n=n):
                result = self.client.post('/ideas', json=dict(item=f'{n:032x}', idea=text))
                self.assertEqual(result.status_code, 200)
                row = api.box.read(self.space / 'Intake' / 'items' / (result.json()['key']+'.json'))
                self.assertEqual(row['need'], stored)
        for n, text in enumerate(('bad\u200b', 'bad\ufeff', '\U0001F680'*257, 'x\\ud800',
                                  'x\ue000', 'x\ufffe', 'x\ufdd0', 'x\U0001fffe')):
            with self.subTest(text=n):
                raw = json.dumps(dict(item=f'{n+9:032x}', idea=text)).replace('\\\\ud800', '\\ud800')
                result = self.client.post('/ideas', content=raw, headers={'Content-Type': 'application/json'})
                self.assertEqual(result.status_code, 400)

    def test_names_refused_character(self):
        for text, point in (('a\u200bb', 'U+200B'), ('x\U0001fffe', 'U+1FFFE'), ('ok\ue000', 'U+E000')):
            with self.subTest(point=point):
                result = self.client.post('/ideas', json=dict(self.idea, idea=text))
                self.assertEqual((result.status_code, result.json()['detail']),
                                 (400, f"Contains a character Runway can't accept ({point})"))
        self.assertEqual(self.client.post('/ideas', json=dict(self.idea, idea='x'*257)).json()['detail'], 'Invalid idea')

    def test_retry_keeps_original_time(self):
        with patch.object(api.time, 'time', return_value=1000):
            first = self.client.post('/ideas', json=self.idea).json()
        with patch.object(api.time, 'time', return_value=5000):
            self.assertEqual(self.client.post('/ideas', json=self.idea).json(), first)
            self.assertEqual(self.client.get('/overview').json()['ideas'][0]['opened'], 1000)

    def test_submit_and_retry(self):
        original = self.db.read_bytes()
        first = self.client.post('/ideas', json=self.idea)
        self.assertEqual(first.status_code, 200)
        self.assertFalse(first.json()['authorized'])
        self.assertEqual(first.json(), self.client.post('/ideas', json=self.idea).json())
        self.assertEqual(self.client.post('/ideas', json=dict(self.idea, idea='Other')).status_code, 409)
        self.assertEqual(len(self.client.get('/overview').json()['ideas']), 1)
        self.assertEqual(self.db.read_bytes(), original)

    def test_no_client_grants(self):
        for extra in ({'project':'other'}, {'approved':True}, {'item':'../escape'}, {'idea':' \n '},
                      {'idea':'x'*257}, {'need':'x'}, {'acceptance':'x'}, {'idea':'bad\x00'}):
            self.assertEqual(self.client.post('/ideas', json=self.idea | extra).status_code, 400)
        self.assertFalse((self.space / 'Intake').exists())
        self.opt['project'] = 'p_other'
        self.enable()
        self.assertEqual(self.client.get('/overview').status_code, 503)
        self.assertEqual(self.client.post('/ideas', json=self.idea).status_code, 503)

    def test_page(self):
        self.assertEqual({(method, route.path) for route in api.router.routes for method in route.methods},
                         {('GET', '/overview'), ('POST', '/ideas')})
        response = self.client.get('/overview?selector=1')
        self.assertEqual(response.request.url.path, PREFIX + '/overview')
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertEqual(response.json(), {'selector': {'version': 1, 'state': 'unavailable', 'complete': False}})
