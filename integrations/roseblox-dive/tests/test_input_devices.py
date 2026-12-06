import pytest

from roseblox_dive.input_devices import KeyEvent, KeyboardEventAggregator


def test_first_press_emits_down():
    agg = KeyboardEventAggregator()
    assert agg.process("a", 29, 1) == (KeyEvent(29, 1),)


def test_second_keyboard_does_not_duplicate_press():
    agg = KeyboardEventAggregator()
    agg.process("a", 29, 1)
    assert agg.process("b", 29, 1) == ()


def test_release_waits_for_last_keyboard():
    agg = KeyboardEventAggregator()
    agg.process("a", 29, 1)
    agg.process("b", 29, 1)
    assert agg.process("a", 29, 0) == ()
    assert agg.process("b", 29, 0) == (KeyEvent(29, 0),)


def test_duplicate_press_is_ignored():
    agg = KeyboardEventAggregator()
    agg.process("a", 29, 1)
    assert agg.process("a", 29, 1) == ()


def test_unmatched_release_is_ignored():
    agg = KeyboardEventAggregator()
    assert agg.process("a", 29, 0) == ()


def test_repeat_for_single_holder():
    agg = KeyboardEventAggregator()
    agg.process("a", 29, 1)
    assert agg.process("a", 29, 2) == (KeyEvent(29, 2),)


def test_repeat_for_multiple_holders_is_suppressed():
    agg = KeyboardEventAggregator()
    agg.process("a", 29, 1)
    agg.process("b", 29, 1)
    assert agg.process("a", 29, 2) == ()


def test_disconnect_releases_held_keys():
    agg = KeyboardEventAggregator()
    agg.process("a", 30, 1)
    agg.process("a", 31, 1)
    assert agg.remove_device("a") == (KeyEvent(30, 0), KeyEvent(31, 0))


def test_disconnect_preserves_other_keyboard_hold():
    agg = KeyboardEventAggregator()
    agg.process("a", 29, 1)
    agg.process("b", 29, 1)
    assert agg.remove_device("a") == ()
    assert agg.remove_device("b") == (KeyEvent(29, 0),)


def test_unknown_disconnect_is_safe():
    assert KeyboardEventAggregator().remove_device("unknown") == ()


def test_release_all_clears_state():
    agg = KeyboardEventAggregator()
    agg.process("a", 31, 1)
    agg.process("b", 29, 1)
    assert agg.release_all() == (KeyEvent(29, 0), KeyEvent(31, 0))
    assert not agg.pressed_keys
    assert not agg.devices


@pytest.mark.parametrize("value", [-1, 3, True, 1.5, "1"])
def test_invalid_event_value(value):
    with pytest.raises(ValueError):
        KeyboardEventAggregator().process("a", 29, value)
