"""Aggregate keyboard events from multiple physical input devices."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Hashable, Iterable
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class KeyEvent:
    """An aggregate Linux EV_KEY event."""

    code: int
    value: int


class KeyboardEventAggregator:
    """Emit transitions only when aggregate key state changes."""

    def __init__(self) -> None:
        self._device_keys: dict[Hashable, set[int]] = defaultdict(set)
        self._key_devices: dict[int, set[Hashable]] = defaultdict(set)

    @property
    def devices(self) -> frozenset[Hashable]:
        return frozenset(self._device_keys)

    @property
    def pressed_keys(self) -> frozenset[int]:
        return frozenset(self._key_devices)

    def add_device(self, device_id: Hashable) -> None:
        """Register a device without changing existing key state."""
        self._device_keys.setdefault(device_id, set())

    def process(
        self,
        device_id: Hashable,
        code: int,
        value: int,
    ) -> tuple[KeyEvent, ...]:
        """Process one device event and return aggregate transitions."""
        if (
            not isinstance(value, int)
            or isinstance(value, bool)
            or value not in (0, 1, 2)
        ):
            raise ValueError("Key value must be 0, 1, or 2.")

        self.add_device(device_id)
        device_keys = self._device_keys[device_id]

        if not isinstance(code, int) or isinstance(code, bool) or code < 0:
            raise ValueError("Key code must be a non-negative integer.")

        if value == 2:
            if code in device_keys and len(self._key_devices[code]) == 1:
                return (KeyEvent(code, 2),)
            return ()

        if value == 1:
            if code in device_keys:
                return ()

            device_keys.add(code)
            holders = self._key_devices[code]
            was_pressed = bool(holders)
            holders.add(device_id)

            if was_pressed:
                return ()
            return (KeyEvent(code, 1),)

        if code not in device_keys:
            return ()

        device_keys.remove(code)
        holders = self._key_devices[code]
        holders.remove(device_id)

        if holders:
            return ()

        del self._key_devices[code]
        return (KeyEvent(code, 0),)

    def sync_device(
        self,
        device_id: Hashable,
        pressed_keys: Iterable[int],
    ) -> tuple[KeyEvent, ...]:
        """Reconcile one device's state with a kernel key-state snapshot."""
        self.add_device(device_id)

        new_keys = set(pressed_keys)
        old_keys = self._device_keys[device_id]

        if any(
            not isinstance(code, int) or isinstance(code, bool) or code < 0
            for code in new_keys
        ):
            raise ValueError("Key codes must be non-negative integers.")

        events = []

        for code in sorted(old_keys - new_keys):
            events.extend(self.process(device_id, code, 0))

        for code in sorted(new_keys - old_keys):
            events.extend(self.process(device_id, code, 1))

        return tuple(events)

    def remove_device(self, device_id: Hashable) -> tuple[KeyEvent, ...]:
        """Remove a disconnected device and release its aggregate keys."""
        device_keys = self._device_keys.pop(device_id, None)
        if device_keys is None:
            return ()

        events = []

        for code in sorted(device_keys):
            holders = self._key_devices[code]
            holders.remove(device_id)

            if not holders:
                del self._key_devices[code]
                events.append(KeyEvent(code, 0))

        return tuple(events)

    def release_all(self) -> tuple[KeyEvent, ...]:
        """Release all aggregate keys and forget registered devices."""
        events = tuple(KeyEvent(code, 0) for code in sorted(self._key_devices))
        self._device_keys.clear()
        self._key_devices.clear()
        return events
