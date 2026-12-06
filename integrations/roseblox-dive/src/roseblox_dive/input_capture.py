"""Physical keyboard capture and virtual keyboard forwarding."""

from __future__ import annotations

import logging
import select
import sys
import threading
import time
from pathlib import Path
from typing import Callable

from evdev import InputDevice, ecodes

from .input_output import VirtualKeyboard
from .input_state import (
    KEY_LEFTCTRL,
    KEY_W,
    KEY_A,
    KEY_S,
    KEY_D,
    KeyEvent,
)
from .input_pipeline import DiveInputPipeline

MOVEMENT_KEYS = frozenset({KEY_W, KEY_A, KEY_S, KEY_D})
_LOGGER = logging.getLogger(__name__)


class KeyboardCapture:
    """Capture one explicitly selected physical keyboard."""

    def __init__(
        self,
        device_path: str,
        *,
        dive_key: int = KEY_LEFTCTRL,
        dive_activation_delay: float = 0.016,
        poll_interval: float = 0.1,
        focus_check: Callable[[], bool] | None = None,
        focus_poll_interval: float = 0.1,
        device_factory: Callable[[str], InputDevice] = InputDevice,
        keyboard_factory: Callable[..., VirtualKeyboard] = VirtualKeyboard,
        pipeline_factory: Callable[..., DiveInputPipeline] = DiveInputPipeline,
        select_fn: Callable = select.select,
        clock: Callable[[], float] = time.monotonic,
        sysfs_root: str | Path = "/sys/class/input",
        allow_virtual: bool = False,
    ) -> None:
        if not device_path:
            raise ValueError("A physical keyboard device path is required")

        if poll_interval <= 0:
            raise ValueError("poll_interval must be positive")

        if dive_activation_delay < 0:
            raise ValueError("dive_activation_delay cannot be negative")

        if focus_poll_interval <= 0:
            raise ValueError("focus_poll_interval must be positive")

        self.device_path = device_path
        self.dive_key = dive_key
        self.dive_activation_delay = dive_activation_delay
        self.poll_interval = poll_interval
        self.focus_check = focus_check
        self.focus_poll_interval = focus_poll_interval
        self._device_factory = device_factory
        self._keyboard_factory = keyboard_factory
        self._pipeline_factory = pipeline_factory
        self._select = select_fn
        self._clock = clock
        self._sysfs_root = Path(sysfs_root)
        self._allow_virtual = allow_virtual

        self._stop_event = threading.Event()
        self._has_run = False
        self._running = False

        self._movement_down: set[int] = set()
        self._pending_activation_deadline: float | None = None
        self._suppress_dive_release = False

    @property
    def running(self) -> bool:
        return self._running

    def stop(self) -> None:
        """Request capture shutdown. The worker performs cleanup."""
        self._stop_event.set()

    def _cancel_pending_activation(self) -> None:
        if self._pending_activation_deadline is not None:
            self._pending_activation_deadline = None
            self._suppress_dive_release = True

    def _forward_events(self, keyboard, events) -> None:
        """Forward movement immediately and schedule the Dive modifier."""
        movement_pressed_in_batch = False
        forwarded = []

        for event in events:
            if event.code in MOVEMENT_KEYS:
                if event.value == 1:
                    self._movement_down.add(event.code)
                    movement_pressed_in_batch = True
                elif event.value == 0:
                    self._movement_down.discard(event.code)

                    if (
                        not self._movement_down
                        and self._pending_activation_deadline is not None
                    ):
                        self._cancel_pending_activation()

            if event.code == self.dive_key:
                if event.value == 1:
                    if self.dive_activation_delay > 0 and movement_pressed_in_batch:
                        self._pending_activation_deadline = (
                            self._clock() + self.dive_activation_delay
                        )
                        continue

                elif event.value == 0:
                    if self._pending_activation_deadline is not None:
                        self._cancel_pending_activation()
                        continue

                    if self._suppress_dive_release:
                        self._suppress_dive_release = False
                        continue

            forwarded.append(event)

        if forwarded:
            keyboard.write_many(forwarded)

    def _flush_pending_activation(self, keyboard) -> None:
        deadline = self._pending_activation_deadline
        if deadline is None or self._clock() < deadline:
            return

        self._pending_activation_deadline = None

        if self._movement_down and not self._stop_event.is_set():
            keyboard.write_many([KeyEvent(self.dive_key, 1)])

    def _validate_device(self, device: InputDevice) -> tuple[int, ...]:
        capabilities = device.capabilities(absinfo=False)
        key_codes = tuple(sorted(set(capabilities.get(ecodes.EV_KEY, ()))))

        if not MOVEMENT_KEYS.issubset(key_codes):
            raise ValueError(f"{self.device_path} does not expose all WASD keys")

        sysfs_path = (
            self._sysfs_root / Path(self.device_path).name / "device"
        ).resolve()

        if not self._allow_virtual and "/devices/virtual/" in str(sysfs_path):
            raise ValueError(
                f"Refusing to grab virtual input device: {self.device_path}"
            )

        return key_codes

    def run(self) -> None:
        """Run capture until stopped or the device fails."""
        if self._has_run:
            raise RuntimeError("KeyboardCapture instances can only run once")

        self._has_run = True
        self._running = True

        device = None
        keyboard = None
        pipeline = None
        grabbed = False

        try:
            device = self._device_factory(self.device_path)
            key_codes = self._validate_device(device)

            keyboard = self._keyboard_factory(key_codes=key_codes)
            pipeline = self._pipeline_factory(dive_key=self.dive_key)

            focused = True
            if self.focus_check is not None:
                try:
                    focused = bool(self.focus_check())
                except Exception:
                    _LOGGER.exception("Initial Roblox focus check failed")
                    focused = False

            pipeline.set_focus(focused)

            # Only take exclusive ownership while the target application is
            # focused. An unfocused capture still reads events so the input
            # pipeline can keep its physical state synchronized, but leaves
            # the keyboard available to the desktop.
            if focused:
                device.grab()
                grabbed = True

            dropping_events = False
            next_focus_check = self._clock() + self.focus_poll_interval

            while not self._stop_event.is_set():
                now = self._clock()

                if self.focus_check is not None and now >= next_focus_check:
                    try:
                        new_focus = bool(self.focus_check())
                    except Exception:
                        _LOGGER.exception("Roblox focus check failed")
                        new_focus = False

                    next_focus_check = now + self.focus_poll_interval

                    if new_focus != focused:
                        # Acquire the device before accepting input on focus
                        # gain. If grabbing fails, fail closed and retry on
                        # the next focus poll without intercepting desktop
                        # input.
                        if new_focus:
                            try:
                                device.grab()
                                grabbed = True
                            except Exception:
                                _LOGGER.exception(
                                    "Could not grab keyboard after Roblox "
                                    "gained focus"
                                )
                                new_focus = False

                        if not new_focus:
                            # If Ctrl was scheduled but never sent, its
                            # matching release must not reach the virtual KB.
                            self._cancel_pending_activation()

                        focus_events = pipeline.set_focus(new_focus)

                        if focus_events:
                            self._forward_events(keyboard, focus_events)

                        # Forward releases generated by the focus transition
                        # before giving the physical keyboard back to the
                        # desktop. If ungrab fails, let the outer cleanup
                        # retry it and close the device.
                        if not new_focus and grabbed:
                            device.ungrab()
                            grabbed = False

                        focused = new_focus
                        self._movement_down.clear()

                self._flush_pending_activation(keyboard)

                timeout = self.poll_interval

                if self.focus_check is not None:
                    timeout = min(
                        timeout,
                        max(0.0, next_focus_check - self._clock()),
                    )

                if self._pending_activation_deadline is not None:
                    timeout = min(
                        timeout,
                        max(
                            0.0,
                            self._pending_activation_deadline - self._clock(),
                        ),
                    )

                readable, _, _ = self._select(
                    [device],
                    [],
                    [],
                    timeout,
                )

                if not readable:
                    continue

                try:
                    for event in device.read():
                        if event.type == ecodes.EV_SYN:
                            if event.code == ecodes.SYN_DROPPED:
                                dropping_events = True
                                continue

                            if dropping_events and event.code == ecodes.SYN_REPORT:
                                active_keys = device.active_keys()
                                forwarded = pipeline.sync_device(
                                    self.device_path,
                                    active_keys,
                                )

                                if focused and forwarded:
                                    self._forward_events(keyboard, forwarded)

                                dropping_events = False
                                break

                            continue

                        if dropping_events or event.type != ecodes.EV_KEY:
                            continue

                        forwarded = pipeline.process(
                            self.device_path,
                            event.code,
                            event.value,
                        )

                        # While unfocused, keep the pipeline's physical state
                        # current but do not forward input to the virtual KB.
                        if focused and forwarded:
                            self._forward_events(keyboard, forwarded)

                except BlockingIOError:
                    continue

        finally:
            original_error = sys.exception()
            cleanup_errors = []

            def attempt_cleanup(operation: Callable[[], None]) -> None:
                try:
                    operation()
                except Exception as exc:
                    cleanup_errors.append(exc)

            if pipeline is not None:

                def release_pipeline() -> None:
                    remaining = pipeline.release_all()

                    # A pending Ctrl-down was never sent, so don't send its
                    # corresponding Ctrl-up during shutdown.
                    if self._pending_activation_deadline is not None:
                        remaining = tuple(
                            event
                            for event in remaining
                            if not (event.code == self.dive_key and event.value == 0)
                        )

                    if remaining and keyboard is not None:
                        keyboard.write_many(remaining)

                attempt_cleanup(release_pipeline)

            if keyboard is not None:
                attempt_cleanup(keyboard.release_all)

            if grabbed and device is not None:
                attempt_cleanup(device.ungrab)

            if device is not None:
                attempt_cleanup(device.close)

            if keyboard is not None:
                attempt_cleanup(keyboard.close)

            self._running = False

            if cleanup_errors:
                if original_error is not None:
                    for error in cleanup_errors:
                        original_error.add_note(f"Cleanup failure: {error!r}")
                else:
                    raise ExceptionGroup(
                        "Keyboard capture cleanup failed",
                        cleanup_errors,
                    )
