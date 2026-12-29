"""Isolated, read-only selector for one trusted owner (synthetic RC6 slice).

Only the coordinator may supply the active profile and complete snapshot. The
snapshot is evidence, not a client DTO; these checks do not establish its
provenance. ``readable`` is synthetic exact-scope read evidence, not a new ACL.
No board access, project payloads, authorization grants or persistence here.
"""

from dataclasses import dataclass
from hashlib import sha256
import json
from uuid import uuid4


@dataclass(frozen=True)
class Scope:
    profile: str
    project: str
    board: str


@dataclass(frozen=True)
class Enrollment:
    scope: Scope
    title: str
    mode: str


@dataclass(frozen=True)
class Snapshot:
    """Complete enrollment/read inventories attested for one profile and check.

    A check requires issuance at or after its start and uses the half-open
    validity window [issued_at, expires_at) on the selector's trusted clock.
    """

    profile: str
    complete: bool
    issued_at: int
    expires_at: int
    enrolled: tuple[Enrollment, ...]
    readable: tuple[Scope, ...]


@dataclass(frozen=True)
class View:
    status: str


@dataclass(frozen=True)
class Option:
    ref: str
    title: str
    mode: str


@dataclass(frozen=True)
class ReadyView(View):
    portfolio_ref: str
    options: tuple[Option, ...]
    selected: Option | None


_UNAVAILABLE = View('unavailable')
_PENDING = View('pending')
_EMPTY = View('empty')
_MODES = ('observe-only', 'managed')
_RECALL = object()


def _recall_key(scope):
    # An opaque session preference, not a selection ref or an access grant.
    return sha256(json.dumps((scope.profile, scope.project, scope.board)).encode('ascii')).digest()


def _text(value):
    return type(value) is str and bool(value.strip())


def _scope(scope, profile):
    return (type(scope) is Scope and all(_text(value) for value in
            (scope.profile, scope.project, scope.board)) and scope.profile == profile)


def _eligible(snapshot, profile, started, now):
    """Return a complete allowlist or None for unresolved/incoherent evidence."""
    if (type(snapshot) is not Snapshot or type(snapshot.profile) is not str
            or snapshot.profile != profile or snapshot.complete is not True
            or any(type(t) is not int for t in (snapshot.issued_at, snapshot.expires_at))
            or not started <= snapshot.issued_at <= now < snapshot.expires_at
            or type(snapshot.enrolled) is not tuple or type(snapshot.readable) is not tuple):
        return None

    readable = set()
    for scope in snapshot.readable:
        if not _scope(scope, profile) or scope in readable:
            return None
        readable.add(scope)
    enrolled = {}
    for row in snapshot.enrolled:
        if (type(row) is not Enrollment or not _scope(row.scope, profile)
                or not _text(row.title) or type(row.mode) is not str or row.mode not in _MODES
                or row.scope in enrolled):
            return None
        enrolled[row.scope] = row

    # A binding must resolve in both directions. Inconsistent evidence is not
    # an empty set, nor may a valid-looking subset of it be shown as Portfolio.
    pairs = readable | enrolled.keys()
    if (len({scope.project for scope in pairs}) != len(pairs)
            or len({scope.board for scope in pairs}) != len(pairs)):
        return None
    return tuple(row for scope, row in enrolled.items() if scope in readable)


def _ready(eligible, selected_scope):
    portfolio_ref = uuid4().hex
    refs = {portfolio_ref: None}
    options = []
    selected = None
    for row in eligible:
        option = Option(uuid4().hex, row.title, row.mode)
        refs[option.ref] = row.scope
        options.append(option)
        if row.scope == selected_scope:
            selected = option
    return ReadyView('portfolio' if selected is None else 'project',
                     portfolio_ref, tuple(options), selected), refs


class Selector:
    """A session with serialized events and an injected nondecreasing int clock.

    Dispatch each synthetic check with the ticket returned by its initiating
    event. Only that ticket can deliver a result; callers must not re-tag old
    work. Use view() at publication, not a previously obtained view object.
    """

    def __init__(self, clock):
        self._clock = clock
        self._profile = None
        self._preferences = {}
        self._clear()

    def activate(self, profile):
        """Activate the trusted profile and start with a neutral view."""
        self._profile = profile if _text(profile) else None
        return self._begin()

    def refresh(self):
        """Start a fresh check of the current profile with no visible project state."""
        return self._begin()

    def invalidate(self):
        """Drop the current view and pending response without granting or saving anything."""
        self._clear()

    def _begin(self, intent=_RECALL):
        self._clear()
        if self._profile is None:
            return None
        ticket = object()
        self._pending = (ticket, self._clock(), intent)
        self._view = _PENDING
        return ticket

    def _clear(self):
        self._pending = None
        self._view = _UNAVAILABLE
        self._expires = None
        self._refs = {}

    def select(self, ref):
        """Accept only a ref from the most recently validated view; recheck on Apply."""
        self.view()  # Expire the old ref map before attempting resolution.
        if type(ref) is not str or ref not in self._refs:
            self._clear()
            return None
        return self._begin(self._refs[ref])

    def view(self):
        if self._expires is not None and self._clock() >= self._expires:
            self._clear()
        return self._view

    def complete(self, ticket, snapshot):
        """Consume the exact outstanding ticket; return False without leaking evidence."""
        if self._pending is None or self._pending[0] is not ticket:
            return False
        _, started, intent = self._pending
        self._clear()
        eligible = _eligible(snapshot, self._profile, started, self._clock())
        if eligible is None:
            return False
        scopes = {row.scope for row in eligible}
        remembered = self._preferences.get(self._profile)
        recalled = (next((scope for scope in scopes if _recall_key(scope) == remembered), None)
                    if remembered is not None else None)
        rejected = intent is not _RECALL and intent is not None and intent not in scopes
        if rejected:
            new_preference = remembered if recalled is not None else None
        else:
            selected_scope = recalled if intent is _RECALL else intent
            new_preference = _recall_key(selected_scope) if selected_scope is not None else None
            view, refs = _ready(eligible, selected_scope) if eligible else (_EMPTY, {})

        # Neither preference changes nor view publication may outlive the lease.
        if self._clock() >= snapshot.expires_at:
            return False
        if new_preference is None:
            self._preferences.pop(self._profile, None)
        else:
            self._preferences[self._profile] = new_preference
        if rejected:
            return False
        self._view, self._refs, self._expires = view, refs, snapshot.expires_at
        return True
