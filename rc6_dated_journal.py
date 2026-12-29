"""Read-only acquisition of a disposable dated journal; no runtime provider."""
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path


# This fixture knows two lanes and three raw kinds. No status or milestone
# projection, no launch/completion inference, and no authority for other lanes.
_KINDS = {
    'status_observed': ('work', 'work-recorder', {'state'}),
    'claim': ('pickup', 'attempt-recorder', {'owner', 'attempt'}),
    'worker_bound': ('pickup', 'worker-recorder', {'owner', 'attempt'}),
}
_LANES = {'pickup', 'work'}
# The seal key is a SQLite INTEGER PRIMARY KEY, unlike JSON-only integers.
_SQLITE_REVISION_MAX = (1 << 63) - 1


@dataclass(frozen=True, slots=True)
class Binding:
    profile: str
    board: str
    project: str
    generation: int


@dataclass(frozen=True, slots=True)
class Source:
    binding: Binding
    instance: str
    base: int
    head: int
    expires_at: str
    milestones: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Record:
    board: str
    project: str
    stream: str
    event_id: str
    task: str
    kind: str
    actor: str
    position: int
    occurred_at: str
    ingest_revision: int
    payload: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class Batch:
    source: Source
    observed_at: str
    valid_until: str
    members: tuple[tuple[str, tuple[str, ...]], ...]
    coverage: tuple[tuple[str, int, tuple[str, ...]], ...]
    records: tuple[Record, ...]


def _require(check):
    if not check:
        raise ValueError('invalid journal acquisition')


def _identifier(value):
    return (type(value) is str and bool(value) and value == value.strip()
            and value.isprintable())


def _number(value):
    return type(value) is int and value >= 0


def _utc(value):
    _require(type(value) is str and re.fullmatch(
        r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z', value))
    return datetime.fromisoformat(value)


def _fields(value, keys):
    _require(type(value) is dict and value.keys() == set(keys.split()))
    return value


def _unique_ids(value, container):
    _require(type(value) is container and all(map(_identifier, value)))
    _require(len(set(value)) == len(value))
    return tuple(sorted(value))


def _object(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs))
    return result


def _load(raw):
    _require(type(raw) is str)
    return json.loads(raw, object_pairs_hook=_object)


def _selected(binding, candidates, now):
    _require(type(binding) is Binding and all(map(_identifier,
             (binding.profile, binding.board, binding.project))) and _number(binding.generation))
    _require(type(candidates) is tuple and len(candidates) == 1)
    source, = candidates
    _require(type(source) is Source and type(source.binding) is Binding
             and _number(source.binding.generation) and source.binding == binding
             and _identifier(source.instance) and _number(source.base) and _number(source.head)
             and source.base <= source.head <= _SQLITE_REVISION_MAX
             and now < _utc(source.expires_at))
    _unique_ids(source.milestones, tuple)
    return source


def _envelope(raw, source, revision, prior, now):
    manifest = _fields(_load(raw), 'schema source profile board project generation revision '
                                  'prior observed_at valid_until members coverage ingress_sha256')
    binding = source.binding
    identity = tuple(manifest[key] for key in
                     ('schema', 'source', 'profile', 'board', 'project', 'generation', 'revision', 'prior'))
    _require(all(map(_number, (manifest['schema'], manifest['generation'], manifest['revision'])))
             and (prior is None or _number(manifest['prior']))
             and identity == (1, source.instance, binding.profile, binding.board, binding.project,
                              binding.generation, revision, prior))
    observed = _utc(manifest['observed_at'])
    expires = _utc(manifest['valid_until'])
    _require(observed <= now and observed < expires and (revision != source.head or now < expires))
    members = manifest['members']
    _require(type(members) is dict and members.keys() == set(source.milestones))
    members = tuple((milestone, _unique_ids(ids, list)) for milestone, ids in sorted(members.items()))
    coverage = manifest['coverage']
    _require(type(coverage) is dict and coverage.keys() == _LANES)
    inventory = []
    for lane, cut in sorted(coverage.items()):
        _fields(cut, 'through ids')
        _require(_number(cut['through']) and cut['through'] == revision)
        inventory.append((lane, revision, _unique_ids(cut['ids'], list)))
    checksum = manifest['ingress_sha256']
    _require(type(checksum) is str and re.fullmatch(r'[0-9a-f]{64}', checksum))
    return identity, manifest['observed_at'], manifest['valid_until'], members, tuple(inventory), checksum


def _expected(seals, source, now):
    """Validate the independent wire expectation and freeze its typed values."""
    _require(type(seals) is tuple and len(seals) == source.head - source.base + 1)
    expected = []
    last_observed = None
    last_ids = {lane: set() for lane in _LANES}
    for revision, entry in enumerate(seals, source.base):
        _require(type(entry) is tuple and len(entry) == 2)
        key, raw = entry
        _require(_number(key) and key == revision)
        prior = None if revision == source.base else revision - 1
        envelope = _envelope(raw, source, revision, prior, now)
        _, observed, _, _, coverage, _ = envelope
        # Both timestamps are validated canonical UTC strings by _envelope.
        _require(last_observed is None or last_observed <= observed)
        last_observed = observed
        for lane, _, ids in coverage:
            _require(last_ids[lane].issubset(ids))
            last_ids[lane] = set(ids)
        expected.append((key, envelope))
    return tuple(expected)


def _record(raw, revision, binding, observed):
    row = _fields(_load(raw), 'board project stream event_id task kind actor position occurred_at payload')
    _require((row['board'], row['project']) == (binding.board, binding.project)
             and all(map(_identifier, (row['event_id'], row['task'], row['kind'])))
             and _number(row['position']) and _utc(row['occurred_at']) <= observed)
    _require(row['kind'] in _KINDS)
    stream, actor, fields = _KINDS[row['kind']]
    payload = row['payload']
    _require((row['stream'], row['actor']) == (stream, actor)
             and type(payload) is dict and payload.keys() == fields
             and all(map(_identifier, payload.values())))
    return Record(binding.board, binding.project, stream, row['event_id'], row['task'],
                  row['kind'], actor, row['position'], row['occurred_at'], revision,
                  tuple(sorted(payload.items())))


def _read(db, source, now, expected_seals):
    seals = db.execute('SELECT revision, envelope FROM journal_seal ORDER BY revision').fetchall()
    _require(len(seals) == len(expected_seals))
    ingress = {}
    for revision, raw in db.execute('SELECT ingest_revision, record FROM journal_ingress'):
        _require(_number(revision) and source.base <= revision <= source.head and type(raw) is str)
        ingress.setdefault(revision, []).append(raw)

    records = {}
    positions = set()
    prior = None
    for (revision, expected), (stored_revision, raw) in zip(expected_seals, seals):
        _require(_number(stored_revision) and stored_revision == revision)
        actual = _envelope(raw, source, revision, prior, now)
        _require(actual == expected)
        _, observed, expiry, members, coverage, checksum = actual
        observed_at = _utc(observed)
        prior = revision
        wire_rows = ingress.get(revision, ())
        # Verify the row text multiset, including replays, under the matched pin.
        wire_inventory = json.dumps(sorted(wire_rows), separators=(',', ':')).encode('ascii')
        _require(hashlib.sha256(wire_inventory).hexdigest() == checksum)
        for raw_record in wire_rows:
            row = _record(raw_record, revision, source.binding, observed_at)
            key = (row.stream, row.event_id)  # Board/project are already exact.
            if previous := records.get(key):
                _require(replace(row, ingest_revision=previous.ingest_revision) == previous)
            else:
                position = (row.task, row.position)
                _require(position not in positions)
                records[key] = row
                positions.add(position)
        expected = {(lane, event_id) for lane, _, ids in coverage for event_id in ids}
        _require(records.keys() == expected)
    return Batch(source, observed, expiry, members, coverage,
                 tuple(sorted(records.values(), key=lambda row: (row.ingest_revision, row.stream, row.event_id))))


def acquire(path: Path | str, *, binding: Binding, candidates: tuple[Source, ...], now: str,
            expected_seals: tuple[tuple[int, str], ...] | None = None) -> Batch | None:
    """Read only the exact cut independently pinned by disposable fixture setup.

    Setup supplies a disposable rollback-journal path, all eligible contenders
    for the requested project (including competing incarnations), its expected
    base/head, and the UTC reading time. The setup also supplies the ordered
    (revision, envelope JSON) pairs from its intended scenario, never from a
    readback or a writer result. Missing or invalid setup opens nothing. None
    means unavailable; a Batch can have explicitly empty inventories. This
    validates fixture evidence only and does not establish a runtime authority.
    """
    try:
        now = _utc(now)
        source = _selected(binding, candidates, now)
        expected = _expected(expected_seals, source, now)
        _require(isinstance(path, (Path, str)) and bool(str(path)) and '\x00' not in str(path))
        uri = Path(path).absolute().as_uri() + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True, timeout=0)) as db:
            db.execute('PRAGMA query_only = ON')
            db.execute('BEGIN')
            return _read(db, source, now, expected)
    except (OSError, ValueError, sqlite3.Error, RecursionError):
        return None
