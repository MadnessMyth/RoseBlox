"""Roseblox Player lifecycle integration for Dive keyboard capture."""

from __future__ import annotations

import logging
import threading
from collections.abc import Mapping
from typing import Protocol

from roseblox.backend.integrations import IntegrationManifest, SessionContext

from .focus import is_expected_window_focused
from .input_capture import KeyboardCapture

_LOGGER = logging.getLogger(__name__)
_CAPTURE_LOCK = threading.Lock()

PACKAGE_ID = "roseblox-dive"


class IntegrationHost(Protocol):
    def get_integration_config(
        self,
        package_id: str,
    ) -> Mapping[str, object]: ...


class DiveRuntime:
    def __init__(
        self,
        device_path: str,
        *,
        delay_ms: int = 8,
        only_when_roblox_focused: bool = True,
    ) -> None:
        self._device_path = device_path
        self._delay_ms = delay_ms
        self._only_when_roblox_focused = only_when_roblox_focused
        self._lock = threading.RLock()
        self._sessions: dict[str, int] = {}
        self._capture: KeyboardCapture | None = None
        self._thread: threading.Thread | None = None
        self._stopped = False

    def start(self) -> None:
        if not self._device_path:
            _LOGGER.warning(
                "Dive has no keyboard configured. Configure device_path "
                "in Roseblox Integrations settings."
            )

    def on_session_started(self, session: SessionContext) -> None:
        if session.app_type != "player":
            return

        with self._lock:
            if self._stopped:
                return

            self._sessions[session.session_id] = session.pid
            self._ensure_worker_locked()

    def on_session_ended(self, session: SessionContext) -> None:
        if session.app_type != "player":
            return

        with self._lock:
            self._sessions.pop(session.session_id, None)

            if not self._sessions and self._capture is not None:
                self._capture.stop()

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            self._sessions.clear()

            capture = self._capture
            thread = self._thread

            if capture is not None:
                capture.stop()

        # Do not hold the runtime lock while joining: the worker needs it in
        # its finally block to clear its state. Returning only after the
        # worker exits guarantees its device cleanup has completed before a
        # config reload starts a replacement runtime.
        if thread is not None and thread is not threading.current_thread():
            thread.join()

    def _is_roblox_focused(self) -> bool:
        with self._lock:
            expected_pids = set(self._sessions.values())

        return is_expected_window_focused(expected_pids)

    def _ensure_worker_locked(self) -> None:
        if (
            self._stopped
            or not self._sessions
            or not self._device_path
            or self._thread is not None
        ):
            return

        thread = threading.Thread(
            target=self._capture_worker,
            name="roseblox-dive-capture",
            daemon=True,
        )
        self._thread = thread
        thread.start()

    def _capture_worker(self) -> None:
        capture: KeyboardCapture | None = None
        failed = False

        try:
            with _CAPTURE_LOCK:
                with self._lock:
                    if self._stopped or not self._sessions:
                        return

                    focus_check = (
                        self._is_roblox_focused
                        if self._only_when_roblox_focused
                        else None
                    )

                    capture = KeyboardCapture(
                        self._device_path,
                        dive_activation_delay=self._delay_ms / 1000,
                        focus_check=focus_check,
                    )
                    self._capture = capture

                capture.run()

        except Exception:
            failed = True
            _LOGGER.exception("Dive keyboard capture failed")

        finally:
            with self._lock:
                if self._capture is capture:
                    self._capture = None

                self._thread = None

                if not failed:
                    self._ensure_worker_locked()


class DiveIntegration:
    def describe(self) -> IntegrationManifest:
        return IntegrationManifest(
            package_id=PACKAGE_ID,
            name="Dive",
            version="0.1.0",
            api_version=1,
            description=(
                "Keyboard input integration that applies Dive key processing "
                "to Roblox Player sessions."
            ),
            capabilities=("input.capture", "input.forward"),
            settings_schema={
                "version": 1,
                "fields": [
                    {
                        "key": "device_path",
                        "label": "Keyboard event device",
                        "type": "path",
                        "default": "",
                        "description": (
                            "Explicit Linux input event device to capture, "
                            "for example /dev/input/event9. Select a physical "
                            "keyboard, not a virtual device."
                        ),
                    },
                    {
                        "key": "delay_ms",
                        "label": "Delay (ms)",
                        "type": "integer",
                        "default": 8,
                        "minimum": 0,
                        "maximum": 250,
                        "description": (
                            "Delay between forwarding movement and activating "
                            "the Dive modifier. Set to 0 to disable the delay."
                        ),
                    },
                    {
                        "key": "only_when_roblox_focused",
                        "label": "Only when Roblox is focused",
                        "type": "boolean",
                        "default": True,
                        "description": (
                            "Only forward Dive input while a Roblox Player "
                            "window belonging to an active Roseblox session "
                            "is focused."
                        ),
                    },
                ],
            },
        )

    def create_runtime(self, host: IntegrationHost) -> DiveRuntime:
        config = host.get_integration_config(PACKAGE_ID)

        device_path = config.get("device_path", "")
        delay_ms = config.get("delay_ms", 8)
        only_when_roblox_focused = config.get(
            "only_when_roblox_focused",
            True,
        )

        if not isinstance(device_path, str):
            raise ValueError("Dive device_path must be a string.")

        if (
            not isinstance(delay_ms, int)
            or isinstance(delay_ms, bool)
            or not 0 <= delay_ms <= 250
        ):
            raise ValueError("Dive delay_ms must be an integer from 0 to 250.")

        if not isinstance(only_when_roblox_focused, bool):
            raise ValueError("Dive only_when_roblox_focused must be a boolean.")

        return DiveRuntime(
            device_path,
            delay_ms=delay_ms,
            only_when_roblox_focused=only_when_roblox_focused,
        )


integration = DiveIntegration()
