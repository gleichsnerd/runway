"""One disposable co-publication, not a runtime producer or authority adapter.

The J11 harness owns the lifecycle, independent pins, SQLite image and clock.
Only the harness may construct or update the head. A reader takes a trusted
in-process activation object, not a serialized stamp, database path or DTO.
The immutable image gives the retained readers one SQLite transaction; the
head fence then discards an in-flight result if its publication was superseded.
"""
import json
import sqlite3
import sys
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from threading import Lock
from uuid import uuid4


def _load_journal(stem):
    path = Path(__file__).resolve().with_name(stem + '.py')
    if path.is_symlink():
        raise ImportError('journal must be a package-local file', path=str(path))
    spec = spec_from_file_location(f'_runway_{stem}_{uuid4().hex}', path)
    module = module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses need the module during execution
    try:
        spec.loader.exec_module(module)
    finally:
        del sys.modules[spec.name]
    return module


dated = _load_journal('rc6_dated_journal')
request = _load_journal('rc6_request_journal')


@dataclass(frozen=True, slots=True)
class Activation:
    profile: str
    activation: str
    board: str  # Actual board key; the journal board field is its incarnation.
    incarnation: str
    project: str
    generation: int

    @property
    def stamp(self):
        return self.profile, self.activation, self.board, self.incarnation, self.project, self.generation


@dataclass(frozen=True, slots=True)
class Pin:
    # Activation stamp, source incarnation, publication, request revision,
    # dated base, dated head. These three revision axes are independent.
    stamp: tuple
    request_binding: tuple  # Constructor values, no mutable component instance retained.
    ref: tuple
    receipt_seq: int
    request_rows: tuple
    receipt_origin: tuple
    origins: tuple  # (request seq, board incarnation, project, lane, id, dated ingress revision or None)
    attempt: str
    dated_source: dated.Source
    dated_seals: tuple[tuple[int, str], ...]


@dataclass(frozen=True, slots=True)
class Witness:
    key: tuple[str, str, str, str]
    occurred_at: str


@dataclass(frozen=True, slots=True)
class Joined:
    resumed: Witness
    pickups: tuple[Witness, ...]


class FixtureHead:
    """Harness-owned in-memory head for one selected scope and source incarnation."""

    def __init__(self, authority: Activation, instance: str, clock):
        if (type(authority) is not Activation or not all(map(dated._identifier, (*authority.stamp[:5], instance)))
                or not request._natural(authority.generation, 1)):
            raise ValueError('invalid fixture enrollment')
        self._authority = authority
        self._scope = authority.stamp
        self._instance = instance
        self._clock = clock
        self._lock = Lock()
        self._revision = 0
        self._head: tuple[Pin, bytes] | None = None

    def publish(self, pin: Pin, image: bytes):
        """Atomically replace both constituents; not called by readback."""
        if type(pin) is not Pin or type(image) is not bytes or type(pin.stamp) is not tuple or len(pin.stamp) != 11:
            raise ValueError('invalid publication')
        src = pin.dated_source
        if (type(src) is not dated.Source or type(src.binding) is not dated.Binding
                or not _immutable((pin.stamp, pin.request_binding, pin.ref, pin.receipt_seq,
                                   pin.request_rows, pin.receipt_origin, pin.origins, pin.attempt,
                                   src.binding.profile, src.binding.board, src.binding.project,
                                   src.binding.generation, src.instance, src.base, src.head,
                                   src.expires_at, src.milestones, pin.dated_seals))):
            raise ValueError('publication is not deeply immutable')
        revision = pin.stamp[7]
        with self._lock:
            if type(revision) is not int or revision <= self._revision:
                raise ValueError('publication revision did not advance')
            self._revision = revision
            self._head = (pin, image)

    def withdraw(self):
        with self._lock:
            self._revision += 1
            self._head = None

    def capture(self):
        """Harness inspection only; gives no readback authority."""
        with self._lock:
            return self._head

    def read(self, authority: Activation | None) -> Joined | None:
        if authority is not self._authority or authority.stamp != self._scope:
            return None
        with self._lock:
            revision, head = self._revision, self._head
        if head is None:
            return None
        pin, image = head
        try:
            now = dated._utc(self._clock())
            result, expiry = _verify(pin, image, self._scope, self._instance, revision, now)
            recaptured_at = dated._utc(self._clock())
        except (sqlite3.Error, ValueError, TypeError, AttributeError, OverflowError, RecursionError):
            return None
        # Linearize at this recapture. No retries, last-good state or separate
        # current read on either constituent. Withdrawals also advance the fence.
        with self._lock:
            if (self._revision != revision or self._head is not head
                    or not now <= recaptured_at < expiry):
                return None
            return result


# Whole scoped capture, including receipts independently of the request
# revision (a submit can advance receipt sequence without advancing authority).
_REQUEST_QUERIES = (
    'SELECT * FROM authority ORDER BY slot',
    'SELECT * FROM coverage ORDER BY slot',
    'SELECT * FROM requests ORDER BY board, project, card, request, episode',
    'SELECT * FROM receipts ORDER BY seq',
    'SELECT * FROM work ORDER BY seq',
    'SELECT * FROM card_observations ORDER BY rowid',
    'SELECT * FROM interval_associations ORDER BY rowid',
    'SELECT * FROM card_coverage ORDER BY slot',
)


def _require(ok):
    if not ok:
        raise ValueError('invalid joined checkpoint')


def _immutable(value):
    if type(value) is tuple:
        return all(map(_immutable, value))
    return value is None or type(value) in (int, str)


def _verify(pin, image, scope, instance, revision, now):
    profile, _, _, incarnation, project, generation = scope
    binding = dated.Binding(profile, incarnation, project, generation)
    src = dated._selected(binding, (pin.dated_source,), now)
    expected_seals = dated._expected(pin.dated_seals, src, now)
    req_binding, ref = request.Binding(*pin.request_binding), request.Ref(*pin.ref)
    req_head = pin.stamp[8]
    _require(pin.stamp == (*scope, instance, revision, req_head, src.base, src.head)
             and type(pin.stamp[5]) is int and all(type(n) is int for n in pin.stamp[7:])
             and 0 < req_head and src.instance == instance
             and type(req_binding.generation) is int
             and binding == dated.Binding(req_binding.profile, req_binding.board,
                                          req_binding.project, req_binding.generation)
             and request._natural(pin.receipt_seq, 1) and pin.receipt_seq <= req_head
             and dated._identifier(pin.attempt))
    with closing(sqlite3.connect(':memory:')) as db:
        db.deserialize(image)
        db.execute('PRAGMA trusted_schema = OFF')
        db.execute('PRAGMA query_only = ON')
        db.execute('BEGIN')
        _require(db.execute('SELECT stamp FROM checkpoint').fetchall() == [(json.dumps(pin.stamp),)])
        _require(db.execute('SELECT wire FROM receipt_origin').fetchall() == [(json.dumps(pin.receipt_origin),)])
        _require(tuple(db.execute('SELECT * FROM origin_map ORDER BY seq')) == pin.origins)
        captured = tuple(tuple(db.execute(query)) for query in _REQUEST_QUERIES)
        _require(captured == pin.request_rows)
        journal = request.Journal(db, req_binding, lambda: int(now.timestamp()))
        # These pinned component internals take the already-open transaction.
        # Neither public component entry point is permitted to take a fresh cut.
        snapshot = journal._snapshot()
        _require(snapshot is not None and snapshot.revision == req_head)
        outcome = journal._reply(snapshot, ref)
        _require(outcome.send == 'Sent' and outcome.work == 'Resumed'
                 and outcome.receipt is not None and outcome.receipt.seq == pin.receipt_seq)
        current = journal._bound(snapshot, outcome.receipt)
        _require(current is not None)
        batch = dated._read(db, src, now, expected_seals)
        result = _join(pin, ref, captured[4], outcome.receipt.committed_at, current, batch)
    expiry = min(dated._utc(src.expires_at), dated._utc(batch.valid_until),
                 datetime.fromtimestamp(req_binding.expires, now.tzinfo))
    return result, expiry


def _join(pin, ref, work_rows, committed_at, current, batch):
    _require(len(pin.origins) == 3)
    clear, claim, bind = pin.origins
    scope = ref.key[:2]
    _require(all(len(o) == 6 and o[1:3] == scope and dated._identifier(o[4]) for o in pin.origins)
             and len({o[1:5] for o in pin.origins}) == 3
             and all(request._natural(o[0], 1) for o in pin.origins)
             and pin.receipt_seq < clear[0] < claim[0] < bind[0]
             and clear[3] == 'request' and clear[5] is None
             and claim[3] == bind[3] == 'pickup'
             and request._natural(claim[5]) and request._natural(bind[5])
             and claim[5] == batch.source.base < bind[5] == batch.source.head)
    # The historical association is from the producer's pre-commit blocked
    # capture; it is not inferred from the current request copy or card status.
    origin = pin.receipt_origin
    _require(len(origin) == 12 and dated._identifier(origin[9])
             and request._natural(origin[4], 1) and origin[4] < pin.receipt_seq
             and origin == (*ref.key[:3], ref.generation, origin[4], ref.owner, ref.owner_version,
                            *ref.key[3:], origin[9], pin.receipt_seq, clear[0]))
    work = {row[0]: row for row in work_rows}
    _require(all(o[0] in work for o in pin.origins))
    clear_row, claim_row, bind_row = (work[o[0]] for o in pin.origins)
    _require(clear_row[1:8] == (*ref.key[:3], 'clear', *ref.key[3:], pin.receipt_seq)
             and clear_row[9] == ref.owner
             and claim_row[1:5] == (*ref.key[:3], 'claim') and claim_row[9] == ref.owner
             and bind_row[1:5] == (*ref.key[:3], 'worker_bound')
             and current.seq == bind[0] and current.claim_seq == claim[0]
             and current.receipt_seq == pin.receipt_seq)
    pairs = {(r.board, r.project, r.stream, r.event_id): r
             for r in batch.records if r.stream == 'pickup'}
    _require(pairs.keys() == {claim[1:5], bind[1:5]})
    claimed, bound = pairs[claim[1:5]], pairs[bind[1:5]]
    for record, mapping, work_row, kind in ((claimed, claim, claim_row, 'claim'),
                                            (bound, bind, bind_row, 'worker_bound')):
        _require(record.kind == kind and record.task == ref.card and record.ingest_revision == mapping[5]
                 and dict(record.payload) == {'owner': ref.owner, 'attempt': pin.attempt}
                 and request._natural(work_row[-1])
                 and int(dated._utc(record.occurred_at).timestamp()) == work_row[-1])
    _require(claimed.position < bound.position)
    # Times corroborate the existing sequence and position, never replace them.
    # Receipt time is validated by _reply and both pickup times above. Allow
    # same-second steps; a missing or invalid clear time cannot be substituted.
    clear_at = clear_row[-1]
    _require(request._natural(clear_at) and committed_at <= clear_at <= claim_row[-1] <= bind_row[-1])
    witness = Witness(bind[1:5], bound.occurred_at)
    return Joined(witness, (witness,))
