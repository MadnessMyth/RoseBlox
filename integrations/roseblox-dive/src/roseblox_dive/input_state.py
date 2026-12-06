"""Pure keyboard state machine for Dive's null-bind behavior.

This module deliberately has no GTK, D-Bus, evdev, or uinput dependencies.

Input events must represent aggregate key transitions across all captured
physical keyboards. Device-level aggregation belongs to the input backend.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

KEY_A = 30
KEY_S = 31
KEY_D = 32
KEY_W = 17
KEY_LEFTCTRL = 29

MOVEMENT_KEYS = frozenset({KEY_W, KEY_A, KEY_S, KEY_D})


@dataclass(frozen=True, slots=True)
class KeyEvent:
    """A Linux EV_KEY event represented by key code and value."""

    code: int
    value: int


class DiveKeyStateMachine:
    """Transform a configured modifier into a movement-triggered null-bind.

    While focused:
    - Pressing the Dive key without movement suppresses it.
    - The first subsequent movement press emits movement down first,
      followed by the modifier down.
    - Pressing the modifier while movement is already held forwards it
      immediately.
    - The modifier release is forwarded only if its press was forwarded.

    On focus transitions, all forwarded keys are released and every key
    physically held at that moment is quarantined until its release. This
    prevents held keys from leaking into another application or becoming
    stuck across focus changes.

    The caller must feed aggregate key transitions. For multiple keyboards,
    a key-down is emitted when the first device presses a key, and a key-up
    only when the last device releases it.
    """

    def __init__(
        self,
        *,
        dive_key: int = KEY_LEFTCTRL,
        movement_keys: Iterable[int] = MOVEMENT_KEYS,
    ) -> None:
        if (
            not isinstance(dive_key, int)
            or isinstance(dive_key, bool)
            or dive_key < 0
        ):
            raise ValueError("Dive key must be a non-negative integer.")

        movement = frozenset(movement_keys)
        if not movement:
            raise ValueError("At least one movement key is required.")

        if any(
            not isinstance(code, int)
            or isinstance(code, bool)
            or code < 0
            for code in movement
        ):
            raise ValueError("Movement key codes must be non-negative integers.")

        if dive_key in movement:
            raise ValueError("Dive key cannot also be a movement key.")

        self.dive_key = dive_key
        self.movement_keys = movement

        self._focused = False
        self._physical_down: set[int] = set()
        self._forwarded_down: set[int] = set()
        self._quarantined: set[int] = set()
        self._dive_suppressed = False
        self._dive_forwarded = False

    @property
    def focused(self) -> bool:
        """Whether Dive is currently allowed to transform input."""
        return self._focused

    @property
    def physical_down(self) -> frozenset[int]:
        """Keys currently reported as physically held."""
        return frozenset(self._physical_down)

    @property
    def forwarded_down(self) -> frozenset[int]:
        """Keys currently held on the virtual keyboard."""
        return frozenset(self._forwarded_down)

    @property
    def quarantined_keys(self) -> frozenset[int]:
        """Held keys whose future release must be swallowed."""
        return frozenset(self._quarantined)

    @property
    def dive_suppressed(self) -> bool:
        """Whether the current Dive-key press is being withheld."""
        return self._dive_suppressed

    def set_focus(self, focused: bool) -> tuple[KeyEvent, ...]:
        """Change focus state and release/quarantine keys across transitions."""
        if not isinstance(focused, bool):
            raise TypeError("Focus state must be a boolean.")

        if focused == self._focused:
            return ()

        events = self._release_forwarded()
        self._quarantined.update(self._physical_down)
        self._dive_suppressed = False
        self._dive_forwarded = False
        self._focused = focused
        return events

    def process_key(self, code: int, value: int) -> tuple[KeyEvent, ...]:
        """Process one aggregate EV_KEY transition.

        Linux EV_KEY values:
        - 0: release
        - 1: press
        - 2: repeat

        Duplicate presses and unmatched releases are ignored.
        """
        if (
            not isinstance(code, int)
            or isinstance(code, bool)
            or code < 0
        ):
            raise ValueError("Key code must be a non-negative integer.")

        if (
            not isinstance(value, int)
            or isinstance(value, bool)
            or value not in (0, 1, 2)
        ):
            raise ValueError("Key value must be 0, 1, or 2.")

        if value == 0:
            return self._process_release(code)

        if value == 2:
            return self._process_repeat(code)

        return self._process_press(code)

    def release_all(self) -> tuple[KeyEvent, ...]:
        """Release forwarded keys and reset all tracked state."""
        events = self._release_forwarded()
        self._physical_down.clear()
        self._quarantined.clear()
        self._dive_suppressed = False
        self._dive_forwarded = False
        return events

    def _process_press(self, code: int) -> tuple[KeyEvent, ...]:
        if code in self._physical_down:
            return ()

        self._physical_down.add(code)

        if code in self._quarantined:
            return ()

        events: list[KeyEvent] = []

        if code == self.dive_key:
            if self._focused:
                eligible_movement = (
                    self.movement_keys
                    & self._physical_down
                    - self._quarantined
                )
                if eligible_movement:
                    self._emit_down(code, events)
                    self._dive_forwarded = True
                else:
                    self._dive_suppressed = True
            else:
                self._emit_down(code, events)

            return tuple(events)

        if (
            self._focused
            and self._dive_suppressed
            and code in self.movement_keys
        ):
            self._emit_down(code, events)
            self._emit_down(self.dive_key, events)
            self._dive_suppressed = False
            self._dive_forwarded = True
            return tuple(events)

        self._emit_down(code, events)
        return tuple(events)

    def _process_release(self, code: int) -> tuple[KeyEvent, ...]:
        if code not in self._physical_down:
            return ()

        self._physical_down.remove(code)

        if code in self._quarantined:
            self._quarantined.remove(code)
            if code == self.dive_key:
                self._dive_suppressed = False
                self._dive_forwarded = False
            return ()

        events: list[KeyEvent] = []

        if code == self.dive_key:
            self._dive_suppressed = False
            self._dive_forwarded = False

        self._emit_up(code, events)
        return tuple(events)

    def _process_repeat(self, code: int) -> tuple[KeyEvent, ...]:
        if code not in self._physical_down:
            return ()

        if code in self._quarantined:
            return ()

        if code == self.dive_key and self._dive_suppressed:
            return ()

        if code not in self._forwarded_down:
            return ()

        return (KeyEvent(code, 2),)

    def _emit_down(self, code: int, events: list[KeyEvent]) -> None:
        if code in self._forwarded_down:
            return

        self._forwarded_down.add(code)
        events.append(KeyEvent(code, 1))

    def _emit_up(self, code: int, events: list[KeyEvent]) -> None:
        if code not in self._forwarded_down:
            return

        self._forwarded_down.remove(code)
        events.append(KeyEvent(code, 0))

    def _release_forwarded(self) -> tuple[KeyEvent, ...]:
        """Release movement and ordinary keys before the Dive modifier."""
        ordered = sorted(
            self._forwarded_down,
            key=lambda code: (code == self.dive_key, code),
        )
        events = tuple(KeyEvent(code, 0) for code in ordered)

        self._forwarded_down.clear()
        self._dive_suppressed = False
        self._dive_forwarded = False
        return events
