"""Bounded, advisory continuity replay. Never enumerate live projects."""
import json
import sys

from .handoff import _unique
from .initiative_continuity import replay_fixture


def _freeze(value):
    if type(value) is list:
        return tuple(map(_freeze, value))
    if type(value) is dict:
        return {key: _freeze(item) for key, item in value.items()}
    return value


def inspect(raw):
    if len(raw.encode('utf-8')) > 65536:
        raise ValueError('oversize')
    data = json.loads(raw, object_pairs_hook=_unique)
    if type(data) is not dict or set(data) != {'scenario', 'cuts', 'at'}:
        raise ValueError('invalid envelope')
    return replay_fixture(**_freeze(data))


def setup(parser):
    parser.description = 'Check one synthetic initiative snapshot from stdin (64 KiB).'


def run(_args):
    try:
        report = inspect(sys.stdin.buffer.read(65537).decode('utf-8'))
        print(json.dumps(report, sort_keys=True, allow_nan=False))
    except (ValueError, RecursionError, TypeError, KeyError, IndexError):
        print(json.dumps(dict(advisory_only=True, runtime_attestation=False, reason='invalid-input')))
        raise SystemExit(2) from None
    if report['reason'] or not report['scopes'] or any(
            scope['status'] not in ('fixture_evaluated', 'fixture_known_empty')
            for scope in report['scopes']):
        raise SystemExit(2)
