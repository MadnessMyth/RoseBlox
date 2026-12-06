from roseblox_dive.input_pipeline import DiveInputPipeline
from roseblox_dive.input_state import (
    KEY_A,
    KEY_D,
    KEY_LEFTCTRL,
    KEY_S,
    KEY_W,
    KeyEvent,
)


def focused_pipeline():
    pipeline = DiveInputPipeline()
    pipeline.set_focus(True)
    return pipeline


def test_modifier_then_movement_across_devices():
    pipeline = focused_pipeline()
    assert pipeline.process("a", KEY_LEFTCTRL, 1) == ()
    assert pipeline.process("b", KEY_W, 1) == (
        KeyEvent(KEY_W, 1), KeyEvent(KEY_LEFTCTRL, 1)
    )


def test_movement_then_modifier_across_devices():
    pipeline = focused_pipeline()
    assert pipeline.process("a", KEY_W, 1) == (KeyEvent(KEY_W, 1),)
    assert pipeline.process("b", KEY_LEFTCTRL, 1) == (
        KeyEvent(KEY_LEFTCTRL, 1),
    )


def test_modifier_release_waits_for_last_device():
    pipeline = focused_pipeline()
    pipeline.process("a", KEY_LEFTCTRL, 1)
    pipeline.process("b", KEY_LEFTCTRL, 1)
    pipeline.process("a", KEY_W, 1)
    assert pipeline.process("a", KEY_LEFTCTRL, 0) == ()
    assert pipeline.process("b", KEY_LEFTCTRL, 0) == (
        KeyEvent(KEY_LEFTCTRL, 0),
    )


def test_disconnect_releases_keys():
    pipeline = focused_pipeline()
    pipeline.process("a", KEY_W, 1)
    assert pipeline.remove_device("a") == (KeyEvent(KEY_W, 0),)


def test_disconnect_preserves_other_device_hold():
    pipeline = focused_pipeline()
    pipeline.process("a", KEY_W, 1)
    pipeline.process("b", KEY_W, 1)
    assert pipeline.remove_device("a") == ()
    assert pipeline.remove_device("b") == (KeyEvent(KEY_W, 0),)


def test_focus_loss_releases_forwarded_keys():
    pipeline = focused_pipeline()
    pipeline.process("a", KEY_LEFTCTRL, 1)
    pipeline.process("a", KEY_W, 1)
    assert pipeline.set_focus(False) == (
        KeyEvent(KEY_W, 0), KeyEvent(KEY_LEFTCTRL, 0)
    )


def test_focus_loss_quarantines_held_keys():
    pipeline = focused_pipeline()
    pipeline.process("a", KEY_W, 1)
    pipeline.process("b", KEY_A, 1)
    assert pipeline.set_focus(False) == (
        KeyEvent(KEY_W, 0), KeyEvent(KEY_A, 0)
    )
    assert pipeline.process("a", KEY_W, 0) == ()
    assert pipeline.process("b", KEY_A, 0) == ()


def test_unfocused_input_passes_through():
    pipeline = DiveInputPipeline()
    assert pipeline.process("a", KEY_LEFTCTRL, 1) == (
        KeyEvent(KEY_LEFTCTRL, 1),
    )


def test_all_movement_keys_trigger_null_bind():
    pipeline = focused_pipeline()
    for key in (KEY_W, KEY_A, KEY_S, KEY_D):
        pipeline.process("a", KEY_LEFTCTRL, 1)
        assert pipeline.process("a", key, 1) == (
                KeyEvent(key, 1), KeyEvent(KEY_LEFTCTRL, 1)
        )
        pipeline.process("a", key, 0)
        pipeline.process("a", KEY_LEFTCTRL, 0)


def test_release_all_clears_state():
    pipeline = focused_pipeline()
    pipeline.process("a", KEY_W, 1)
    assert pipeline.release_all() == (KeyEvent(KEY_W, 0),)
    assert not pipeline.aggregator.pressed_keys
    assert not pipeline.state.forwarded_down
