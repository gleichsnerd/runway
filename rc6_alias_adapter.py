"""Ticket-free alias reads for a closed, quiescent disposable SQLite pair.

The trusted fixture owner captures the pair's scope, file identities and
committed revision independently of lookup. The owner keeps both files closed
and stable; immutable SQLite opens are not a lock or a writer/recovery protocol.
No live source, write permission, or publication authority is provided here.
"""

from collections.abc import Callable
from contextlib import closing, contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import re
import sqlite3
import stat


NO_MATCH = 'No match'
_KEY = re.compile(r'[A-Z]{2,8}')
_ALIAS = re.compile(r'([A-Z]{2,8})-([1-9][0-9]{0,18})')
_STAMP = re.compile(r'[a-f0-9]{32}')
_NATIVE_ID = re.compile(r'[A-Za-z0-9._~-]+')
_INVALID_TEXT = re.compile(r'[\x00\ud800-\udfff]')
_SQLITE_ROLLBACK = b'SQLite format 3\x00'
_MAX_NUMBER = (1 << 63) - 1


@dataclass(frozen=True)
class Scope:
    domain: str
    profile: str
    project: str
    board: str
    incarnation: str
    workspace: str


@dataclass(frozen=True)
class FilePin:
    path: str  # Canonical absolute path, never supplied by a lookup caller.
    identity: tuple[int, int, int, int, int]  # dev, ino, size, mtime_ns, ctime_ns


@dataclass(frozen=True)
class Pair:
    scope: Scope
    revision: str
    native: FilePin
    journal: FilePin


@dataclass(frozen=True)
class Frame:
    scope: Scope
    ref: str
    generation: int
    view_epoch: int
    expires_at: int
    readable: bool  # True attests a complete current enrolled/readable selection.
    pair: Pair


class _Unavailable(Exception):
    pass


def _text(value):
    return type(value) is str and bool(value.strip()) and _INVALID_TEXT.search(value) is None


def _stamp(value):
    return type(value) is str and _STAMP.fullmatch(value) is not None


def _parse(token):
    match = _ALIAS.fullmatch(token) if type(token) is str else None
    if match is not None and (number := int(match[2])) <= _MAX_NUMBER:
        return match[1], number
    return None


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _valid_pin(pin):
    return (type(pin) is FilePin and _text(pin.path)
            and type(pin.identity) is tuple and len(pin.identity) == 5
            and all(type(part) is int for part in pin.identity))


def _valid_scope(scope):
    if type(scope) is not Scope or not all(map(_text, (
            scope.domain, scope.profile, scope.project, scope.board, scope.incarnation, scope.workspace))):
        return False
    path = Path(scope.workspace)
    return path.anchor == '/' and str(path) == scope.workspace and '..' not in path.parts


def _valid_frame(frame, ref, generation, view_epoch):
    return (type(frame) is Frame and frame.readable is True and _valid_scope(frame.scope)
            and _text(frame.ref) and frame.ref == ref
            and type(frame.generation) is int and frame.generation == generation
            and type(frame.view_epoch) is int and frame.view_epoch == view_epoch
            and type(frame.expires_at) is int and type(frame.pair) is Pair
            and _valid_scope(frame.pair.scope) and frame.pair.scope == frame.scope
            and _stamp(frame.pair.revision) and _valid_pin(frame.pair.native)
            and _valid_pin(frame.pair.journal))


def _pinned_path(pin):
    path = Path(pin.path)
    if not path.is_absolute() or str(path.resolve(strict=True)) != pin.path:
        raise _Unavailable
    info = path.stat()
    if (not stat.S_ISREG(info.st_mode) or _identity(info) != pin.identity
            or any(os.path.lexists(pin.path + suffix) for suffix in ('-wal', '-shm', '-journal'))):
        raise _Unavailable
    return path


@contextmanager
def _open(path, tables, revision):
    # Immutable is only valid for the producer's sealed fixture and prevents
    # SQLite from creating sidecars. Explicitly refuse non-rollback headers.
    with path.open('rb') as source:
        header = source.read(20)
    if len(header) != 20 or header[:16] != _SQLITE_ROLLBACK or header[18:20] != b'\x01\x01':
        raise _Unavailable
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True, timeout=0)) as db:
        db.execute('PRAGMA query_only = ON')
        db.execute('PRAGMA trusted_schema = OFF')
        if db.execute('PRAGMA query_only').fetchone() != (1,):
            raise _Unavailable
        for table in tables:
            if db.execute('SELECT type FROM main.sqlite_schema WHERE name = ?', (table,)).fetchall() != [('table',)]:
                raise _Unavailable
        if db.execute('SELECT slot, stamp FROM main.head').fetchall() != [(1, revision)]:
            raise _Unavailable
        yield db


def _check_registration_keys(db):
    # Prove that no other registration can claim this project, alias key or
    # board incarnation without reading other projects' rows.
    required = {('domain', 'project'), ('domain', 'key'), ('domain', 'board', 'incarnation')}
    indexes = db.execute('''SELECT name FROM pragma_index_list('projects', 'main')
        WHERE "unique" = 1 AND partial = 0''')
    for name, in indexes:
        columns = db.execute('''SELECT name, coll FROM pragma_index_xinfo(?, 'main')
            WHERE "key" = 1 ORDER BY seqno''', (name,)).fetchall()
        if all(collation == 'BINARY' for _, collation in columns):
            required.discard(tuple(column for column, _ in columns))
    if required:
        raise _Unavailable


def _registry(db, scope):
    _check_registration_keys(db)
    rows = db.execute('''SELECT key, high_water, retired FROM main.projects
        WHERE domain = ? COLLATE BINARY AND project = ? COLLATE BINARY
          AND board = ? COLLATE BINARY AND incarnation = ? COLLATE BINARY''',
                      (scope.domain, scope.project, scope.board, scope.incarnation)).fetchall()
    if len(rows) != 1:
        raise _Unavailable
    key, high_water, retired = rows[0]
    if (type(key) is not str or not _KEY.fullmatch(key) or type(retired) is not int or retired != 0
            or type(high_water) is not int or not 0 <= high_water <= _MAX_NUMBER):
        raise _Unavailable
    cards = {}
    ordered = []
    issued = db.execute('''SELECT number, native_id, card_stamp, state FROM main.issued
        WHERE domain = ? COLLATE BINARY AND project = ? COLLATE BINARY
        ORDER BY number''', (scope.domain, scope.project))
    for expected, (number, native_id, stamp, state) in enumerate(issued, 1):
        if (type(number) is not int or number != expected or not _text(native_id)
                or _parse(native_id) or native_id in cards or not _stamp(stamp)
                or state not in ('active', 'archived', 'deleted')):
            raise _Unavailable
        cards[native_id] = stamp if state != 'deleted' else None
        ordered.append((native_id, state))
    if len(ordered) != high_water:
        raise _Unavailable
    return key, ordered, cards


def _read(pair, token, parsed):
    journal = _pinned_path(pair.journal)
    native = _pinned_path(pair.native)
    if pair.native.identity[:2] == pair.journal.identity[:2]:
        raise _Unavailable
    with _open(journal, ('head', 'projects', 'issued'), pair.revision) as db:
        key, ordered, cards = _registry(db, pair.scope)
    requested_key, number = parsed
    if requested_key != key or number > len(ordered):
        return NO_MATCH
    native_id, state = ordered[number - 1]
    if state != 'active':
        return NO_MATCH
    scope = pair.scope.domain, pair.scope.project
    with _open(native, ('head', 'cards'), pair.revision) as db:
        rows = db.execute('''SELECT native_id, stamp FROM main.cards
            WHERE domain = ? COLLATE BINARY AND project = ? COLLATE BINARY''', scope).fetchall()
        if (len(rows) != sum(stamp is not None for stamp in cards.values())
                or len(dict(rows)) != len(rows)
                or any(cards.get(card) != stamp or not _stamp(stamp) for card, stamp in rows)):
            raise _Unavailable
        links = db.execute('''SELECT link FROM main.cards
            WHERE domain = ? COLLATE BINARY AND project = ? COLLATE BINARY
              AND native_id = ? COLLATE BINARY AND stamp = ? COLLATE BINARY''',
                           (*scope, native_id, cards[native_id])).fetchall()
    # The disposable issuer's only supported internal route; do not normalize,
    # percent-decode or synthesize a replacement for the original stored link.
    if (not _NATIVE_ID.fullmatch(native_id) or native_id in ('.', '..')
            or links != [(f'/native/{native_id}',)]):
        raise _Unavailable
    return token, native_id, links[0][0]


class AliasJournalReader:
    """Resolve intent against two fresh captures, with no cache or fallback.

    The no-argument capture is a trusted, atomic selection source, not a request
    parser. It advances generation on authority changes and never reuses a view
    epoch, including A→B→A in the same inventory. The clock is nondecreasing in
    the lease's time domain. Later publication must independently recheck its
    own fence; this reader only fences the synchronous return.
    """

    def __init__(self, capture: Callable[[], Frame | None], clock: Callable[[], int]):
        self._capture = capture
        self._clock = clock

    def _call(self, callback):
        try:
            return callback()
        except Exception:
            raise _Unavailable from None

    def lookup(self, ref, generation, token, *, view_epoch=None):
        """Return (alias, native_id, original_link), or neutral No match."""
        parsed = _parse(token)
        if (parsed is None or not _text(ref) or type(generation) is not int or generation <= 0
                or type(view_epoch) is not int or view_epoch <= 0):
            return NO_MATCH
        try:
            started = self._call(self._clock)
            frame = self._call(self._capture)
            now = self._call(self._clock)
            if (not _valid_frame(frame, ref, generation, view_epoch) or type(started) is not int
                    or type(now) is not int or not 0 <= started <= now < frame.expires_at):
                return NO_MATCH
            result = _read(frame.pair, token, parsed)
            current = self._call(self._capture)
            if not _valid_frame(current, ref, generation, view_epoch) or current != frame:
                return NO_MATCH
            _pinned_path(frame.pair.journal)
            _pinned_path(frame.pair.native)
            finished = self._call(self._clock)
            if type(finished) is int and now <= finished < frame.expires_at:
                return result
        except (_Unavailable, OSError, RuntimeError, ValueError, sqlite3.Error):
            pass
        return NO_MATCH


def match_reply(result, ref, generation, epoch):
    """Map a fenced match to the selected view's wire envelope."""
    alias, native_id, link = result
    return dict(alias=dict(state='match', alias=alias, native_id=native_id, link=link),
                ref=ref, generation=generation, epoch=epoch)
