import pytest
from roseblox_dive.input_state import (
    KEY_A,
    KEY_D,
    KEY_LEFTCTRL,
    KEY_S,
    KEY_W,
    DiveKeyStateMachine,
    KeyEvent,
)


def focused_machine():
    machine = DiveKeyStateMachine()
    assert machine.set_focus(True) == ()
    return machine


def test_dive_key_is_suppressed_until_movement():
    machine = focused_machine()

    assert machine.process_key(KEY_LEFTCTRL, 1) == ()
    assert machine.dive_suppressed
    assert machine.process_key(KEY_LEFTCTRL, 0) == ()
    assert machine.forwarded_down == frozenset()


@pytest.mark.parametrize("movement", [KEY_W, KEY_A, KEY_S, KEY_D])
def test_first_movement_passes_dive_key_through(movement):
    machine = focused_machine()

    assert machine.process_key(KEY_LEFTCTRL, 1) == ()
    assert machine.process_key(movement, 1) == (
        KeyEvent(movement, 1),
        KeyEvent(KEY_LEFTCTRL, 1),
    )
    assert machine.process_key(movement, 0) == (KeyEvent(movement, 0),)
    assert machine.process_key(KEY_LEFTCTRL, 0) == (
        KeyEvent(KEY_LEFTCTRL, 0),
    )


def test_dive_key_passes_immediately_when_movement_is_already_held():
    machine = focused_machine()

    assert machine.process_key(KEY_W, 1) == (KeyEvent(KEY_W, 1),)
    assert machine.process_key(KEY_LEFTCTRL, 1) == (
        KeyEvent(KEY_LEFTCTRL, 1),
    )
    assert machine.process_key(KEY_LEFTCTRL, 0) == (
        KeyEvent(KEY_LEFTCTRL, 0),
    )
    assert machine.process_key(KEY_W, 0) == (KeyEvent(KEY_W, 0),)


def test_only_first_movement_key_triggers_suppressed_modifier():
    machine = focused_machine()

    assert machine.process_key(KEY_LEFTCTRL, 1) == ()
    assert machine.process_key(KEY_W, 1) == (
        KeyEvent(KEY_W, 1),
        KeyEvent(KEY_LEFTCTRL, 1),
    )
    assert machine.process_key(KEY_A, 1) == (KeyEvent(KEY_A, 1),)
    assert machine.forwarded_down == frozenset(
        {KEY_LEFTCTRL, KEY_W, KEY_A}
    )


def test_suppressed_modifier_release_does_not_reach_output():
    machine = focused_machine()

    assert machine.process_key(KEY_LEFTCTRL, 1) == ()
    assert machine.process_key(KEY_LEFTCTRL, 0) == ()
    assert machine.forwarded_down == frozenset()


def test_other_keys_pass_while_modifier_is_suppressed():
    machine = focused_machine()

    assert machine.process_key(KEY_LEFTCTRL, 1) == ()
    assert machine.process_key(57, 1) == (KeyEvent(57, 1),)
    assert machine.process_key(57, 0) == (KeyEvent(57, 0),)
    assert machine.process_key(KEY_LEFTCTRL, 0) == ()


def test_suppressed_modifier_repeat_is_not_forwarded():
    machine = focused_machine()

    assert machine.process_key(KEY_LEFTCTRL, 1) == ()
    assert machine.process_key(KEY_LEFTCTRL, 2) == ()


def test_forwarded_modifier_and_movement_repeats_are_preserved():
    machine = focused_machine()

    machine.process_key(KEY_LEFTCTRL, 1)
    machine.process_key(KEY_W, 1)

    assert machine.process_key(KEY_LEFTCTRL, 2) == (
        KeyEvent(KEY_LEFTCTRL, 2),
    )
    assert machine.process_key(KEY_W, 2) == (KeyEvent(KEY_W, 2),)


def test_unmatched_release_is_ignored():
    machine = focused_machine()

    assert machine.process_key(KEY_W, 0) == ()


def test_duplicate_press_is_ignored():
    machine = focused_machine()

    assert machine.process_key(KEY_W, 1) == (KeyEvent(KEY_W, 1),)
    assert machine.process_key(KEY_W, 1) == ()


def test_unfocused_input_is_forwarded_without_transformation():
    machine = DiveKeyStateMachine()

    assert machine.process_key(KEY_LEFTCTRL, 1) == (
        KeyEvent(KEY_LEFTCTRL, 1),
    )
    assert machine.process_key(KEY_W, 1) == (KeyEvent(KEY_W, 1),)


def test_focus_loss_while_modifier_is_suppressed_quarantines_it():
    machine = focused_machine()

    assert machine.process_key(KEY_LEFTCTRL, 1) == ()
    assert machine.set_focus(False) == ()
    assert machine.quarantined_keys == frozenset({KEY_LEFTCTRL})

    assert machine.process_key(KEY_W, 1) == (KeyEvent(KEY_W, 1),)
    assert machine.process_key(KEY_LEFTCTRL, 0) == ()
    assert KEY_LEFTCTRL not in machine.quarantined_keys


def test_focus_loss_releases_forwarded_keys_before_modifier():
    machine = focused_machine()

    machine.process_key(KEY_LEFTCTRL, 1)
    machine.process_key(KEY_W, 1)

    assert machine.set_focus(False) == (
        KeyEvent(KEY_W, 0),
        KeyEvent(KEY_LEFTCTRL, 0),
    )
    assert machine.forwarded_down == frozenset()
    assert machine.quarantined_keys == frozenset(
        {KEY_LEFTCTRL, KEY_W}
    )


def test_quarantined_releases_do_not_leak_after_focus_loss():
    machine = focused_machine()

    machine.process_key(KEY_LEFTCTRL, 1)
    machine.process_key(KEY_W, 1)
    machine.set_focus(False)

    assert machine.process_key(KEY_W, 0) == ()
    assert machine.process_key(KEY_LEFTCTRL, 0) == ()
    assert machine.quarantined_keys == frozenset()


def test_focus_regain_does_not_forward_keys_already_held():
    machine = focused_machine()

    machine.process_key(KEY_W, 1)
    assert machine.set_focus(False) == (KeyEvent(KEY_W, 0),)
    assert machine.set_focus(True) == ()

    assert machine.process_key(KEY_W, 2) == ()
    assert machine.process_key(KEY_W, 1) == ()
    assert machine.process_key(KEY_W, 0) == ()

    assert machine.process_key(KEY_W, 1) == (KeyEvent(KEY_W, 1),)


def test_focus_change_releases_ordinary_keys():
    machine = focused_machine()

    machine.process_key(57, 1)
    assert machine.set_focus(False) == (KeyEvent(57, 0),)


def test_repeated_focus_state_is_a_no_op():
    machine = focused_machine()

    machine.process_key(KEY_W, 1)
    assert machine.set_focus(True) == ()
    assert machine.forwarded_down == frozenset({KEY_W})


def test_release_all_releases_forwarded_keys_and_resets_state():
    machine = focused_machine()

    machine.process_key(KEY_LEFTCTRL, 1)
    machine.process_key(KEY_W, 1)

    assert machine.release_all() == (
        KeyEvent(KEY_W, 0),
        KeyEvent(KEY_LEFTCTRL, 0),
    )
    assert machine.physical_down == frozenset()
    assert machine.forwarded_down == frozenset()
    assert machine.quarantined_keys == frozenset()
    assert not machine.dive_suppressed


def test_release_all_is_idempotent():
    machine = focused_machine()

    machine.process_key(KEY_W, 1)
    assert machine.release_all() == (KeyEvent(KEY_W, 0),)
    assert machine.release_all() == ()


@pytest.mark.parametrize("code", [-1, True, 1.5, "29"])
def test_invalid_key_codes_are_rejected(code):
    machine = focused_machine()

    with pytest.raises(ValueError):
        machine.process_key(code, 1)


@pytest.mark.parametrize("value", [-1, 3, True, 1.5, "1"])
def test_invalid_event_values_are_rejected(value):
    machine = focused_machine()

    with pytest.raises(ValueError):
        machine.process_key(KEY_W, value)


@pytest.mark.parametrize("dive_key", [-1, True, 1.5, "29"])
def test_invalid_dive_key_is_rejected(dive_key):
    with pytest.raises(ValueError):
        DiveKeyStateMachine(dive_key=dive_key)


def test_dive_key_cannot_be_a_movement_key():
    with pytest.raises(ValueError):
        DiveKeyStateMachine(
            dive_key=KEY_LEFTCTRL,
            movement_keys={KEY_LEFTCTRL, KEY_W},
        )


def test_empty_movement_set_is_rejected():
    with pytest.raises(ValueError):
        DiveKeyStateMachine(movement_keys=set())


def test_invalid_focus_value_is_rejected():
    machine = DiveKeyStateMachine()

    with pytest.raises(TypeError):
        machine.set_focus(1)
