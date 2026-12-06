"""Bounded single-session lifecycle manager for Lumen Phase 3 interactive nav.

Pure stdlib: tracks at most one active persistent worker subprocess at a time,
enforces idle and hard TTLs, binds every session to its case/source/vessel-mask
dependencies, prevents concurrent turn races, and guarantees process cleanup on
completion, drift, failure, or interpreter shutdown.
"""

from __future__ import annotations

import atexit
import contextlib
import secrets
import threading
import time
import weakref
from collections.abc import Callable
from dataclasses import dataclass

from planner.lumen_session_worker import LocalLumenSessionClient

IDLE_TTL_SECONDS = 300.0
HARD_TTL_SECONDS = 900.0

_MANAGERS_LOCK = threading.Lock()
_MANAGERS: weakref.WeakSet[LumenSessionManager] = weakref.WeakSet()


def _close_all_managers() -> None:
    with _MANAGERS_LOCK:
        managers = list(_MANAGERS)
    for mgr in managers:
        mgr.close_all()


atexit.register(_close_all_managers)


class SessionBusyError(RuntimeError):
    """Raised when an interactive session slot or in-flight command is busy."""


class SessionNotFoundError(LookupError):
    """Raised when a session_id is unknown, expired, or belongs to another case."""


class SessionConflictError(RuntimeError):
    """Raised when case, source, or accepted vessel mask dependencies drifted."""


class SessionCommandInvalidError(ValueError):
    """Raised when the worker rejects a command while remaining alive."""


class SessionExecutionError(RuntimeError):
    """Raised when the worker fails or emits a snapshot that fails validation."""


@dataclass
class _ManagedSession:
    session_id: str
    case_id: str
    identity: dict
    dependencies: dict
    parameters: dict
    job: dict
    grid_shape: list[int]
    client: object
    created_at: float
    last_used_at: float


def _close_quietly(client: object | None) -> None:
    if client is None:
        return
    with contextlib.suppress(Exception):
        client.close()  # type: ignore[attr-defined]


class LumenSessionManager:
    """Thread-safe lifecycle manager enforcing one bounded live interactive session."""

    def __init__(
        self,
        *,
        client_factory: Callable[[], object] | None = None,
        idle_ttl_seconds: float = IDLE_TTL_SECONDS,
        hard_ttl_seconds: float = HARD_TTL_SECONDS,
        monotonic: Callable[[], float] = time.monotonic,
    ):
        self._client_factory = client_factory or LocalLumenSessionClient
        self._idle_ttl = float(idle_ttl_seconds)
        self._hard_ttl = float(hard_ttl_seconds)
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._active: _ManagedSession | None = None
        self._in_flight = False
        with _MANAGERS_LOCK:
            _MANAGERS.add(self)

    def _is_expired(self, session: _ManagedSession, now: float) -> bool:
        if not getattr(session.client, "alive", False):
            return True
        if now - session.last_used_at > self._idle_ttl:
            return True
        return now - session.created_at > self._hard_ttl

    def _evict_if_expired_unlocked(self, now: float) -> object | None:
        if self._active is not None and not self._in_flight and self._is_expired(self._active, now):
            stale = self._active.client
            self._active = None
            return stale
        return None

    def start(
        self,
        *,
        case_id: str,
        identity: dict,
        dependencies: dict,
        parameters: dict,
        job: dict,
        grid_shape: list[int],
        blob_dir,
        validate_snapshot: Callable[[dict, dict, list[int]], dict],
        verify_unchanged: Callable[[], bool],
    ) -> tuple[str, dict, bool]:
        now = self._monotonic()
        with self._lock:
            evicted = self._evict_if_expired_unlocked(now)
            if self._in_flight or self._active is not None:
                busy = True
            else:
                self._in_flight = True
                busy = False
        _close_quietly(evicted)
        if busy:
            raise SessionBusyError("Another interactive navigation session is already active")

        client = None
        try:
            try:
                client = self._client_factory()
                raw_state = client.start(job, blob_dir=blob_dir)  # type: ignore[attr-defined]
            except ValueError as exc:
                raise SessionCommandInvalidError(
                    "Interactive navigation session parameters could not be initialized"
                ) from exc
            except Exception as exc:
                raise SessionExecutionError(
                    "Interactive navigation session failed to start"
                ) from exc

            try:
                validated = validate_snapshot(raw_state, job, grid_shape)
            except Exception as exc:
                raise SessionExecutionError(
                    "Interactive navigation session returned an invalid initial state"
                ) from exc

            if not verify_unchanged():
                raise SessionConflictError(
                    "Case, source, or accepted vessel mask changed while starting session"
                )

            session_id = secrets.token_urlsafe(18)
            done = bool(validated["done"])
            if done:
                _close_quietly(client)
                client = None
                with self._lock:
                    self._in_flight = False
                return session_id, validated, False

            stamp = self._monotonic()
            managed = _ManagedSession(
                session_id=session_id,
                case_id=case_id,
                identity=dict(identity),
                dependencies=dependencies,
                parameters=parameters,
                job=job,
                grid_shape=list(grid_shape),
                client=client,
                created_at=stamp,
                last_used_at=stamp,
            )
            with self._lock:
                self._active = managed
                self._in_flight = False
            client = None
            return session_id, validated, True
        except BaseException:
            _close_quietly(client)
            with self._lock:
                self._in_flight = False
            raise

    def command(
        self,
        *,
        session_id: str,
        case_id: str,
        expected_identity: dict,
        expected_dependencies: dict,
        action: Callable[[object], dict],
        validate_snapshot: Callable[[dict, dict, list[int]], dict],
        verify_unchanged: Callable[[], bool],
    ) -> tuple[dict, dict, dict, bool]:
        now = self._monotonic()
        stale_client = None
        drifted = False
        with self._lock:
            stale_client = self._evict_if_expired_unlocked(now)
            current = self._active
            if current is None or current.session_id != session_id or current.case_id != case_id:
                found = False
                busy = False
            elif self._in_flight:
                found = True
                busy = True
            elif (
                current.identity != expected_identity
                or current.dependencies != expected_dependencies
            ):
                found = True
                busy = False
                drifted = True
                stale_client = current.client
                self._active = None
            else:
                found = True
                busy = False
                self._in_flight = True
                session = current

        _close_quietly(stale_client)
        if not found:
            raise SessionNotFoundError("Interactive navigation session not found or expired")
        if busy:
            raise SessionBusyError("Interactive navigation command is already running")
        if drifted:
            raise SessionConflictError(
                "Case, source, or accepted vessel mask changed; interactive session closed"
            )

        terminate_client = None
        try:
            try:
                raw_state = action(session.client)
            except ValueError as exc:
                if getattr(session.client, "alive", False):
                    with self._lock:
                        if self._active is session:
                            session.last_used_at = self._monotonic()
                        self._in_flight = False
                    raise SessionCommandInvalidError(
                        "Invalid interactive navigation command"
                    ) from exc
                raise SessionExecutionError("Interactive navigation command failed") from exc
            except Exception as exc:
                raise SessionExecutionError("Interactive navigation command failed") from exc

            try:
                validated = validate_snapshot(raw_state, session.job, session.grid_shape)
            except Exception as exc:
                raise SessionExecutionError(
                    "Interactive navigation session returned an invalid state"
                ) from exc

            if not verify_unchanged():
                with self._lock:
                    if self._active is session:
                        self._active = None
                        terminate_client = session.client
                    self._in_flight = False
                _close_quietly(terminate_client)
                raise SessionConflictError(
                    "Case, source, or accepted vessel mask changed during command; session closed"
                )

            done = bool(validated["done"])
            now_after = self._monotonic()
            if not done and now_after - session.created_at > self._hard_ttl:
                with self._lock:
                    if self._active is session:
                        self._active = None
                        terminate_client = session.client
                    self._in_flight = False
                _close_quietly(terminate_client)
                raise SessionNotFoundError("Interactive navigation session not found or expired")

            with self._lock:
                if done:
                    if self._active is session:
                        self._active = None
                        terminate_client = session.client
                elif self._active is session:
                    session.last_used_at = now_after
                self._in_flight = False
            _close_quietly(terminate_client)
            return session.dependencies, session.parameters, validated, not done
        except (SessionCommandInvalidError, SessionConflictError, SessionNotFoundError):
            raise
        except BaseException:
            with self._lock:
                if self._active is session:
                    self._active = None
                    terminate_client = session.client
                self._in_flight = False
            _close_quietly(terminate_client)
            raise

    def close_if_drifted(
        self,
        *,
        session_id: str,
        case_id: str,
        expected_identity: dict,
    ) -> bool:
        now = self._monotonic()
        evicted = None
        target = None
        with self._lock:
            evicted = self._evict_if_expired_unlocked(now)
            current = self._active
            if (
                current is not None
                and current.session_id == session_id
                and current.case_id == case_id
                and not self._in_flight
                and current.identity != expected_identity
            ):
                target = current.client
                self._active = None
        _close_quietly(evicted)
        if target is not None:
            _close_quietly(target)
            return True
        return False

    def close(self, *, session_id: str, case_id: str) -> bool:
        now = self._monotonic()
        evicted = None
        target = None
        with self._lock:
            evicted = self._evict_if_expired_unlocked(now)
            current = self._active
            if (
                current is not None
                and current.session_id == session_id
                and current.case_id == case_id
            ):
                if self._in_flight:
                    busy = True
                else:
                    busy = False
                    target = current.client
                    self._active = None
            else:
                busy = False
        _close_quietly(evicted)
        if busy:
            raise SessionBusyError("Interactive navigation command is currently running")
        if target is not None:
            _close_quietly(target)
            return True
        return False

    def close_all(self) -> None:
        with self._lock:
            target = self._active.client if self._active is not None else None
            self._active = None
            self._in_flight = False
        _close_quietly(target)
