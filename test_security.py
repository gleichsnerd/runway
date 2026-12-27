import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import runway


class CommandBoundary(unittest.TestCase):
    def test_destination_before_either_write(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(runway.os.environ, {}, clear=True):
            home = Path(tmp).resolve()
            cli = home / '.local/bin/hermes'
            cli.parent.mkdir(parents=True)
            for folder in (cli.parent, cli.parent.parent):
                folder.chmod(0o700)
            cli.touch(mode=0o700)
            for board, workspace in [('Demo', home), ('a'*65, home), ('demo', home/'missing'), ('demo', cli), ('demo', Path('.'))]:
                db = home / '.hermes/kanban/boards' / board / 'kanban.db'
                db.parent.mkdir(parents=True, exist_ok=True)
                db.touch()
                db.with_name('board.json').write_text('{"archived":false}')
                spec = dict(release=True, db=str(db), workspace=str(workspace), project='p_demo', planning='test')
                cfg = dict(cli=str(cli), coordinator='lead', planner='pm', boards={board:spec})
                with self.subTest(board=board, workspace=workspace), patch.object(Path, 'home', return_value=home), patch.object(runway.subprocess, 'run') as call, patch.object(runway.subprocess, 'check_output') as output:
                    with self.assertRaises(ValueError):
                        runway.release(cfg, dict(board=board, task='t_aaaaaaaa'))
                    with self.assertRaises(ValueError):
                        runway.plan(cfg, home, board, 1)
                    call.assert_not_called()
                    output.assert_not_called()

    def test_untrusted_executable_never_runs(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            other = root / 'hermes'
            other.touch(mode=0o700)
            for path in ('hermes', str(other), '/bin/sh'):
                cfg = dict(cli=path, coordinator='lead', planner='pm', boards={'demo': dict(
                    release=True, project='p', workspace=d, planning='example')})
                with patch.object(runway.subprocess, 'run') as call, self.assertRaises(ValueError):
                    runway.release(cfg, dict(board='demo', task='t_aaaaaaaa'))
                call.assert_not_called()
                with patch.object(runway.subprocess, 'check_output') as output, self.assertRaises(ValueError):
                    runway.plan(cfg, root, 'demo', 1)
                output.assert_not_called()

    def test_only_trusted_cli_and_valid_arguments(self):
        with tempfile.TemporaryDirectory() as d, patch.object(Path, 'home', return_value=Path(d).resolve()):
            cli = Path(d).resolve() / '.local/bin/hermes'
            cli.parent.mkdir(parents=True)
            cli.parent.chmod(0o700)
            cli.parent.parent.chmod(0o700)
            cli.touch(mode=0o700)
            db = Path(d).resolve() / '.hermes/kanban/boards/demo/kanban.db'
            db.parent.mkdir(parents=True)
            db.touch()
            spec = dict(release=True, db=str(db), project='p_demo', workspace=str(Path(d).resolve()))
            cfg = dict(cli=str(cli), coordinator='lead', boards={'demo': spec})
            pin = dict(board='demo', task='t_aaaaaaaa')
            meta = db.with_name('board.json')
            row = dict(archived=False, project_id='p_demo')
            with patch.object(runway.subprocess, 'run') as call, patch.object(runway.subprocess, 'check_output') as query, patch.dict(runway.os.environ, {}, clear=True):
                with patch.dict(runway.os.environ, {'HERMES_KANBAN_DB': str(cli)}), self.assertRaises(ValueError):
                    runway.release(cfg, pin)
                query.assert_not_called()
                query.return_value = '[]'
                for bad in (None, dict(archived=True), dict(project_id='other'), dict(slug='other'), dict(project_profile='other'), dict(default_workdir='/wrong')):
                    if bad is not None:
                        meta.write_text(json.dumps(row | bad))
                    for fn, args in ((runway.release, (cfg, pin)), (runway.plan, (cfg, Path(d), 'demo', 1))):
                        with self.assertRaises(ValueError):
                            fn(*args)
                        query.assert_not_called()
                        call.assert_not_called()
                meta.write_text(json.dumps(row))
                with patch.dict(spec, db=str(cli)), self.assertRaises(ValueError):
                    runway.release(cfg, pin)
                with patch.dict(runway.os.environ, HERMES_KANBAN_HOME='/other'), self.assertRaises(ValueError):
                    runway.release(cfg, pin)
                runway.release(cfg, pin)
                query.assert_not_called()
                call.assert_called_once()
                self.assertEqual(call.call_args.args[0][:8], [str(cli), '-p', 'lead', 'kanban', '--board', 'demo', 'unblock', pin['task']])
                self.assertFalse(call.call_args.kwargs.get('shell', False))
                call.reset_mock()
                cfg['boards']['demo']['release'] = False
                with self.assertRaises(ValueError):
                    runway.release(cfg, pin)
                cfg['boards']['demo']['release'] = True
                for bad in (dict(task='--help'), dict(board='other')):
                    with self.assertRaises(ValueError):
                        runway.release(cfg, pin | bad)
                cli.chmod(0o777)
                with self.assertRaises(ValueError):
                    runway.release(cfg, pin)
                call.assert_not_called()
