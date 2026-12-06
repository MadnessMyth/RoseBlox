from types import SimpleNamespace

import pytest
from evdev import ecodes

from roseblox_dive.input_capture import KeyboardCapture
from roseblox_dive.input_pipeline import DiveInputPipeline
from roseblox_dive.input_state import (
    KEY_A,
    KEY_D,
    KEY_S,
    KEY_W,
    KEY_LEFTCTRL,
)


class FakeDevice:
    def __init__(self, path, events=None, keys=None, active_keys=None):
        self.path = path
        self.name = "Test Keyboard"
        self.events = list(events or [])
        self.keys = keys or {
            KEY_W,
            KEY_A,
            KEY_S,
            KEY_D,
            ecodes.KEY_LEFTCTRL,
            ecodes.KEY_ENTER,
        }
        self.pressed_keys = set(active_keys or ())
        self.info = SimpleNamespace(
            vendor=0x1234,
            product=0x5678,
        )
        self.grabbed = False
        self.closed = False
        self.grab_calls = 0
        self.ungrab_calls = 0

    def capabilities(self, absinfo=False):
        return {ecodes.EV_KEY: list(self.keys)}

    def active_keys(self):
        return sorted(self.pressed_keys)

    def grab(self):
        self.grabbed = True
        self.grab_calls += 1

    def ungrab(self):
        self.grabbed = False
        self.ungrab_calls += 1

    def read(self):
        events = self.events
        self.events = []
        return events

    def close(self):
        self.closed = True


class FakeKeyboard:
    def __init__(self, **kwargs):
        self.key_codes = kwargs["key_codes"]
        self.events = []
        self.released = False
        self.closed = False

    def write_many(self, events):
        self.events.extend(events)

    def release_all(self):
        self.released = True

    def close(self):
        self.closed = True


def key_event(code, value):
    return SimpleNamespace(
        type=ecodes.EV_KEY,
        code=code,
        value=value,
    )


def syn_event(code):
    return SimpleNamespace(
        type=ecodes.EV_SYN,
        code=code,
        value=0,
    )


def run_capture(device, *, select_fn=None, **kwargs):
    keyboard_instances = []
    holder = {}

    def keyboard_factory(**factory_kwargs):
        keyboard = FakeKeyboard(**factory_kwargs)
        keyboard_instances.append(keyboard)
        return keyboard

    calls = 0

    def fake_select(readers, writers, errors, timeout):
        nonlocal calls
        calls += 1

        if select_fn:
            result = select_fn(readers, writers, errors, timeout)

            if not result[0]:
                holder["capture"].stop()

            return result

        if device.events:
            return readers, [], []

        holder["capture"].stop()
        return [], [], []

    capture = KeyboardCapture(
        device.path,
        device_factory=lambda path: device,
        keyboard_factory=keyboard_factory,
        select_fn=fake_select,
        sysfs_root=kwargs.pop("sysfs_root", "/nonexistent"),
        **kwargs,
    )

    holder["capture"] = capture
    capture.run()

    return capture, keyboard_instances


def test_forwards_physical_key_events():
    device = FakeDevice(
        "/dev/input/event9",
        events=[
            key_event(KEY_W, 1),
            key_event(KEY_W, 0),
        ],
    )

    capture, keyboards = run_capture(device)

    assert len(keyboards) == 1
    assert [(event.code, event.value) for event in keyboards[0].events] == [
        (KEY_W, 1),
        (KEY_W, 0),
    ]
    assert not capture.running


def test_passes_complete_key_capabilities_to_output():
    keys = {
        KEY_W,
        KEY_A,
        KEY_S,
        KEY_D,
        ecodes.KEY_LEFTCTRL,
        ecodes.KEY_ENTER,
        ecodes.KEY_F12,
    }
    device = FakeDevice("/dev/input/event9", keys=keys)

    _, keyboards = run_capture(device)

    assert set(keyboards[0].key_codes) == keys


def test_grabs_and_ungrabs_selected_device():
    device = FakeDevice("/dev/input/event9")

    run_capture(device)

    assert device.grab_calls == 1
    assert device.ungrab_calls == 1
    assert not device.grabbed


def test_closes_device_and_virtual_keyboard():
    device = FakeDevice("/dev/input/event9")

    _, keyboards = run_capture(device)

    assert device.closed
    assert keyboards[0].released
    assert keyboards[0].closed


def test_ignores_non_key_events():
    device = FakeDevice(
        "/dev/input/event9",
        events=[
            SimpleNamespace(
                type=ecodes.EV_MSC,
                code=ecodes.MSC_SCAN,
                value=1,
            ),
            key_event(KEY_W, 1),
        ],
    )

    _, keyboards = run_capture(device)

    assert [(event.code, event.value) for event in keyboards[0].events] == [
        (KEY_W, 1),
        (KEY_W, 0),
    ]


def test_rejects_virtual_device(tmp_path):
    device = FakeDevice("/dev/input/event28")

    device_dir = tmp_path / "event28"
    device_dir.mkdir()
    (device_dir / "device").symlink_to("/sys/devices/virtual/input/input1")

    with pytest.raises(ValueError, match="virtual"):
        run_capture(
            device,
            sysfs_root=tmp_path,
            allow_virtual=False,
        )

    assert device.grab_calls == 0


def test_can_explicitly_allow_virtual_device(tmp_path):
    device = FakeDevice("/dev/input/event28")

    device_dir = tmp_path / "event28"
    device_dir.mkdir()
    (device_dir / "device").symlink_to("/sys/devices/virtual/input/input1")

    capture, _ = run_capture(
        device,
        sysfs_root=tmp_path,
        allow_virtual=True,
    )

    assert not capture.running
    assert device.grab_calls == 1


def test_rejects_device_without_wasd():
    device = FakeDevice(
        "/dev/input/event9",
        keys={KEY_W, KEY_A, KEY_S},
    )

    with pytest.raises(ValueError, match="WASD"):
        run_capture(device)

    assert device.grab_calls == 0
    assert device.closed


def test_does_not_grab_when_output_creation_fails():
    device = FakeDevice("/dev/input/event9")

    def broken_keyboard_factory(**kwargs):
        raise RuntimeError("uinput unavailable")

    capture = KeyboardCapture(
        device.path,
        device_factory=lambda path: device,
        keyboard_factory=broken_keyboard_factory,
        sysfs_root="/nonexistent",
    )

    with pytest.raises(RuntimeError, match="uinput unavailable"):
        capture.run()

    assert device.grab_calls == 0
    assert device.closed
    assert not capture.running


def test_stop_before_run_still_cleans_up():
    device = FakeDevice("/dev/input/event9")
    capture = KeyboardCapture(
        device.path,
        device_factory=lambda path: device,
        keyboard_factory=FakeKeyboard,
        select_fn=lambda *args: ([], [], []),
        sysfs_root="/nonexistent",
    )

    capture.stop()
    capture.run()

    assert device.grab_calls == 1
    assert device.ungrab_calls == 1
    assert device.closed


def test_capture_instance_cannot_run_twice():
    device = FakeDevice("/dev/input/event9")
    capture, _ = run_capture(device)

    with pytest.raises(RuntimeError, match="only run once"):
        capture.run()


def test_recovers_dropped_key_release():
    device = FakeDevice(
        "/dev/input/event9",
        events=[
            key_event(KEY_W, 1),
            syn_event(ecodes.SYN_DROPPED),
            key_event(KEY_W, 0),
            syn_event(ecodes.SYN_REPORT),
        ],
        active_keys=set(),
    )

    _, keyboards = run_capture(device)

    assert [(event.code, event.value) for event in keyboards[0].events] == [
        (KEY_W, 1),
        (KEY_W, 0),
    ]


def test_recovers_dropped_key_press():
    device = FakeDevice(
        "/dev/input/event9",
        events=[
            syn_event(ecodes.SYN_DROPPED),
            key_event(KEY_W, 1),
            syn_event(ecodes.SYN_REPORT),
        ],
        active_keys={KEY_W},
    )

    _, keyboards = run_capture(device)

    assert [(event.code, event.value) for event in keyboards[0].events] == [
        (KEY_W, 1),
        (KEY_W, 0),
    ]


def test_ignores_events_between_dropped_and_report():
    device = FakeDevice(
        "/dev/input/event9",
        events=[
            syn_event(ecodes.SYN_DROPPED),
            key_event(KEY_A, 1),
            key_event(KEY_W, 1),
            syn_event(ecodes.SYN_REPORT),
        ],
        active_keys={KEY_W},
    )

    _, keyboards = run_capture(device)

    assert [(event.code, event.value) for event in keyboards[0].events] == [
        (KEY_W, 1),
        (KEY_W, 0),
    ]


def test_discards_remainder_of_recovery_batch():
    device = FakeDevice(
        "/dev/input/event9",
        events=[
            syn_event(ecodes.SYN_DROPPED),
            syn_event(ecodes.SYN_REPORT),
            key_event(KEY_A, 1),
        ],
        active_keys=set(),
    )

    _, keyboards = run_capture(device)

    assert keyboards[0].events == []


def test_disconnect_releases_held_keys_and_cleans_up():
    device = FakeDevice("/dev/input/event9")
    keyboards = []

    def disconnected_read():
        yield key_event(KEY_W, 1)
        raise OSError("device disconnected")

    device.read = disconnected_read

    def keyboard_factory(**kwargs):
        keyboard = FakeKeyboard(**kwargs)
        keyboards.append(keyboard)
        return keyboard

    capture = KeyboardCapture(
        device.path,
        device_factory=lambda path: device,
        keyboard_factory=keyboard_factory,
        select_fn=lambda readers, writers, errors, timeout: (
            readers,
            [],
            [],
        ),
        sysfs_root="/nonexistent",
    )

    with pytest.raises(OSError, match="device disconnected"):
        capture.run()

    assert [(event.code, event.value) for event in keyboards[0].events] == [
        (KEY_W, 1),
        (KEY_W, 0),
    ]

    assert keyboards[0].released
    assert keyboards[0].closed
    assert device.ungrab_calls == 1
    assert device.closed
    assert not capture.running


def test_blocking_read_does_not_terminate_capture():
    device = FakeDevice("/dev/input/event9")
    reads = 0
    keyboards = []
    capture_holder = {}

    def read_with_empty_queue():
        nonlocal reads
        reads += 1

        if reads == 1:
            return iter([key_event(KEY_W, 1)])

        raise BlockingIOError

    device.read = read_with_empty_queue

    def keyboard_factory(**kwargs):
        keyboard = FakeKeyboard(**kwargs)
        keyboards.append(keyboard)
        return keyboard

    def selector(readers, writers, errors, timeout):
        if reads >= 2:
            capture_holder["capture"].stop()
        return readers, [], []

    capture = KeyboardCapture(
        device.path,
        device_factory=lambda path: device,
        keyboard_factory=keyboard_factory,
        select_fn=selector,
        sysfs_root="/nonexistent",
    )
    capture_holder["capture"] = capture
    capture.run()

    assert reads >= 2
    assert not capture.running
    assert device.closed
    assert keyboards[0].closed


def test_recovers_multiple_dropped_event_cycles():
    device = FakeDevice("/dev/input/event9")

    batches = [
        [
            key_event(KEY_W, 1),
            syn_event(ecodes.SYN_DROPPED),
            key_event(KEY_W, 0),
            syn_event(ecodes.SYN_REPORT),
        ],
        [
            syn_event(ecodes.SYN_DROPPED),
            key_event(KEY_W, 1),
            syn_event(ecodes.SYN_REPORT),
        ],
    ]

    device.read = lambda: batches.pop(0)

    snapshots = iter(
        [
            set(),
            {KEY_W},
        ]
    )
    device.active_keys = lambda: next(snapshots)

    def selector(readers, writers, errors, timeout):
        if batches:
            return readers, [], []

        return [], [], []

    _, keyboards = run_capture(
        device,
        select_fn=selector,
    )

    assert [(event.code, event.value) for event in keyboards[0].events] == [
        (KEY_W, 1),
        (KEY_W, 0),
        (KEY_W, 1),
        (KEY_W, 0),
    ]


class FailingCleanupPipeline:
    def __init__(self, **kwargs):
        self.released = False

    def set_focus(self, focused):
        pass

    def process(self, device_id, code, value):
        return ()

    def sync_device(self, device_id, pressed_keys):
        return ()

    def release_all(self):
        self.released = True
        raise RuntimeError("pipeline release failed")


def test_pipeline_cleanup_failure_does_not_skip_remaining_cleanup():
    device = FakeDevice("/dev/input/event9")
    keyboards = []
    capture_holder = {}

    def keyboard_factory(**kwargs):
        keyboard = FakeKeyboard(**kwargs)
        keyboards.append(keyboard)
        return keyboard

    def stop_selector(*args):
        capture_holder["capture"].stop()
        return [], [], []

    capture = KeyboardCapture(
        device.path,
        device_factory=lambda path: device,
        keyboard_factory=keyboard_factory,
        pipeline_factory=FailingCleanupPipeline,
        select_fn=stop_selector,
        sysfs_root="/nonexistent",
    )
    capture_holder["capture"] = capture

    with pytest.raises(ExceptionGroup, match="cleanup failed") as exc_info:
        capture.run()

    assert any(
        str(error) == "pipeline release failed" for error in exc_info.value.exceptions
    )
    assert keyboards[0].released
    assert keyboards[0].closed
    assert device.ungrab_calls == 1
    assert device.closed
    assert not capture.running


def test_ungrab_failure_does_not_skip_device_closure():
    device = FakeDevice("/dev/input/event9")
    capture_holder = {}

    def broken_ungrab():
        device.ungrab_calls += 1
        raise OSError("ungrab failed")

    device.ungrab = broken_ungrab

    def stop_selector(*args):
        capture_holder["capture"].stop()
        return [], [], []

    capture = KeyboardCapture(
        device.path,
        device_factory=lambda path: device,
        keyboard_factory=FakeKeyboard,
        select_fn=stop_selector,
        sysfs_root="/nonexistent",
    )
    capture_holder["capture"] = capture

    with pytest.raises(ExceptionGroup, match="cleanup failed") as exc_info:
        capture.run()

    assert any(str(error) == "ungrab failed" for error in exc_info.value.exceptions)
    assert device.closed
    assert not capture.running


def test_capture_error_remains_primary_when_cleanup_fails():
    device = FakeDevice("/dev/input/event9")

    def broken_ungrab():
        raise OSError("ungrab failed")

    device.ungrab = broken_ungrab

    def broken_read():
        raise RuntimeError("capture failed")

    device.read = broken_read

    capture = KeyboardCapture(
        device.path,
        device_factory=lambda path: device,
        keyboard_factory=FakeKeyboard,
        select_fn=lambda readers, writers, errors, timeout: (
            readers,
            [],
            [],
        ),
        sysfs_root="/nonexistent",
    )

    with pytest.raises(RuntimeError, match="capture failed") as exc_info:
        capture.run()

    assert any("ungrab failed" in note for note in exc_info.value.__notes__)
    assert device.closed
    assert not capture.running


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def make_scheduled_capture():
    clock = FakeClock()
    capture = KeyboardCapture(
        "/dev/input/event9",
        dive_activation_delay=0.016,
        clock=clock,
    )
    keyboard = FakeKeyboard(key_codes=())
    pipeline = DiveInputPipeline()
    pipeline.set_focus(True)

    # The Dive key is pressed first and suppressed by the pipeline.
    pipeline.process("keyboard", KEY_LEFTCTRL, 1)

    # The first movement press produces movement-down followed by Ctrl-down.
    events = pipeline.process("keyboard", KEY_W, 1)
    capture._forward_events(keyboard, events)

    return capture, keyboard, pipeline, clock


def event_pairs(keyboard):
    return [(event.code, event.value) for event in keyboard.events]


def test_delayed_dive_activation_fires_while_movement_is_held():
    capture, keyboard, _, clock = make_scheduled_capture()

    assert event_pairs(keyboard) == [(KEY_W, 1)]

    clock.advance(0.016)
    capture._flush_pending_activation(keyboard)

    assert event_pairs(keyboard) == [
        (KEY_W, 1),
        (KEY_LEFTCTRL, 1),
    ]


def test_delayed_dive_activation_is_cancelled_on_early_release():
    capture, keyboard, pipeline, clock = make_scheduled_capture()

    release_events = pipeline.process("keyboard", KEY_W, 0)
    capture._forward_events(keyboard, release_events)

    clock.advance(0.1)
    capture._flush_pending_activation(keyboard)

    assert event_pairs(keyboard) == [
        (KEY_W, 1),
        (KEY_W, 0),
    ]


def test_focus_loss_releases_forwarded_keys_and_quarantines_held_keys():
    capture, keyboard, pipeline, clock = make_scheduled_capture()

    # Let the delayed Ctrl press reach the virtual keyboard.
    clock.advance(0.016)
    capture._flush_pending_activation(keyboard)

    assert event_pairs(keyboard) == [
        (KEY_W, 1),
        (KEY_LEFTCTRL, 1),
    ]

    # Losing focus releases forwarded keys and quarantines physical keys.
    release_events = pipeline.set_focus(False)
    capture._forward_events(keyboard, release_events)
    capture._movement_down.clear()

    assert set(event_pairs(keyboard)[-2:]) == {
        (KEY_W, 0),
        (KEY_LEFTCTRL, 0),
    }

    # Regaining focus must not leak repeats from keys held across the change.
    pipeline.set_focus(True)
    assert pipeline.process("keyboard", KEY_W, 2) == ()

    # Physical releases clear quarantine.
    assert pipeline.process("keyboard", KEY_W, 0) == ()
    assert pipeline.process("keyboard", KEY_LEFTCTRL, 0) == ()

    # A fresh press after release can activate Dive normally.
    pipeline.process("keyboard", KEY_LEFTCTRL, 1)
    new_events = pipeline.process("keyboard", KEY_W, 1)
    capture._forward_events(keyboard, new_events)

    assert event_pairs(keyboard)[-1] == (KEY_W, 1)
    assert capture._pending_activation_deadline is not None
