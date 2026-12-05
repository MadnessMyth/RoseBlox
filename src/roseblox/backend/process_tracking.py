"""Background discovery and lifecycle tracking for Rosemary guest processes."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Callable

from .rosemary import LaunchSession
from .rosemary_processes import (
    DEFAULT_QUERY_TIMEOUT,
    SessionProcessSnapshot,
    discover_session_processes,
)


@dataclass(frozen=True, slots=True)
class ProcessTrackingUpdate:
    """Latest process-discovery result for one Roseblox launch session.

    ``session_token`` is an opaque, process-local identity token used only to
    reject stale queued updates; it is not a process identifier. On a transient
    query error, snapshot retains the last successful result. Consumers must
    treat it as observational data, not current authority for a process action.
    """

    installation_id: str
    session_token: int
    snapshot: SessionProcessSnapshot | None
    error: str | None = None


@dataclass(slots=True)
class _Worker:
    session: LaunchSession
    stop_event: threading.Event
    thread: threading.Thread | None = None


class ProcessSessionTracker:
    """Poll Rosemary process tables off the GTK thread, once per active session.

    The publish callback runs on a worker thread. UI consumers should marshal
    updates onto their main context and reject updates for sessions they no
    longer own. Stopping a tracker never waits for an in-flight Rosemary query;
    each query has a finite timeout.
    """

    def __init__(
        self,
        publish: Callable[[ProcessTrackingUpdate], None],
        *,
        poll_interval: float = 2.0,
        query_timeout: float = DEFAULT_QUERY_TIMEOUT,
        discover: Callable[..., SessionProcessSnapshot] = discover_session_processes,
    ) -> None:
        if poll_interval <= 0:
            raise ValueError("The process tracking poll interval must be positive.")
        if query_timeout <= 0:
            raise ValueError("The process tracking query timeout must be positive.")
        self._publish = publish
        self._poll_interval = poll_interval
        self._query_timeout = query_timeout
        self._discover = discover
        self._lock = threading.Lock()
        self._workers: dict[str, _Worker] = {}
        self._stopped = False

    def register(self, installation_id: str, session: LaunchSession) -> bool:
        """Start tracking a session; return False if it is already registered."""
        if not installation_id:
            raise ValueError("An installation ID is required.")

        with self._lock:
            if self._stopped:
                return False
            current = self._workers.get(installation_id)
            if current is not None and current.session is session:
                return False
            if current is not None:
                current.stop_event.set()

            worker = _Worker(session=session, stop_event=threading.Event())
            thread = threading.Thread(
                target=self._run,
                args=(installation_id, worker),
                name=f"roseblox-processes-{installation_id[:8]}",
                daemon=True,
            )
            worker.thread = thread
            self._workers[installation_id] = worker
            thread.start()
            return True

    def unregister(
        self,
        installation_id: str,
        session: LaunchSession | None = None,
    ) -> bool:
        """Stop tracking an installation, optionally only if its session matches."""
        with self._lock:
            worker = self._workers.get(installation_id)
            if worker is None or (session is not None and worker.session is not session):
                return False
            del self._workers[installation_id]
            worker.stop_event.set()
            return True

    def stop(self) -> None:
        """Prevent new registrations and signal all polling workers to exit."""
        with self._lock:
            self._stopped = True
            workers = tuple(self._workers.values())
            self._workers.clear()
            for worker in workers:
                worker.stop_event.set()

    def _is_current(self, installation_id: str, worker: _Worker) -> bool:
        with self._lock:
            return (
                not self._stopped
                and self._workers.get(installation_id) is worker
                and not worker.stop_event.is_set()
            )

    def _publish_if_current(
        self,
        installation_id: str,
        worker: _Worker,
        update: ProcessTrackingUpdate,
    ) -> None:
        if not self._is_current(installation_id, worker):
            return
        try:
            self._publish(update)
        except Exception:
            # A consumer callback must not kill the session's polling worker.
            return

    def _run(self, installation_id: str, worker: _Worker) -> None:
        last_snapshot: SessionProcessSnapshot | None = None
        try:
            while self._is_current(installation_id, worker):
                if worker.session.process.poll() is not None:
                    break

                try:
                    snapshot = self._discover(
                        worker.session,
                        timeout=self._query_timeout,
                    )
                except (OSError, ValueError, RuntimeError) as error:
                    update = ProcessTrackingUpdate(
                        installation_id=installation_id,
                        session_token=id(worker.session),
                        snapshot=last_snapshot,
                        error=str(error),
                    )
                except Exception as error:
                    update = ProcessTrackingUpdate(
                        installation_id=installation_id,
                        session_token=id(worker.session),
                        snapshot=last_snapshot,
                        error=f"Unexpected process discovery error: {error}",
                    )
                else:
                    last_snapshot = snapshot
                    update = ProcessTrackingUpdate(
                        installation_id=installation_id,
                        session_token=id(worker.session),
                        snapshot=snapshot,
                    )

                self._publish_if_current(installation_id, worker, update)
                if worker.stop_event.wait(self._poll_interval):
                    break
        finally:
            with self._lock:
                if self._workers.get(installation_id) is worker:
                    del self._workers[installation_id]
