import io
import signal
import unittest
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace

from roseblox.freeze_service import (
    FREEZE_USAGE,
    FreezeService,
    NOT_RUNNING,
    command_main,
)


class FreezeSignalTests(unittest.TestCase):
    """The SIGSTOP/SIGCONT logic, driven directly without a GLib main loop.

    The service's ``_set_frozen`` and shortcut handlers run on the service thread in
    production, but they only call the injected ``process_snapshot`` and
    ``signal_process``; with no D-Bus connection registered, ``_emit_frozen`` is a
    no-op, so they can be exercised on the test thread directly.
    """

    def _service(self, mode="hold", *, start_time=777):
        state = SimpleNamespace(alive=True, start_time=start_time)
        signals = []

        def signal_process(pid, sig):
            signals.append((pid, sig))

        def process_snapshot(pid):
            return SimpleNamespace(start_time=state.start_time) if state.alive else None

        service = FreezeService(
            4242, start_time, mode,
            log=lambda *_: None, process_snapshot=process_snapshot, signal_process=signal_process,
        )
        return service, signals, state

    def test_hold_mode_freezes_on_press_and_resumes_on_release(self):
        service, signals, _state = self._service("hold")
        service._activated("freeze")
        self.assertEqual([(4242, signal.SIGSTOP)], signals)
        self.assertTrue(service.frozen)
        service._deactivated("freeze")
        self.assertEqual([(4242, signal.SIGSTOP), (4242, signal.SIGCONT)], signals)
        self.assertFalse(service.frozen)

    def test_toggle_mode_flips_on_each_press_and_ignores_release(self):
        service, signals, _state = self._service("toggle")
        service._activated("freeze")
        self.assertEqual([(4242, signal.SIGSTOP)], signals)
        self.assertTrue(service.frozen)
        service._deactivated("freeze")  # a release does nothing in toggle mode
        self.assertEqual([(4242, signal.SIGSTOP)], signals)
        self.assertTrue(service.frozen)
        service._activated("freeze")  # second press resumes
        self.assertEqual([(4242, signal.SIGSTOP), (4242, signal.SIGCONT)], signals)
        self.assertFalse(service.frozen)

    def test_press_when_already_frozen_does_not_signal_again(self):
        service, signals, _state = self._service("hold")
        service._activated("freeze")
        service._activated("freeze")
        self.assertEqual([(4242, signal.SIGSTOP)], signals)

    def test_release_when_not_frozen_is_a_noop(self):
        service, signals, _state = self._service("hold")
        service._deactivated("freeze")
        self.assertEqual([], signals)

    def test_a_dead_process_is_never_signaled(self):
        service, signals, state = self._service("hold")
        state.alive = False
        service._activated("freeze")
        self.assertEqual([], signals)
        self.assertFalse(service.frozen)

    def test_a_recycled_pid_is_never_signaled(self):
        service, signals, _state = self._service("hold", start_time=777)
        # The pid now belongs to a different process whose start time differs.
        service.start_time = 999
        service._activated("freeze")
        self.assertEqual([], signals)
        self.assertFalse(service.frozen)

    def test_stop_always_resumes_a_frozen_game(self):
        service, signals, _state = self._service("hold")
        service._activated("freeze")
        self.assertTrue(service.frozen)
        service._set_frozen(False)  # the path _shutdown takes
        self.assertEqual([(4242, signal.SIGSTOP), (4242, signal.SIGCONT)], signals)
        self.assertFalse(service.frozen)

    def test_stop_does_not_signal_a_process_that_died_while_frozen(self):
        service, signals, state = self._service("hold")
        service._activated("freeze")
        state.alive = False
        service._set_frozen(False)
        # SIGSTOP from the freeze, but no SIGCONT to the now-dead pid.
        self.assertEqual([(4242, signal.SIGSTOP)], signals)
        self.assertFalse(service.frozen)

    def test_other_shortcut_ids_are_ignored(self):
        service, signals, _state = self._service("hold")
        service._activated("microphone")
        service._deactivated("microphone")
        self.assertEqual([], signals)

    def test_d_bus_methods_drive_the_same_logic(self):
        service, signals, _state = self._service("toggle")
        service._method_call(None, None, None, None, "Press", None, _StubInvocation())
        self.assertEqual([(4242, signal.SIGSTOP)], signals)
        self.assertTrue(service.frozen)
        service._method_call(None, None, None, None, "Release", None, _StubInvocation())
        self.assertEqual([(4242, signal.SIGSTOP), (4242, signal.SIGCONT)], signals)
        self.assertFalse(service.frozen)
        service._method_call(None, None, None, None, "Toggle", None, _StubInvocation())
        self.assertTrue(service.frozen)


class _StubInvocation:
    def return_value(self, *_args, **_kwargs):
        pass


class _FakeReply:
    def __init__(self, properties):
        self._properties = properties

    def unpack(self):
        return (self._properties,)


class _FakeBus:
    def __init__(self, properties=None):
        self.properties = properties or {}
        self.calls = []

    def call_sync(self, *args):
        self.calls.append(args[3])  # the D-Bus method name
        if args[3] == "GetAll":
            return _FakeReply(self.properties)
        return None


class FreezeCommandTests(unittest.TestCase):
    def _command(self, bus, *arguments):
        output = io.StringIO()
        error = io.StringIO()
        with redirect_stderr(error), redirect_stdout(output):
            status = command_main(["roseblox", "--freeze", *arguments], bus)
        return status, output.getvalue().strip(), error.getvalue().strip()

    def test_status_reports_frozen_hold_with_hotkey(self):
        bus = _FakeBus({"Frozen": True, "Mode": "hold", "Hotkey": "F9"})
        status, output, _error = self._command(bus, "status")
        self.assertEqual(0, status)
        self.assertEqual("frozen (hold mode, hotkey: F9)", output)

    def test_status_reports_running_toggle_without_hotkey(self):
        bus = _FakeBus({"Frozen": False, "Mode": "toggle", "Hotkey": ""})
        status, output, _error = self._command(bus, "status")
        self.assertEqual(0, status)
        self.assertEqual("running (toggle mode, hotkey: none)", output)

    def test_action_commands_call_the_right_d_bus_methods(self):
        bus = _FakeBus()
        for action in ("toggle", "press", "release", "on", "off"):
            self.assertEqual(0, self._command(bus, action)[0])
        self.assertEqual(["Toggle", "Press", "Release", "SetFrozen", "SetFrozen"], bus.calls)

    def test_an_unknown_command_is_rejected_with_usage(self):
        bus = _FakeBus()
        status, _output, error = self._command(bus, "loud")
        self.assertEqual(2, status)
        self.assertEqual(FREEZE_USAGE, error)

    def test_a_missing_command_is_rejected(self):
        bus = _FakeBus()
        status, _output, _error = self._command(bus)
        self.assertEqual(2, status)


if __name__ == "__main__":
    unittest.main()
