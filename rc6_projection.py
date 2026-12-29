"""Read-only selector projection with optional sealed-fixture joins."""
from datetime import datetime
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import re
from stat import S_ISREG
import sys
from threading import Lock
from typing import NamedTuple
from uuid import uuid4


def _load_local(path, label):
    # The dashboard loader invokes a standalone API file, not a Python package.
    spec = spec_from_file_location(f'_runway_{label}_{uuid4().hex}', path)
    module = module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses need the module during execution
    try:
        spec.loader.exec_module(module)
    finally:
        del sys.modules[spec.name]
    return module


core = _load_local(Path(__file__).resolve().with_name('rc6_selector.py'), 'selector')


def _load_alias_reader():
    path = Path(__file__).resolve().with_name('rc6_alias_adapter.py')
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return None
    if not S_ISREG(mode):
        return None
    return _load_local(path, 'alias_adapter')


_alias_module = _load_alias_reader()
_joined_module = None
_joined_lock = Lock()


def _joined_verifier():
    """Resolve exact sibling types once per standalone projection module."""
    global _joined_module
    with _joined_lock:
        if _joined_module is None:
            path = Path(__file__).resolve().with_name('rc6_joined_checkpoint.py')
            if path.is_symlink():
                return None
            try:
                _joined_module = _load_local(path, 'joined_checkpoint')
            except (ImportError, OSError):
                # Optional verifier unavailable; never try another origin.
                return None
        return _joined_module


# Preserve exact correlation for the eventual JavaScript consumer.
MAX_VIEW_EPOCH = (1 << 53) - 1


def unavailable():
    return dict(version=1, state='unavailable', complete=False)


def _valid_activation(value):
    return type(value) is str and re.fullmatch('[0-9a-f]{32}', value) is not None


class _Lease(NamedTuple):
    generation: str
    expires_at: int
    portfolio_ref: str | None
    refs: dict[str, core.Enrollment]


class JoinedBinding(NamedTuple):
    """One server-owned disposable binding, never constructed from HTTP data."""
    ref: str
    generation: str  # Opaque selector lease generation, not a source revision.
    row: core.Enrollment
    authority: object  # The original FixtureHead Activation, including board incarnation.
    instance: str
    head: object


class SelectorProjection:
    """The source supplies (active coordinator, source revision, Snapshot, activation).

    The no-argument callback corroborates the committed activation and both
    inventories atomically. The disposable lifecycle owner supplies a fresh
    opaque stamp on every activation (including same-name reactivation); None
    means lost activation. The stamp stays stable across inventory changes.
    Source revision increases on activation, loss and each inventory change,
    including transitions between reads. One projection serves one lifecycle
    stream and remembers observed retired stamps for its lifetime. The clock
    and Snapshot share a nondecreasing integer time domain. Enrollment titles
    are approved display labels, not paths. No client data enters the source.

    Only the disposable owner may append an atomic fifth field consisting of
    (current alias Scope, view epoch, expiry, independently sealed Pair). The
    scope is current authority, separate from the seal. The owner advances the
    epoch on selection or invalidation, including transitions between captures.
    The exact evidence types and reader come from the retained package sibling.

    joined_provider is an optional no-argument, memory-only capture of one
    immutable JoinedBinding. Its owner keeps identity stable until invalidation
    and never reinstates an invalidated binding object. Both clocks must read the
    same nondecreasing UTC time (epoch seconds here, ISO UTC at the fixture head).
    """

    def __init__(self, source, clock, *, joined_provider=None):
        self._source = source
        self._clock = clock
        self._joined_provider = joined_provider
        self._joined_types = None
        if joined_provider is not None:
            verifier = _joined_verifier()
            if verifier is not None:
                self._joined_types = verifier.Activation, verifier.FixtureHead
        self._lock = Lock()
        self._source_generation = 0
        self._coordinator = None
        self._activation = None
        self._retired_activations = set()
        self._inventory = None
        self._conflict = False
        self._lease = None
        self._view = None
        self._last_view_epoch = 0

    def _drop(self):
        self._lease = None
        self._view = None

    def _retire_activation(self):
        if self._activation is not None:
            self._retired_activations.add(self._activation)
        self._activation = None

    def _current(self):
        try:
            started = self._clock()
            frame = self._source()
            now = self._clock()
        except Exception:
            # Host callbacks may fail; never echo their errors.
            return None
        if type(frame) is not tuple or len(frame) not in (4, 5):
            return None
        coordinator, generation, snapshot, activation = frame[:4]
        view = frame[4] if len(frame) == 5 else None
        if (type(coordinator) is not str or not coordinator.strip()
                or type(generation) is not int or generation < max(1, self._source_generation)
                or (activation is not None and not _valid_activation(activation))
                or type(started) is not int or type(now) is not int or now < started):
            return None
        if generation > self._source_generation:
            reused = activation is not None and (
                activation in self._retired_activations
                or (activation == self._activation and coordinator != self._coordinator))
            if reused or activation != self._activation:
                self._retire_activation()
                if not reused:
                    self._activation = activation
            self._source_generation = generation
            self._coordinator = coordinator
            self._inventory = None
            self._conflict = reused
            self._drop()
        if coordinator != self._coordinator or activation != self._activation:
            self._conflict = True
        if activation is None:
            self._retire_activation()
        if self._conflict or activation is None:
            return None
        eligible = core._eligible(snapshot, coordinator, started, now)
        if eligible is None:
            return None
        inventory = frozenset(snapshot.enrolled), frozenset(snapshot.readable)
        if self._inventory is not None and self._inventory != inventory:
            self._conflict = True
            return None
        self._inventory = inventory
        # The JSON response encodes labels as UTF-8. Refuse the entire view
        # before issuing or resolving refs if any eligible label cannot be sent.
        try:
            for row in eligible:
                row.title.encode('utf-8')
        except UnicodeEncodeError:
            return None
        return now, snapshot.expires_at, eligible, activation, view

    def _observe_alias_view(self, alias_veto, view, eligible, now):
        adapter = _alias_module if alias_veto is False else None
        if adapter is not None and type(view) is tuple and len(view) == 4:
            scope, epoch, expiry, pair = view
            if type(epoch) is int and 0 < epoch <= MAX_VIEW_EPOCH:
                fresh = epoch > self._last_view_epoch
                if fresh:
                    self._last_view_epoch = epoch
                if ((fresh or view == self._view) and type(expiry) is int and now < expiry
                        and adapter._valid_scope(scope) and type(pair) is adapter.Pair and pair.scope == scope
                        and any(row.scope == core.Scope(scope.profile, scope.project, scope.board) for row in eligible)):
                    self._view = view
                    return
        self._view = None  # A retired or contradicted epoch cannot be restored.

    def _resolve(self, ref, generation, expected_activation, alias_veto):
        """Shared locked resolver. The lease maps each opaque ref to one exact row."""
        current = self._current()
        if current is None:
            self._drop()
            return None
        now, expires_at, eligible, activation, view = current
        if not _valid_activation(expected_activation) or activation != expected_activation:
            return None
        if self._lease is not None and now >= self._lease.expires_at:
            self._drop()
        self._observe_alias_view(alias_veto, view, eligible, now)
        lease = self._lease
        if lease is None:
            if ref is not None:
                return None
            lease = _Lease(uuid4().hex, expires_at, uuid4().hex if eligible else None,
                           {uuid4().hex: row for row in eligible})
        else:
            # New evidence can shorten a published ref lease, never extend it.
            lease = lease._replace(expires_at=min(expires_at, lease.expires_at))
        self._lease = lease
        if ref is not None and (generation != lease.generation
                                or (ref != lease.portfolio_ref and ref not in lease.refs)):
            return None
        return now, lease, activation

    def _published_at(self, now, lease):
        try:
            published = self._clock()
        except Exception:
            published = None
        if type(published) is not int or not now <= published < lease.expires_at:
            self._drop()
            return None
        return published

    def _alias_frame(self, alias_veto, ref, lease, published):
        adapter = _alias_module if alias_veto is False else None
        row = lease.refs.get(ref)
        if adapter is None or row is None or self._view is None:
            return None
        scope, epoch, expiry, pair = self._view
        if published >= expiry:
            self._view = None
            return None
        if row.scope != core.Scope(scope.profile, scope.project, scope.board):
            return None
        frame = adapter.Frame(scope, ref, self._source_generation, epoch,
                              min(expiry, lease.expires_at), True, pair)
        if not adapter._valid_frame(frame, ref, frame.generation, epoch):
            self._view = None
            return None
        return frame

    def _project_view(self, ref, lease, alias_veto, published):
        choices = {key: dict(ref=key, title=row.title, mode=row.mode) for key, row in lease.refs.items()}
        result = dict(version=1, state='portfolio' if choices else 'empty', complete=True,
                      generation=lease.generation, lease={'expires_at': lease.expires_at},
                      choices=list(choices.values()))
        if choices:
            result['portfolio_ref'] = lease.portfolio_ref
        if ref in choices:
            result.update(state='project', selected=choices[ref])
        frame = self._alias_frame(alias_veto, ref, lease, published)
        if frame is not None:
            result['epoch'] = frame.view_epoch  # Correlation only, not an access grant.
        return result

    def _capture_joined(self, ref, lease, activation):
        """Capture only server-owned, in-memory evidence while resolving the lease."""
        row = lease.refs.get(ref)
        if self._joined_types is None or row is None:
            return None, None
        try:
            binding = self._joined_provider()
            if type(binding) is not JoinedBinding or (binding.ref, binding.generation, binding.row) != (
                    ref, lease.generation, row):
                return None, None
            Activation, FixtureHead = self._joined_types
            scope, authority = row.scope, binding.authority
            if (type(binding.head) is not FixtureHead or type(authority) is not Activation
                    or type(authority.generation) is not int
                    or (authority.profile, authority.activation, authority.board, authority.project,
                        authority.generation) != (scope.profile, activation, scope.board, scope.project,
                                                  self._source_generation)):
                return None, None
            publication = binding.head.capture()
            if publication is not None and publication[0].stamp[:7] == (*authority.stamp, binding.instance):
                return binding, publication
        except Exception:
            # Missing or conflicting disposable evidence is not a legacy fallback.
            pass
        return None, None

    @staticmethod
    def _read_joined(binding, publication):
        try:
            joined = binding.head.read(binding.authority)
            if joined is None or len(joined.pickups) != 1 or joined.pickups[0] is not joined.resumed:
                return None, None
            # A successful read verifies these exact sealed bounds. Use them at
            # the later route fence too, without opening a second transaction.
            pin = publication[0]
            deadlines = (pin.dated_source.expires_at, json.loads(pin.dated_seals[-1][1])['valid_until'])
            expiry = min(pin.request_binding[-1], *(int(datetime.fromisoformat(d).timestamp()) for d in deadlines))
            witness = dict(key=list(joined.resumed.key), occurred_at=joined.resumed.occurred_at)
            return dict(resumed=dict(state='Resumed', witness=witness), pickups=[witness]), expiry
        except Exception:
            return None, None

    def project(self, ref=None, generation=None, *, expected_activation=None, alias_veto=False):
        """Return (DTO, source proof or None), with no saved selection or write."""
        with self._lock:
            resolved = self._resolve(ref, generation, expected_activation, alias_veto)
            if resolved is None:
                return unavailable(), None
            now, lease, activation = resolved
            published = self._published_at(now, lease)
            if published is None:
                return unavailable(), None
            binding, publication = self._capture_joined(ref, lease, activation)
            if publication is None:
                return self._project_view(ref, lease, alias_veto, published), activation

        # Never hold the selector lock across sealed SQLite validation.
        joined, expiry = self._read_joined(binding, publication)
        with self._lock:
            resolved = self._resolve(ref, generation, expected_activation, alias_veto)
            if resolved is None:
                return unavailable(), None
            now, current_lease, activation = resolved
            published = self._published_at(now, current_lease)
            if published is None:
                return unavailable(), None
            result = self._project_view(ref, current_lease, alias_veto, published)
            if joined is not None and current_lease == lease and published < expiry:
                current_binding, current_publication = self._capture_joined(ref, current_lease, activation)
                if current_binding is binding and current_publication is publication:
                    result['joined'] = joined
            return result, activation

    def _capture_selected_alias(self, alias_veto, ref, generation, activation):
        with self._lock:
            resolved = self._resolve(ref, generation, activation, alias_veto)
            if resolved is None:
                return None, None
            now, lease, _ = resolved
            published = self._published_at(now, lease)
            if published is None or ref not in lease.refs:
                return None, None
            return lease.generation, self._alias_frame(alias_veto, ref, lease, published)

    def lookup_alias(self, ref, generation, epoch, token, *, expected_activation, alias_veto=False):
        """Use the existing selector lease; only the fixture can attest a view."""
        miss = {'alias': {'state': 'no-match'}}
        if ref is None:
            return miss

        def capture():
            return self._capture_selected_alias(alias_veto, ref, generation, expected_activation)

        captured = capture()
        lease_generation, frame = captured
        adapter = _alias_module if alias_veto is False else None
        if lease_generation is not None and adapter is None:
            return {'alias': {'state': 'unavailable'}}
        if frame is None or epoch != frame.view_epoch:
            return miss
        # The adapter captures before opening and after reading. Never hold
        # the selector lock across I/O; each capture joins fresh exact evidence.
        def recapture():
            return frame if capture() == captured else None

        reader = adapter.AliasJournalReader(recapture, self._clock)
        result = reader.lookup(frame.ref, frame.generation, token, view_epoch=frame.view_epoch)
        # Publication is a separate fence, not authority inherited from a match.
        if result == adapter.NO_MATCH or recapture() is None:
            return miss
        alias, native_id, link = result
        return dict(alias=dict(state='match', alias=alias, native_id=native_id, link=link),
                    ref=frame.ref, generation=lease_generation, epoch=frame.view_epoch)
