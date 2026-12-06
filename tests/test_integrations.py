"""Tests for third-party integration contracts and entry-point discovery."""

from dataclasses import FrozenInstanceError
from types import SimpleNamespace

import pytest

from roseblox.backend import integrations as module
from roseblox.backend.integrations import (
    INTEGRATION_API_VERSION,
    IntegrationDiscovery,
    IntegrationManifest,
    IntegrationManifestError,
    IntegrationRuntimeManager,
    SessionContext,
    discover_integrations,
)


class FakeIntegration:
    def __init__(self, package_id="example"):
        self.package_id = package_id

    def describe(self):
        return IntegrationManifest(
            package_id=self.package_id,
            name="Example Integration",
            version="1.0.0",
            api_version=INTEGRATION_API_VERSION,
            description="Test package",
            capabilities=("notifications",),
            settings_schema={"version": 1, "fields": []},
        )

    def create_runtime(self, host):
        return object()


def entry(name, integration=None, error=None):
    def load():
        if error is not None:
            raise error
        return integration

    return SimpleNamespace(name=name, load=load)


def test_manifest_validates_and_normalizes():
    manifest = IntegrationManifest(
        package_id="example",
        name=" Example ",
        version="1.0.0",
        api_version=1,
        capabilities=["notifications"],
        settings_schema={"version": 1, "fields": []},
    ).validate()

    assert manifest.name == "Example"
    assert manifest.capabilities == ("notifications",)
    assert manifest.settings_schema["version"] == 1
    assert manifest.settings_schema["fields"] == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {"package_id": ""},
        {"package_id": "Invalid ID"},
        {"name": ""},
        {"version": ""},
        {"api_version": 0},
        {"api_version": True},
        {"capabilities": ("notifications", "notifications")},
        {"settings_schema": {"bad": {1, 2}}},
    ],
)
def test_manifest_rejects_invalid_values(kwargs):
    values = {
        "package_id": "example",
        "name": "Example",
        "version": "1.0",
        "api_version": 1,
    }
    values.update(kwargs)

    with pytest.raises(IntegrationManifestError):
        IntegrationManifest(**values).validate()


def test_manifest_schema_is_copied():
    original = {"version": 1, "fields": []}

    manifest = IntegrationManifest(
        package_id="example",
        name="Example",
        version="1.0.0",
        api_version=1,
        settings_schema=original,
    ).validate()

    original["version"] = 999

    assert manifest.settings_schema["version"] == 1


def test_session_context_is_immutable():
    context = SessionContext(
        session_id="session-1",
        installation_id="install-1",
        app_type="player",
        pid=1234,
        start_time=5678,
        bundle_path="/games/RobloxPlayer.app",
        launch_target="/games/RobloxPlayer.app",
    )

    assert context.pid == 1234
    with pytest.raises(FrozenInstanceError):
        context.pid = 9999


@pytest.mark.parametrize(
    "kwargs",
    [
        {"session_id": ""},
        {"installation_id": ""},
        {"app_type": ""},
        {"pid": 0},
        {"pid": True},
        {"start_time": -1},
        {"bundle_path": ""},
    ],
)
def test_session_context_rejects_invalid_values(kwargs):
    values = {
        "session_id": "session-1",
        "installation_id": "install-1",
        "app_type": "player",
        "pid": 1234,
        "start_time": 5678,
        "bundle_path": "/games/RobloxPlayer.app",
    }
    values.update(kwargs)

    with pytest.raises(ValueError):
        SessionContext(**values)


def test_discovery_loads_valid_integrations(monkeypatch):
    integration = FakeIntegration()
    monkeypatch.setattr(
        module.importlib.metadata,
        "entry_points",
        lambda **kwargs: [entry("example", integration)],
    )

    result = discover_integrations()

    assert result.available_ids == ("example",)
    assert result.integrations["example"] is integration
    assert result.issues == ()


def test_discovery_isolates_broken_package(monkeypatch):
    good = FakeIntegration("good")
    monkeypatch.setattr(
        module.importlib.metadata,
        "entry_points",
        lambda **kwargs: [
            entry("broken", error=RuntimeError("import failed")),
            entry("good", good),
        ],
    )

    result = discover_integrations()

    assert result.available_ids == ("good",)
    assert len(result.issues) == 1
    assert "import failed" in result.issues[0].message


def test_discovery_rejects_incompatible_api(monkeypatch):
    class OldIntegration(FakeIntegration):
        def describe(self):
            manifest = super().describe()
            return IntegrationManifest(
                package_id=manifest.package_id,
                name=manifest.name,
                version=manifest.version,
                api_version=999,
            )

    monkeypatch.setattr(
        module.importlib.metadata,
        "entry_points",
        lambda **kwargs: [entry("example", OldIntegration())],
    )

    result = discover_integrations()

    assert result.available_ids == ()
    assert "Incompatible API version" in result.issues[0].message


def test_discovery_rejects_duplicate_ids(monkeypatch):
    monkeypatch.setattr(
        module.importlib.metadata,
        "entry_points",
        lambda **kwargs: [
            entry("example", FakeIntegration()),
            entry("example", FakeIntegration()),
        ],
    )

    result = discover_integrations()

    assert result.available_ids == ("example",)
    assert len(result.issues) == 1
    assert "Duplicate integration ID" in result.issues[0].message


def test_discovery_rejects_entry_point_manifest_id_mismatch(monkeypatch):
    monkeypatch.setattr(
        module.importlib.metadata,
        "entry_points",
        lambda **kwargs: [entry("other", FakeIntegration("example"))],
    )

    result = discover_integrations()

    assert result.available_ids == ()
    assert "does not match" in result.issues[0].message


def test_discovery_rejects_invalid_entry_point_object(monkeypatch):
    monkeypatch.setattr(
        module.importlib.metadata,
        "entry_points",
        lambda **kwargs: [entry("invalid", object())],
    )

    result = discover_integrations()

    assert result.available_ids == ()
    assert "describe()" in result.issues[0].message


def test_discovery_handles_entry_point_enumeration_failure(monkeypatch):
    def fail(**kwargs):
        raise RuntimeError("metadata unavailable")

    monkeypatch.setattr(module.importlib.metadata, "entry_points", fail)

    result = discover_integrations()

    assert result.available_ids == ()
    assert len(result.issues) == 1
    assert "metadata unavailable" in result.issues[0].message


def test_discovery_does_not_mutate_returned_registry(monkeypatch):
    monkeypatch.setattr(
        module.importlib.metadata,
        "entry_points",
        lambda **kwargs: [entry("example", FakeIntegration())],
    )

    result = discover_integrations()

    with pytest.raises(TypeError):
        result.integrations["other"] = FakeIntegration()


class FakeRuntime:
    def __init__(self, *, fail_at=None, events=None):
        self.fail_at = fail_at
        self.events = events if events is not None else []

    def start(self):
        self.events.append("start")
        if self.fail_at == "start":
            raise RuntimeError("startup failed")

    def on_session_started(self, session):
        self.events.append(("session_started", session.session_id))
        if self.fail_at == "session_started":
            raise RuntimeError("session start callback failed")

    def on_session_ended(self, session):
        self.events.append(("session_ended", session.session_id))
        if self.fail_at == "session_ended":
            raise RuntimeError("session end callback failed")

    def stop(self):
        self.events.append("stop")
        if self.fail_at == "stop":
            raise RuntimeError("shutdown failed")


class RuntimeIntegration(FakeIntegration):
    def __init__(self, package_id, runtime):
        super().__init__(package_id)
        self.runtime = runtime

    def create_runtime(self, host):
        return self.runtime


def make_context(session_id):
    return SessionContext(
        session_id=session_id,
        installation_id=f"installation-{session_id}",
        app_type="player",
        pid=1234,
        start_time=5678,
        bundle_path="/games/RobloxPlayer.app",
    )


def make_manager(*integrations, enabled=None):
    registry = {integration.package_id: integration for integration in integrations}
    discovery = IntegrationDiscovery(integrations=registry)
    enabled_ids = enabled if enabled is not None else tuple(registry)
    return IntegrationRuntimeManager(discovery, object(), enabled_ids)


def test_runtime_manager_starts_enabled_integrations():
    first = FakeRuntime()
    second = FakeRuntime()
    manager = make_manager(
        RuntimeIntegration("first", first),
        RuntimeIntegration("second", second),
    )

    manager.start_all()

    assert manager.active_ids == ("first", "second")
    assert first.events == ["start"]
    assert second.events == ["start"]


def test_runtime_manager_ignores_repeated_start():
    runtime = FakeRuntime()
    manager = make_manager(RuntimeIntegration("example", runtime))

    manager.start_all()
    manager.start_all()

    assert runtime.events == ["start"]


def test_runtime_manager_disables_failed_start_for_current_run():
    broken = FakeRuntime(fail_at="start")
    healthy = FakeRuntime()
    manager = make_manager(
        RuntimeIntegration("broken", broken),
        RuntimeIntegration("healthy", healthy),
    )

    manager.start_all()
    manager.start_all()

    assert manager.active_ids == ("healthy",)
    assert manager.failed_ids == frozenset({"broken"})
    assert broken.events == ["start", "stop"]
    assert healthy.events == ["start"]
    assert manager.issues[0].stage == "start"


def test_runtime_manager_isolates_session_callback_failure():
    broken = FakeRuntime(fail_at="session_started")
    healthy = FakeRuntime()
    manager = make_manager(
        RuntimeIntegration("broken", broken),
        RuntimeIntegration("healthy", healthy),
    )
    manager.start_all()

    session = make_context("one")
    manager.session_started(session)

    assert manager.active_ids == ("healthy",)
    assert manager.failed_ids == frozenset({"broken"})
    assert broken.events == [
        "start",
        ("session_started", "one"),
        ("session_ended", "one"),
        "stop",
    ]
    assert healthy.events == ["start", ("session_started", "one")]
    assert manager.active_sessions["one"] == session


def test_runtime_manager_tracks_multiple_sessions():
    runtime = FakeRuntime()
    manager = make_manager(RuntimeIntegration("example", runtime))
    manager.start_all()

    first = make_context("one")
    second = make_context("two")

    manager.session_started(first)
    manager.session_started(second)
    manager.session_ended("one")

    assert tuple(manager.active_sessions) == ("two",)
    assert runtime.events == [
        "start",
        ("session_started", "one"),
        ("session_started", "two"),
        ("session_ended", "one"),
    ]


def test_runtime_manager_ignores_duplicate_session_notification():
    runtime = FakeRuntime()
    manager = make_manager(RuntimeIntegration("example", runtime))
    manager.start_all()

    session = make_context("one")
    manager.session_started(session)
    manager.session_started(session)

    assert runtime.events.count(("session_started", "one")) == 1


def test_runtime_manager_rejects_conflicting_session_id():
    manager = make_manager(RuntimeIntegration("example", FakeRuntime()))
    manager.start_all()
    manager.session_started(make_context("one"))

    conflicting = SessionContext(
        session_id="one",
        installation_id="different-installation",
        app_type="studio",
        pid=9999,
        start_time=8888,
        bundle_path="/games/RobloxStudio.app",
    )

    with pytest.raises(ValueError, match="already registered"):
        manager.session_started(conflicting)


def test_runtime_manager_ignores_unknown_session_end():
    runtime = FakeRuntime()
    manager = make_manager(RuntimeIntegration("example", runtime))
    manager.start_all()

    manager.session_ended("unknown")

    assert runtime.events == ["start"]


def test_runtime_manager_disables_integration_on_session_end_failure():
    broken = FakeRuntime(fail_at="session_ended")
    healthy = FakeRuntime()
    manager = make_manager(
        RuntimeIntegration("broken", broken),
        RuntimeIntegration("healthy", healthy),
    )
    manager.start_all()

    session = make_context("one")
    manager.session_started(session)
    manager.session_ended("one")

    assert manager.active_ids == ("healthy",)
    assert broken.events == [
        "start",
        ("session_started", "one"),
        ("session_ended", "one"),
        "stop",
    ]
    assert healthy.events[-1] == ("session_ended", "one")


def test_runtime_manager_stops_in_reverse_order():
    events = []
    first = FakeRuntime(events=events)
    second = FakeRuntime(events=events)
    manager = make_manager(
        RuntimeIntegration("first", first),
        RuntimeIntegration("second", second),
    )

    manager.start_all()
    manager.stop_all()
    manager.stop_all()

    assert events == ["start", "start", "stop", "stop"]
    assert manager.active_ids == ()


def test_runtime_manager_ends_sessions_before_shutdown():
    runtime = FakeRuntime()
    manager = make_manager(RuntimeIntegration("example", runtime))
    manager.start_all()
    manager.session_started(make_context("one"))
    manager.session_started(make_context("two"))
    runtime.events.clear()

    manager.stop_all()

    assert runtime.events == [
        ("session_ended", "one"),
        ("session_ended", "two"),
        "stop",
    ]
    assert manager.active_ids == ()
    assert manager.active_sessions == {}


def test_runtime_manager_continues_cleanup_after_session_end_failure():
    broken = FakeRuntime(fail_at="session_ended")
    manager = make_manager(RuntimeIntegration("broken", broken))
    manager.start_all()
    manager.session_started(make_context("one"))
    manager.session_started(make_context("two"))
    broken.events.clear()

    assert manager.disable("broken") is False

    assert broken.events == [
        ("session_ended", "one"),
        ("session_ended", "two"),
        "stop",
    ]
    assert manager.active_ids == ()
    assert manager.failed_ids == frozenset({"broken"})
    assert [issue.stage for issue in manager.issues].count("session_ended") == 2


def test_runtime_manager_isolates_shutdown_failures():
    broken = FakeRuntime(fail_at="stop")
    healthy = FakeRuntime()
    manager = make_manager(
        RuntimeIntegration("broken", broken),
        RuntimeIntegration("healthy", healthy),
    )
    manager.start_all()

    manager.stop_all()

    assert manager.active_ids == ()
    assert any(issue.stage == "stop" for issue in manager.issues)
    assert healthy.events == ["start", "stop"]


def test_runtime_manager_reports_missing_enabled_integration():
    manager = make_manager(enabled=("missing",))

    manager.start_all()

    assert manager.active_ids == ()
    assert manager.failed_ids == frozenset({"missing"})
    assert manager.issues[0].stage == "discovery"


def test_runtime_manager_does_not_start_after_shutdown():
    runtime = FakeRuntime()
    manager = make_manager(RuntimeIntegration("example", runtime))

    manager.stop_all()
    manager.start_all()

    assert runtime.events == []
    assert manager.active_ids == ()



def test_runtime_manager_enables_and_synchronizes_existing_sessions():
    runtime = FakeRuntime()
    manager = make_manager(
        RuntimeIntegration("example", runtime),
        enabled=(),
    )
    manager.start_all()
    first = make_context("one")
    second = make_context("two")
    manager.session_started(first)
    manager.session_started(second)

    assert manager.enable("example") is True
    assert manager.active_ids == ("example",)
    assert runtime.events == [
        "start",
        ("session_started", "one"),
        ("session_started", "two"),
    ]


def test_runtime_manager_disables_after_ending_all_active_sessions():
    events = []
    first = FakeRuntime(events=events)
    manager = make_manager(RuntimeIntegration("first", first))
    manager.start_all()
    manager.session_started(make_context("one"))
    manager.session_started(make_context("two"))
    events.clear()

    assert manager.disable("first") is True
    assert events == [
        ("session_ended", "one"),
        ("session_ended", "two"),
        "stop",
    ]
    assert manager.active_ids == ()
    assert manager.failed_ids == frozenset()


def test_runtime_manager_reenable_creates_a_fresh_runtime():
    class RecreatingIntegration(FakeIntegration):
        def __init__(self):
            super().__init__("example")
            self.created = []

        def create_runtime(self, host):
            runtime = FakeRuntime()
            self.created.append(runtime)
            return runtime

    integration = RecreatingIntegration()
    manager = make_manager(integration, enabled=())
    manager.start_all()

    assert manager.enable("example") is True
    first_runtime = integration.created[0]
    assert manager.disable("example") is True
    assert manager.enable("example") is True

    second_runtime = integration.created[1]
    assert second_runtime is not first_runtime
    assert first_runtime.events == ["start", "stop"]
    assert second_runtime.events == ["start"]
    assert manager.active_ids == ("example",)


def test_runtime_manager_isolates_failure_during_live_enable():
    broken = FakeRuntime(fail_at="session_started")
    healthy = FakeRuntime()
    manager = make_manager(
        RuntimeIntegration("broken", broken),
        RuntimeIntegration("healthy", healthy),
        enabled=("healthy",),
    )
    manager.start_all()
    session = make_context("one")
    manager.session_started(session)

    assert manager.enable("broken") is False
    assert manager.active_ids == ("healthy",)
    assert manager.failed_ids == frozenset({"broken"})
    assert broken.events == [
        "start",
        ("session_started", "one"),
        ("session_ended", "one"),
        "stop",
    ]
    assert healthy.events == ["start", ("session_started", "one")]
