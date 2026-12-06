"""Virtual keyboard output using Linux uinput."""

from __future__ import annotations

from collections.abc import Iterable

from evdev import UInput, ecodes

from .input_state import (
    KEY_A,
    KEY_D,
    KEY_LEFTCTRL,
    KEY_S,
    KEY_W,
    KeyEvent,
)


OUTPUT_KEYS = (
    KEY_LEFTCTRL,
    KEY_W,
    KEY_A,
    KEY_S,
    KEY_D,
)


class VirtualKeyboard:
    """Write transformed keyboard events to a virtual input device."""

    def __init__(
        self,
        name: str = "RoseBlox Dive",
        vendor: int = 0x5253,
        product: int = 0x0001,
        key_codes: Iterable[int] | None = None,
    ) -> None:
        supported_keys = set(OUTPUT_KEYS)

        if key_codes is not None:
            for code in key_codes:
                if not isinstance(code, int) or isinstance(code, bool) or code < 0:
                    raise ValueError(f"Invalid supported key code: {code}")
                supported_keys.add(code)

        self._key_codes = frozenset(supported_keys)

        self._device = UInput(
            events={
                ecodes.EV_KEY: sorted(self._key_codes),
            },
            name=name,
            vendor=vendor,
            product=product,
        )

        self._pressed: set[int] = set()
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def pressed_keys(self) -> frozenset[int]:
        return frozenset(self._pressed)

    @property
    def supported_keys(self) -> frozenset[int]:
        return self._key_codes

    def write(self, event: KeyEvent) -> None:
        """Write one key event and synchronize it immediately."""
        if self._closed:
            raise RuntimeError("Virtual keyboard is closed.")

        if (
            not isinstance(event.code, int)
            or isinstance(event.code, bool)
            or event.code not in self._key_codes
        ):
            raise ValueError(f"Unsupported output key: {event.code}")

        if (
            not isinstance(event.value, int)
            or isinstance(event.value, bool)
            or event.value not in (0, 1, 2)
        ):
            raise ValueError(f"Invalid key event value: {event.value}")

        self._device.write(ecodes.EV_KEY, event.code, event.value)
        self._device.syn()

        if event.value == 1:
            self._pressed.add(event.code)
        elif event.value == 0:
            self._pressed.discard(event.code)

    def write_many(self, events: Iterable[KeyEvent]) -> None:
        """Write a sequence of events."""
        for event in events:
            self.write(event)

    def release_all(self) -> None:
        """Release every key currently held by the virtual keyboard."""
        if self._closed:
            return

        for code in sorted(self._pressed):
            self._device.write(ecodes.EV_KEY, code, 0)

        if self._pressed:
            self._device.syn()

        self._pressed.clear()

    def close(self) -> None:
        """Release held keys and destroy the virtual keyboard."""
        if self._closed:
            return

        try:
            self.release_all()
        finally:
            self._device.close()
            self._closed = True

    def __enter__(self) -> VirtualKeyboard:
        if self._closed:
            raise RuntimeError("Virtual keyboard is closed.")
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()
