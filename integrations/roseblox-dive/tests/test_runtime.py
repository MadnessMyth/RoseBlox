"""Lifecycle tests for the Dive integration runtime."""

from __future__ import annotations

import threading
import time

import pytest

from roseblox.backend.integrations import SessionContext
from roseblox_dive import runtime


def make_session(session_id: str, app_type: str = "player") -> SessionContext:
    return SessionContext(
        session_id=session_id,
        installation_id="test-installation",
        app_type=app_type,
        pid=1234,
        start_time=None,
        bundle_path="/tmp/RobloxPlayer.app",
        launch_target=None,
    )


def wait_until(predicate, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    assert predicate(), "Condition was not met before timeout"


class FakeCapture:
    instances: list[FakeCapture] = []

    def __init__(self, device_path: str, **kwargs) -> None:
        self.device_path = device_path
        self.kwargs = kwargs
        self.started = threading.Event()
        self.stopped = threading.Event()
        type(self).instances.append(self)

    def run(self) -> None:
        self.started.set()
        self.stopped.wait(timeout=3)

    def stop(self) -> None:
        self.stopped.set()


@pytest.fixture(autouse=True)
def reset_captures(monkeypatch: pytest.MonkeyPatch):
    FakeCapture.instances = []
    monkeypatch.setattr(runtime, "KeyboardCapture", FakeCapture)


def test_studio_session_does_not_start_capture() -> None:
    dive = runtime.DiveRuntime("/dev/input/event-test")
    dive.start()

    dive.on_session_started(make_session("studio-1", "studio"))

    assert FakeCapture.instances == []
    assert dive._thread is None


def test_player_session_starts_and_stops_capture() -> None:
    dive = runtime.DiveRuntime("/dev/input/event-test")
    dive.start()

    session = make_session("player-1")
    dive.on_session_started(session)

    wait_until(lambda: len(FakeCapture.instances) == 1)
    capture = FakeCapture.instances[0]
    assert capture.started.wait(timeout=1)
    assert capture.device_path == "/dev/input/event-test"

    dive.on_session_ended(session)

    assert capture.stopped.wait(timeout=1)
    wait_until(lambda: dive._thread is None)


def test_capture_remains_active_until_last_player_session_ends() -> None:
    dive = runtime.DiveRuntime("/dev/input/event-test")
    dive.start()

    first = make_session("player-1")
    second = make_session("player-2")

    dive.on_session_started(first)
    wait_until(lambda: len(FakeCapture.instances) == 1)

    capture = FakeCapture.instances[0]
    assert capture.started.wait(timeout=1)

    dive.on_session_started(second)
    dive.on_session_ended(first)

    assert not capture.stopped.is_set()
    assert len(FakeCapture.instances) == 1

    dive.on_session_ended(second)

    assert capture.stopped.wait(timeout=1)
    wait_until(lambda: dive._thread is None)


def test_capture_failure_does_not_retry_forever(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts = 0

    class FailingCapture:
        def __init__(self, device_path: str, **kwargs) -> None:
            nonlocal attempts
            attempts += 1

        def run(self) -> None:
            raise OSError("simulated device failure")

        def stop(self) -> None:
            pass

    monkeypatch.setattr(runtime, "KeyboardCapture", FailingCapture)

    dive = runtime.DiveRuntime("/dev/input/event-test")
    dive.start()
    dive.on_session_started(make_session("player-1"))

    wait_until(lambda: dive._thread is None)
    time.sleep(0.05)

    assert attempts == 1


def test_stop_signals_capture_without_joining_worker() -> None:
    dive = runtime.DiveRuntime("/dev/input/event-test")
    dive.start()
    dive.on_session_started(make_session("player-1"))

    wait_until(lambda: len(FakeCapture.instances) == 1)
    capture = FakeCapture.instances[0]
    assert capture.started.wait(timeout=1)

    dive.stop()

    assert capture.stopped.wait(timeout=1)
    wait_until(lambda: dive._thread is None)
    assert dive._stopped


def test_runtime_passes_delay_and_focus_settings_to_capture():
    dive = runtime.DiveRuntime(
        "/dev/input/event-test",
        delay_ms=32,
        only_when_roblox_focused=True,
    )
    dive.start()
    dive.on_session_started(make_session("player-1"))

    wait_until(lambda: len(FakeCapture.instances) == 1)

    capture = FakeCapture.instances[0]
    assert capture.kwargs["dive_activation_delay"] == 0.032
    assert callable(capture.kwargs["focus_check"])

    dive.stop()
    wait_until(lambda: dive._thread is None)


def test_runtime_enables_focus_check_by_default():
    dive = runtime.DiveRuntime("/dev/input/event-test")
    dive.start()
    dive.on_session_started(make_session("player-1"))

    wait_until(lambda: len(FakeCapture.instances) == 1)

    assert callable(FakeCapture.instances[0].kwargs["focus_check"])

    dive.stop()
    wait_until(lambda: dive._thread is None)
