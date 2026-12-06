"""Connect physical keyboard aggregation to the Dive state machine."""

from __future__ import annotations

from collections.abc import Hashable, Iterable

from roseblox_dive.input_devices import (
    KeyEvent as AggregateKeyEvent,
    KeyboardEventAggregator,
)
from roseblox_dive.input_state import (
    DiveKeyStateMachine,
    KeyEvent,
)


class DiveInputPipeline:
    """Transform aggregated physical keyboard events into output events."""

    def __init__(
        self,
        *,
        dive_key: int = 29,
        movement_keys: Iterable[int] = (17, 30, 31, 32),
    ) -> None:
        self.aggregator = KeyboardEventAggregator()
        self.state = DiveKeyStateMachine(
            dive_key=dive_key,
            movement_keys=movement_keys,
        )

    def add_device(self, device_id: Hashable) -> None:
        self.aggregator.add_device(device_id)

    def process(
        self,
        device_id: Hashable,
        code: int,
        value: int,
    ) -> tuple[KeyEvent, ...]:
        """Process an event from one physical keyboard."""
        aggregate_events = self.aggregator.process(
            device_id,
            code,
            value,
        )
        return self._transform(aggregate_events)

    def sync_device(
        self,
        device_id: Hashable,
        pressed_keys: Iterable[int],
    ) -> tuple[KeyEvent, ...]:
        """Reconcile one physical device with its current key state."""
        aggregate_events = self.aggregator.sync_device(
            device_id,
            pressed_keys,
        )
        return self._transform(aggregate_events)

    def remove_device(self, device_id: Hashable) -> tuple[KeyEvent, ...]:
        """Remove a device and transform any resulting key releases."""
        aggregate_events = self.aggregator.remove_device(device_id)
        return self._transform(aggregate_events)

    def set_focus(self, focused: bool) -> tuple[KeyEvent, ...]:
        """Update focus and release/quarantine state as needed."""
        return self.state.set_focus(focused)

    def release_all(self) -> tuple[KeyEvent, ...]:
        """Release output keys and reset all physical-device state."""
        aggregate_events = self.aggregator.release_all()
        state_events = self.state.release_all()

        # State releases are authoritative: they include keys that may have
        # been forwarded even if the aggregator no longer tracks them.
        del aggregate_events
        return state_events

    def _transform(
        self,
        events: Iterable[AggregateKeyEvent],
    ) -> tuple[KeyEvent, ...]:
        output = []

        for event in events:
            output.extend(self.state.process_key(event.code, event.value))

        return tuple(output)
