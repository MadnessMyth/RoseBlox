import pytest

from roseblox_dive import input_output
from roseblox_dive.input_output import OUTPUT_KEYS, VirtualKeyboard
from roseblox_dive.input_state import KEY_A, KEY_LEFTCTRL, KEY_W, KeyEvent


class FakeUInput:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.events = []
        self.sync_count = 0
        self.closed = False

    def write(self, event_type, code, value):
        self.events.append((event_type, code, value))

    def syn(self):
        self.sync_count += 1

    def close(self):
        self.closed = True


@pytest.fixture
def fake_uinput(monkeypatch):
    devices = []

    def create_device(**kwargs):
        device = FakeUInput(**kwargs)
        devices.append(device)
        return device

    monkeypatch.setattr(input_output, "UInput", create_device)
    return devices


def test_creates_virtual_keyboard(fake_uinput):
    keyboard = VirtualKeyboard()

    assert len(fake_uinput) == 1
    assert fake_uinput[0].kwargs["name"] == "RoseBlox Dive"
    assert fake_uinput[0].kwargs["events"] == {
        input_output.ecodes.EV_KEY: sorted(OUTPUT_KEYS)
    }
    assert not keyboard.closed


def test_custom_device_identity(fake_uinput):
    VirtualKeyboard(name="Test Keyboard", vendor=123, product=456)

    assert fake_uinput[0].kwargs["name"] == "Test Keyboard"
    assert fake_uinput[0].kwargs["vendor"] == 123
    assert fake_uinput[0].kwargs["product"] == 456


def test_write_press_and_release(fake_uinput):
    keyboard = VirtualKeyboard()
    device = fake_uinput[0]

    keyboard.write(KeyEvent(KEY_W, 1))
    keyboard.write(KeyEvent(KEY_W, 0))

    assert device.events == [
        (input_output.ecodes.EV_KEY, KEY_W, 1),
        (input_output.ecodes.EV_KEY, KEY_W, 0),
    ]
    assert device.sync_count == 2
    assert not keyboard.pressed_keys


def test_pressed_keys_tracks_state(fake_uinput):
    keyboard = VirtualKeyboard()

    keyboard.write(KeyEvent(KEY_W, 1))
    keyboard.write(KeyEvent(KEY_A, 1))

    assert keyboard.pressed_keys == frozenset({KEY_W, KEY_A})

    keyboard.write(KeyEvent(KEY_W, 0))

    assert keyboard.pressed_keys == frozenset({KEY_A})


def test_repeat_does_not_change_pressed_state(fake_uinput):
    keyboard = VirtualKeyboard()

    keyboard.write(KeyEvent(KEY_W, 1))
    keyboard.write(KeyEvent(KEY_W, 2))

    assert keyboard.pressed_keys == frozenset({KEY_W})


def test_write_many(fake_uinput):
    keyboard = VirtualKeyboard()

    keyboard.write_many(
        [
            KeyEvent(KEY_LEFTCTRL, 1),
            KeyEvent(KEY_W, 1),
            KeyEvent(KEY_W, 0),
            KeyEvent(KEY_LEFTCTRL, 0),
        ]
    )

    assert len(fake_uinput[0].events) == 4
    assert fake_uinput[0].sync_count == 4
    assert not keyboard.pressed_keys


def test_unsupported_key_is_rejected(fake_uinput):
    keyboard = VirtualKeyboard()

    with pytest.raises(ValueError):
        keyboard.write(KeyEvent(999, 1))

    assert not fake_uinput[0].events


@pytest.mark.parametrize("value", [-1, 3, True, 1.5, "1"])
def test_invalid_event_value_is_rejected(fake_uinput, value):
    keyboard = VirtualKeyboard()

    with pytest.raises(ValueError):
        keyboard.write(KeyEvent(KEY_W, value))

    assert not fake_uinput[0].events


@pytest.mark.parametrize("code", [-1, True, 1.5, "17"])
def test_invalid_key_code_is_rejected(fake_uinput, code):
    keyboard = VirtualKeyboard()

    with pytest.raises(ValueError):
        keyboard.write(KeyEvent(code, 1))

    assert not fake_uinput[0].events


def test_release_all_releases_keys_in_sorted_order(fake_uinput):
    keyboard = VirtualKeyboard()
    device = fake_uinput[0]

    keyboard.write(KeyEvent(KEY_W, 1))
    keyboard.write(KeyEvent(KEY_LEFTCTRL, 1))
    device.events.clear()
    device.sync_count = 0

    keyboard.release_all()

    assert device.events == [
        (input_output.ecodes.EV_KEY, KEY_W, 0),
        (input_output.ecodes.EV_KEY, KEY_LEFTCTRL, 0),
    ]
    assert device.sync_count == 1
    assert not keyboard.pressed_keys


def test_release_all_does_not_sync_when_nothing_is_pressed(fake_uinput):
    keyboard = VirtualKeyboard()
    device = fake_uinput[0]

    keyboard.release_all()

    assert device.events == []
    assert device.sync_count == 0


def test_close_releases_keys_and_closes_device(fake_uinput):
    keyboard = VirtualKeyboard()
    device = fake_uinput[0]

    keyboard.write(KeyEvent(KEY_W, 1))
    keyboard.close()

    assert device.events[-1] == (
        input_output.ecodes.EV_KEY,
        KEY_W,
        0,
    )
    assert device.closed
    assert keyboard.closed
    assert not keyboard.pressed_keys


def test_close_is_idempotent(fake_uinput):
    keyboard = VirtualKeyboard()
    device = fake_uinput[0]

    keyboard.close()
    keyboard.close()

    assert device.closed


def test_write_after_close_is_rejected(fake_uinput):
    keyboard = VirtualKeyboard()
    keyboard.close()

    with pytest.raises(RuntimeError):
        keyboard.write(KeyEvent(KEY_W, 1))


def test_context_manager_closes_device(fake_uinput):
    with VirtualKeyboard() as keyboard:
        keyboard.write(KeyEvent(KEY_W, 1))
        device = fake_uinput[0]
        assert not device.closed

    assert device.closed
    assert keyboard.closed


def test_closed_context_manager_cannot_be_reentered(fake_uinput):
    keyboard = VirtualKeyboard()
    keyboard.close()

    with pytest.raises(RuntimeError):
        keyboard.__enter__()


def test_custom_key_capabilities(fake_uinput):
    keyboard = VirtualKeyboard(key_codes={KEY_A, 57})

    assert keyboard.supported_keys == frozenset({*OUTPUT_KEYS, KEY_A, 57})
    assert fake_uinput[0].kwargs["events"][input_output.ecodes.EV_KEY] == sorted(
        keyboard.supported_keys
    )


def test_custom_key_can_be_forwarded(fake_uinput):
    keyboard = VirtualKeyboard(key_codes={57})

    keyboard.write(KeyEvent(57, 1))
    keyboard.write(KeyEvent(57, 0))

    assert fake_uinput[0].events == [
        (input_output.ecodes.EV_KEY, 57, 1),
        (input_output.ecodes.EV_KEY, 57, 0),
    ]
