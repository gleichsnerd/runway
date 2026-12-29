"""Bounded RC6 component: an injected disposable SQLite connection only.

The fixture owns the schema, coverage, lifecycle, and clock. It never reuses
selection generations or exact request episodes, and advances the displayed
owner version on authority-changing edits (including owner ABA). Its source
revision and receipt IDs share one order, allocated under the SQLite writer
lock. Times are data, not ordering keys. This module neither opens a database
nor acts on a board, worker, or runtime.

The seals are trusted fixture assertions, not independent provenance. The
lifecycle producer separately publishes the current card and its request-to-
interval associations in the same capture. The producer must never recycle
blocked intervals, must report remaining blocks, and must record invalidation
with any change that breaks the clear-to-bind lineage.
"""

import json
import sqlite3
from dataclasses import dataclass
from urllib.parse import quote


@dataclass(frozen=True)
class Binding:
    profile: str
    board: str
    project: str
    generation: int
    expires: int


@dataclass(frozen=True)
class Ref:
    """Exact in-process intent reference; not an authorization grant."""

    board: str
    project: str
    card: str
    request: str
    episode: str
    owner: str
    owner_version: int
    generation: int

    @property
    def key(self):
        return self.board, self.project, self.card, self.request, self.episode


@dataclass(frozen=True)
class Entry:
    ref: Ref
    requester: str
    recipient: str
    question: str
    opened_at: int | None


@dataclass(frozen=True)
class Partition:
    status: str = 'Unknown'
    count: int | None = None
    rows: tuple[Entry, ...] = ()


@dataclass(frozen=True)
class Receipt:
    seq: int
    board: str
    project: str
    card: str
    request: str
    episode: str
    sender: str
    owner: str
    owner_version: int
    text: str
    committed_at: int


@dataclass(frozen=True)
class Outcome:
    send: str = 'Unavailable'
    work: str = 'Unconfirmed'
    receipt: Receipt | None = None
    resumed_at: int | None = None
    link: str | None = None


@dataclass(frozen=True)
class _Request:
    board: str
    project: str
    card: str
    request: str
    episode: str
    requester: str
    recipient: str
    question: str
    opened_at: int | None
    state: str
    owner: str
    owner_version: int
    prerequisites: int | None
    holds: int | None
    blocked: int | None  # Legacy request copy; covered, but not lifecycle evidence.

    def ref(self, generation):
        return Ref(self.board, self.project, self.card, self.request, self.episode,
                   self.owner, self.owner_version, generation)

    def valid(self):
        return (_words(self.board, self.project, self.card, self.request, self.episode,
                       self.requester, self.recipient, self.question, self.owner)
                and _natural(self.owner_version, 1)
                and self.state in ('open', 'resolved', 'withdrawn')
                and all(flag in (0, 1, None) for flag in (self.prerequisites, self.holds, self.blocked)))


@dataclass(frozen=True)
class _Snapshot:
    now: int
    revision: int
    can_reply: bool
    rows: tuple[_Request, ...]
    work_seal: str


@dataclass(frozen=True)
class _Card:
    stamp: tuple[str, str, str, int, int, str, int]
    status: str
    interval: str | None
    association_seal: str


@dataclass(frozen=True)
class _Event:
    seq: int
    card: str
    kind: str
    request: str | None
    episode: str | None
    receipt_seq: int | None
    run: str | None
    owner: str | None
    claim_seq: int | None
    at: int | None


def _natural(value, minimum=0):
    return type(value) is int and value >= minimum


def _words(*values):
    return all(type(value) is str and value.strip() for value in values)


class Journal:
    """Consumes a dedicated fixture connection with default SQLite row handling.

    The caller owns connection lifetime and must not share a connection across
    concurrent calls. Other fixture connections serialize writes with SQLite.
    No automatic retry: ambiguous writes return Unconfirmed, readback is read-only.
    """

    def __init__(self, db, binding, clock):
        self._db = db
        self._binding = binding
        self._clock = clock

    def _run(self, operation, fallback, *, write=False):
        started = False
        try:
            if self._db.in_transaction:
                return fallback
            self._db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            started = True
            result = operation(self._snapshot())
            self._db.execute('COMMIT')
            return result
        except (sqlite3.Error, UnicodeError, OverflowError):
            return fallback
        finally:
            if started and self._db.in_transaction:
                try:
                    self._db.execute('ROLLBACK')
                except sqlite3.Error:
                    # Do not claim a result or start another attempt on a bad connection.
                    pass

    def _snapshot(self):
        b = self._binding
        now = self._clock()
        if (type(b) is not Binding or not _words(b.profile, b.board, b.project)
                or not _natural(b.generation, 1) or not _natural(b.expires, 1)
                or not _natural(now) or now >= b.expires):
            return None
        binding = (b.profile, b.board, b.project, b.generation)
        authority = self._db.execute('''SELECT profile, board, project, generation, expires,
            enrolled, readable, reply_grant, revision FROM authority WHERE slot = 1''').fetchone()
        if authority is None or authority[:7] != (*binding, b.expires, 1, 1):
            return None
        grant, revision = authority[7:]
        checkpoint = self._db.execute('''SELECT profile, board, project, generation, revision,
            members, work_members FROM coverage WHERE slot = 1''').fetchone()
        if not _natural(revision, 1) or checkpoint is None or checkpoint[:5] != (*binding, revision):
            return None
        rows = self._db.execute('''SELECT board, project, card, request, episode, requester,
            recipient, question, opened_at, state, owner, owner_version, prerequisites, holds, blocked
            FROM requests WHERE board = ? AND project = ? ORDER BY card, request, episode''',
                                (b.board, b.project)).fetchall()
        # Coverage is an explicit trusted producer seal, never inferred from row count.
        if checkpoint[5] != json.dumps(rows):
            return None
        requests = tuple(_Request(*row) for row in rows)
        if any(not row.valid() for row in requests):
            return None
        return _Snapshot(now, revision, grant == 1, requests, checkpoint[6])

    def needs_you(self):
        return self._run(self._list, Partition())

    def _list(self, snapshot):
        if snapshot is None:
            return Partition()
        b = self._binding
        rows = tuple(Entry(row.ref(b.generation), row.requester, row.recipient, row.question,
                           row.opened_at if _natural(row.opened_at) and row.opened_at <= snapshot.now else None)
                     for row in snapshot.rows if row.state == 'open' and row.recipient == b.profile)
        return Partition('Complete', len(rows), rows)

    def readback(self, ref):
        return self._run(lambda snap: self._reply(snap, ref), Outcome())

    def submit(self, ref, text):
        if not _words(text):
            return Outcome('Not sent')
        return self._run(lambda snap: self._reply(snap, ref, text), Outcome('Unconfirmed'), write=True)

    def _current_card(self, snapshot, ref):
        # Independent of request coverage: missing card proof does not hide a readable receipt.
        b = self._binding
        coverage = self._db.execute('''SELECT profile, board, project, generation, revision,
            card_members, interval_members FROM card_coverage WHERE slot = 1''').fetchone()
        if coverage is None or coverage[:5] != (b.profile, b.board, b.project, b.generation,
                                                snapshot.revision):
            return None
        rows = self._db.execute('''SELECT board, project, card, generation, revision, owner,
            owner_version, status, interval FROM card_observations
            WHERE (board, project) = (?, ?) ORDER BY rowid''', (b.board, b.project)).fetchall()
        if json.dumps(rows) != coverage[5]:
            return None
        target = [row for row in rows if row[2] == ref.card]
        stamp = (ref.board, ref.project, ref.card, b.generation, snapshot.revision,
                 ref.owner, ref.owner_version)
        if len(target) != 1 or target[0][:7] != stamp:
            return None
        status, interval = target[0][7:]
        if status == 'blocked':
            if interval is not None and not _words(interval):
                return None
        elif status not in ('ready', 'running') or interval is not None:
            return None
        return _Card(stamp, status, interval, coverage[6])

    def _associated(self, card, ref):
        if card is None or card.status != 'blocked' or card.interval is None:
            return False
        rows = self._db.execute('''SELECT board, project, card, generation, revision, owner,
            owner_version, request, episode, interval FROM interval_associations
            WHERE (board, project) = (?, ?) ORDER BY rowid''', ref.key[:2]).fetchall()
        if json.dumps(rows) != card.association_seal:
            return False
        exact = [row for row in rows if row[2] == ref.card and row[7:9] == ref.key[3:]]
        # Check uniqueness before testing the stamp or interval: no picking a favorable row.
        return exact == [(*card.stamp, ref.request, ref.episode, card.interval)]

    def _reply(self, snapshot, ref, text=None):
        if snapshot is None or type(ref) is not Ref:
            return Outcome()
        b = self._binding
        if ((ref.board, ref.project) != (b.board, b.project)
                or not _words(*ref.key, ref.owner) or not _natural(ref.owner_version, 1)
                or type(ref.generation) is not int or ref.generation != b.generation):
            return Outcome()
        target = next((row for row in snapshot.rows if row.ref(b.generation) == ref
                       and row.recipient == b.profile), None)
        if target is None:
            return Outcome()
        card = self._current_card(snapshot, ref)
        work = 'Still blocked' if card is not None and card.status == 'blocked' else 'Unconfirmed'
        if text is not None and (not snapshot.can_reply or target.state == 'withdrawn'):
            return Outcome('Not sent', work)
        saved = self._db.execute('''SELECT seq, board, project, card, request, episode,
            sender, owner, owner_version, text, committed_at FROM receipts
            WHERE (board, project, card, request, episode) = (?, ?, ?, ?, ?)''', ref.key).fetchone()
        if saved is not None:
            receipt = Receipt(*saved)
            if (receipt.sender, receipt.owner, receipt.owner_version) != (b.profile, ref.owner, ref.owner_version):
                return Outcome()
            if not _natural(receipt.committed_at) or receipt.committed_at > snapshot.now:
                return Outcome('Unconfirmed', work)
            if text is not None and text != receipt.text:
                return Outcome('Not sent', work)
            if target.state == 'resolved' and card is not None and card.status == 'running':
                bound = self._bound(snapshot, receipt)
                if bound is not None:
                    # A fixture identifier, not a registered or navigable product route.
                    segments = (receipt.board, receipt.project, receipt.card, bound.run)
                    link = 'fixture://work/' + '/'.join(
                        part.replace('.', '%2E') if part in ('.', '..') else quote(part, safe='')
                        for part in segments)
                    return Outcome('Sent', 'Resumed', receipt, bound.at, link)
            return Outcome('Sent', work, receipt)
        if (text is None or target.state != 'open'
                or (target.prerequisites, target.holds) != (1, 1)
                or not self._associated(card, ref)):
            return Outcome('Not sent', work)
        latest = self._db.execute('SELECT coalesce(max(seq), 0) FROM receipts').fetchone()[0]
        receipt = Receipt(max(snapshot.revision, latest) + 1, *ref.key, b.profile, ref.owner,
                          ref.owner_version, text, snapshot.now)
        self._db.execute('''INSERT INTO receipts
            (seq, board, project, card, request, episode, sender, owner, owner_version, text, committed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                         (receipt.seq, *ref.key, b.profile, ref.owner, ref.owner_version, text, snapshot.now))
        return Outcome('Sent', work, receipt)

    def _bound(self, snapshot, receipt):
        rows = self._db.execute('''SELECT seq, card, kind, request, episode, receipt_seq,
            run, owner, claim_seq, at FROM work WHERE board = ? AND project = ? ORDER BY seq''',
                                (receipt.board, receipt.project)).fetchall()
        if json.dumps(rows) != snapshot.work_seal:
            return None
        events = tuple(_Event(*row) for row in rows)
        if any(not 0 < e.seq <= snapshot.revision or e.seq == receipt.seq for e in events):
            return None
        original = (receipt.card, receipt.request, receipt.episode)
        clears = [e for e in events if e.kind == 'clear'
                  and (e.receipt_seq == receipt.seq or (e.card, e.request, e.episode) == original)]
        if len(clears) != 1:
            return None
        clear = clears[0]
        if ((clear.card, clear.request, clear.episode, clear.receipt_seq, clear.owner)
                != (*original, receipt.seq, receipt.owner) or clear.seq <= receipt.seq):
            return None

        claims = {}
        bounds = {}
        ended = set()
        latest_claim = None
        for event in events:
            if event.card != receipt.card:
                continue
            kind, run = event.kind, event.run
            if kind in ('ready', 'clear'):
                continue
            if kind == 'invalidate':
                if event.seq > receipt.seq:
                    return None
                continue
            if not _words(run, event.owner):
                return None
            if kind == 'claim':
                if run in claims:
                    return None
                claims[run] = latest_claim = event
                continue
            claim = claims.get(run)
            if (claim is None or run in ended
                    or (event.claim_seq, event.owner) != (claim.seq, claim.owner)):
                return None
            if kind == 'end':
                ended.add(run)
            elif kind == 'worker_bound' and run not in bounds:
                bounds[run] = event
            else:
                return None

        current = [claim for run, claim in claims.items() if run not in ended]
        if len(current) != 1 or current[0] != latest_claim:
            return None
        claim = current[0]
        bound = bounds.get(claim.run)
        if (claim.owner != receipt.owner or bound is None
                or not clear.seq < claim.seq < bound.seq
                or not _natural(bound.at) or bound.at > snapshot.now):
            return None
        if bound.receipt_seq not in (None, receipt.seq):
            return None
        # Within the sealed partition, the sequence identifies the claim regardless of run label.
        if any(event.kind == 'worker_bound' and event.card != receipt.card
               and event.claim_seq == claim.seq for event in events):
            return None
        return bound
