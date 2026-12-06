"""Discovery and public contracts for third-party Roseblox integrations.

Entry points are trusted Python code, not a security boundary. Loading an
in-process integration grants it the permissions of the Roseblox process.
"""

from __future__ import annotations

import importlib.metadata
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Protocol

from .integration_settings import (
    validate_settings_schema,
)

INTEGRATION_ENTRY_POINT_GROUP = "roseblox.integrations"
INTEGRATION_API_VERSION = 1

_PACKAGE_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_.-]{0,127}$")


class IntegrationError(Exception):
    """Base exception for integration API errors."""


class IntegrationManifestError(IntegrationError, ValueError):
    """An integration supplied an invalid manifest."""


@dataclass(frozen=True, slots=True)
class IntegrationManifest:
    """Metadata describing an integration package."""

    package_id: str
    name: str
    version: str
    api_version: int
    description: str = ""
    capabilities: tuple[str, ...] = ()
    settings_schema: Mapping[str, object] = field(
        default_factory=lambda: {"version": 1, "fields": []}
    )

    def validate(self) -> IntegrationManifest:
        if not isinstance(self.package_id, str) or not _PACKAGE_ID_PATTERN.fullmatch(
            self.package_id
        ):
            raise IntegrationManifestError("Invalid integration package ID.")

        for field_name in ("name", "version"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise IntegrationManifestError(
                    f"Manifest {field_name} must be a non-empty string."
                )

        if not isinstance(self.api_version, int) or isinstance(self.api_version, bool):
            raise IntegrationManifestError("Manifest API version must be an integer.")

        if self.api_version < 1:
            raise IntegrationManifestError("Manifest API version must be positive.")

        if not isinstance(self.description, str):
            raise IntegrationManifestError("Manifest description must be a string.")

        if not isinstance(self.capabilities, (tuple, list)):
            raise IntegrationManifestError(
                "Manifest capabilities must be a list or tuple."
            )

        if any(
            not isinstance(item, str) or not item.strip() for item in self.capabilities
        ):
            raise IntegrationManifestError(
                "Manifest capabilities must contain non-empty strings."
            )

        if len(set(self.capabilities)) != len(self.capabilities):
            raise IntegrationManifestError("Manifest capabilities must be unique.")

        if not isinstance(self.settings_schema, Mapping):
            raise IntegrationManifestError(
                "Manifest settings schema must be a mapping."
            )

        try:
            schema = json.loads(json.dumps(dict(self.settings_schema)))
            schema = validate_settings_schema(schema)
        except (TypeError, ValueError) as error:
            raise IntegrationManifestError(
                f"Invalid integration settings schema: {error}"
            ) from error

        return IntegrationManifest(
            package_id=self.package_id,
            name=self.name.strip(),
            version=self.version.strip(),
            api_version=self.api_version,
            description=self.description,
            capabilities=tuple(self.capabilities),
            settings_schema=MappingProxyType(schema),
        )


@dataclass(frozen=True, slots=True)
class SessionContext:
    """Read-only snapshot of a Roblox launch session.

    This intentionally excludes Popen, mutable launch configuration,
    environment dictionaries, and process-control methods.
    """

    session_id: str
    installation_id: str
    app_type: str
    pid: int
    start_time: int | None
    bundle_path: str
    launch_target: str | None = None

    def __post_init__(self) -> None:
        for field_name in ("session_id", "installation_id", "app_type", "bundle_path"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} must be a non-empty string.")

        if not isinstance(self.pid, int) or isinstance(self.pid, bool) or self.pid <= 0:
            raise ValueError("Session PID must be a positive integer.")

        if self.start_time is not None and (
            not isinstance(self.start_time, int)
            or isinstance(self.start_time, bool)
            or self.start_time < 0
        ):
            raise ValueError(
                "Session start time must be a non-negative integer or None."
            )

        if self.launch_target is not None and not isinstance(self.launch_target, str):
            raise ValueError("Session launch target must be a string or None.")


class IntegrationHost(Protocol):
    """Host services exposed to an integration runtime.

    This interface will be extended deliberately as host capabilities are
    implemented. It is not a sandbox or a permission-enforcement mechanism.
    """

    def get_integration_config(
        self,
        package_id: str,
    ) -> Mapping[str, object]: ...


class _IntegrationHostProxy:
    """Expose integration-specific configuration without exposing the window."""

    def __init__(
        self,
        host: IntegrationHost,
        configs: Mapping[str, Mapping[str, object]],
    ) -> None:
        self._host = host
        self._configs = configs

    def get_integration_config(
        self,
        package_id: str,
    ) -> Mapping[str, object]:
        return MappingProxyType(dict(self._configs.get(package_id, {})))

    def __getattr__(self, name: str):
        return getattr(self._host, name)


class IntegrationRuntime(Protocol):
    """Runtime lifecycle for one enabled integration."""

    def start(self) -> None: ...

    def on_session_started(self, session: SessionContext) -> None: ...

    def on_session_ended(self, session: SessionContext) -> None: ...

    def stop(self) -> None: ...


class Integration(Protocol):
    """Public entry-point contract implemented by an integration package."""

    def describe(self) -> IntegrationManifest: ...

    def create_runtime(self, host: IntegrationHost) -> IntegrationRuntime: ...


@dataclass(frozen=True, slots=True)
class IntegrationIssue:
    """A package-specific discovery or validation failure."""

    entry_point: str
    message: str


@dataclass(frozen=True, slots=True)
class IntegrationDiscovery:
    """Result of discovering installed integration packages."""

    integrations: Mapping[str, Integration] = field(default_factory=dict)
    issues: tuple[IntegrationIssue, ...] = ()
    manifests: Mapping[str, IntegrationManifest] = field(default_factory=dict)

    @property
    def available_ids(self) -> tuple[str, ...]:
        return tuple(self.integrations)


def discover_integrations(
    *,
    api_version: int = INTEGRATION_API_VERSION,
) -> IntegrationDiscovery:
    """Discover and validate integrations without aborting on package failures.

    The first valid package registered for an ID wins. A later package with
    the same ID is reported as a duplicate and is not loaded into the registry.
    """
    accepted: dict[str, Integration] = {}
    accepted_manifests: dict[str, IntegrationManifest] = {}
    issues: list[IntegrationIssue] = []

    try:
        entry_points = importlib.metadata.entry_points(
            group=INTEGRATION_ENTRY_POINT_GROUP
        )
    except Exception as error: # noqa: BLE001
        return IntegrationDiscovery(
            integrations=MappingProxyType({}),
            issues=(
                IntegrationIssue(
                    entry_point=INTEGRATION_ENTRY_POINT_GROUP,
                    message=f"Could not enumerate integration entry points: {error}",
                ),
            ),
        )

    for entry_point in entry_points:
        entry_name = str(getattr(entry_point, "name", "<unknown>"))

        try:
            integration = entry_point.load()

            describe = getattr(integration, "describe", None)
            create_runtime = getattr(integration, "create_runtime", None)
            if not callable(describe) or not callable(create_runtime):
                raise IntegrationManifestError(
                    "Entry point must expose describe() and create_runtime()."
                )

            manifest = describe()
            if not isinstance(manifest, IntegrationManifest):
                raise IntegrationManifestError(
                    "describe() must return an IntegrationManifest."
                )

            manifest = manifest.validate()

            if manifest.api_version != api_version:
                raise IntegrationManifestError(
                    f"Incompatible API version {manifest.api_version}; "
                    f"Roseblox supports version {api_version}."
                )

            if manifest.package_id != entry_name:
                raise IntegrationManifestError(
                    f"Entry-point name {entry_name!r} does not match "
                    f"manifest ID {manifest.package_id!r}."
                )

            if manifest.package_id in accepted:
                raise IntegrationManifestError(
                    f"Duplicate integration ID {manifest.package_id!r}."
                )

            accepted[manifest.package_id] = integration
            accepted_manifests[manifest.package_id] = manifest

        except Exception as error: # noqa: BLE001
            issues.append(
                IntegrationIssue(
                    entry_point=entry_name,
                    message=f"{type(error).__name__}: {error}",
                )
            )

    return IntegrationDiscovery(
        integrations=MappingProxyType(accepted),
        issues=tuple(issues),
        manifests=MappingProxyType(accepted_manifests),
    )


@dataclass(frozen=True, slots=True)
class IntegrationRuntimeIssue:
    """A runtime lifecycle failure isolated to one integration."""

    integration_id: str
    stage: str
    message: str


class IntegrationRuntimeManager:
    """Manage enabled integration runtimes and their session notifications.

    Call these methods from the application's main thread. Exceptions from
    one integration never prevent other integrations from receiving events.

    An integration that fails is disabled for this manager's lifetime.
    """

    def __init__(
        self,
        discovery: IntegrationDiscovery,
        host: IntegrationHost,
        enabled_ids: tuple[str, ...] | list[str] | set[str],
        *,
        configs: Mapping[str, Mapping[str, object]] | None = None,
    ) -> None:
        self._discovery = discovery
        self._configs = {
            package_id: dict(config)
            for package_id, config in (configs or {}).items()
        }
        self._host = _IntegrationHostProxy(host, self._configs)
        self._enabled_ids = list(dict.fromkeys(enabled_ids))
        self._runtimes: dict[str, IntegrationRuntime] = {}
        self._failed: set[str] = set()
        self._sessions: dict[str, SessionContext] = {}
        self._issues: list[IntegrationRuntimeIssue] = []
        self._started = False
        self._stopped = False

    def update_config(
        self,
        integration_id: str,
        config: Mapping[str, object],
    ) -> bool:
        """Save new runtime configuration and reload an enabled integration."""
        if self._stopped or not isinstance(config, Mapping):
            return False

        self._configs[integration_id] = dict(config)

        if not self._started or integration_id not in self._enabled_ids:
            return True

        return self.reload(integration_id)

    def reload(self, integration_id: str) -> bool:
        """Restart one integration and replay its active sessions."""
        if self._stopped or integration_id not in self._enabled_ids:
            return False

        runtime = self._runtimes.pop(integration_id, None)
        if runtime is not None:
            if not self._cleanup_runtime(
                integration_id,
                runtime,
                tuple(self._sessions.values()),
            ):
                return False

        # A configuration reload also gives a previously failed integration
        # another opportunity to start.
        self._failed.discard(integration_id)
        return self._start_runtime(integration_id)

    @property
    def active_ids(self) -> tuple[str, ...]:
        """Integration IDs whose runtimes started successfully."""
        return tuple(self._runtimes)

    @property
    def failed_ids(self) -> frozenset[str]:
        """Integration IDs disabled after a runtime failure."""
        return frozenset(self._failed)

    @property
    def active_sessions(self) -> Mapping[str, SessionContext]:
        """Read-only view of sessions currently known to the manager."""
        return MappingProxyType(self._sessions)

    @property
    def issues(self) -> tuple[IntegrationRuntimeIssue, ...]:
        return tuple(self._issues)

    def start_all(self) -> None:
        """Create and start each enabled integration once."""
        if self._started or self._stopped:
            return

        self._started = True

        for integration_id in tuple(self._enabled_ids):
            self._start_runtime(integration_id)

    def enable(self, integration_id: str) -> bool:
        """Enable an integration and notify it about all active sessions.

        Returns False when the integration is unavailable or has failed
        during this manager's lifetime.
        """
        if self._stopped or integration_id in self._failed:
            return False

        if integration_id in self._runtimes:
            return True

        if integration_id not in self._enabled_ids:
            self._enabled_ids.append(integration_id)

        if not self._started:
            return True

        return self._start_runtime(integration_id)

    def disable(self, integration_id: str) -> bool:
        """End all active sessions and stop one integration.

        A successful manual disable does not mark the integration as failed.
        Lifecycle errors are recorded and do mark it as failed.
        """
        self._enabled_ids = [
            item for item in self._enabled_ids if item != integration_id
        ]

        runtime = self._runtimes.pop(integration_id, None)
        if runtime is None:
            return integration_id not in self._failed

        return self._cleanup_runtime(
            integration_id,
            runtime,
            tuple(self._sessions.values()),
        )

    def _start_runtime(self, integration_id: str) -> bool:
        """Create, start, and synchronize one runtime."""
        if integration_id in self._failed or integration_id in self._runtimes:
            return False

        integration = self._discovery.integrations.get(integration_id)
        if integration is None:
            self._record_issue(
                integration_id,
                "discovery",
                "Integration is not present in the discovery registry.",
            )
            self._failed.add(integration_id)
            return False

        runtime = None
        try:
            runtime = integration.create_runtime(self._host)
            if runtime is None:
                raise TypeError("create_runtime() returned None.")

            for method_name in (
                "start",
                "on_session_started",
                "on_session_ended",
                "stop",
            ):
                if not callable(getattr(runtime, method_name, None)):
                    raise TypeError(f"Runtime does not implement {method_name}().")

            runtime.start()
            self._runtimes[integration_id] = runtime

            notified_sessions = []
            for session in tuple(self._sessions.values()):
                # Include the attempted session in cleanup if its callback
                # raises after partially initializing integration state.
                notified_sessions.append(session)
                try:
                    runtime.on_session_started(session)
                except Exception as error:  # noqa: BLE001
                    self._disable_runtime(
                        integration_id,
                        runtime,
                        "session_started",
                        error,
                        cleanup_sessions=tuple(notified_sessions),
                    )
                    return False

            return True

        except Exception as error:  # noqa: BLE001
            self._failed.add(integration_id)
            self._record_issue(integration_id, "start", error)
            if runtime is not None:
                self._stop_failed_runtime(integration_id, runtime)
            return False

    def session_started(self, session: SessionContext) -> None:
        """Publish a newly started session to all healthy runtimes."""
        if self._stopped:
            return

        if session.session_id in self._sessions:
            if self._sessions[session.session_id] == session:
                return
            raise ValueError(
                f"Session ID {session.session_id!r} is already registered."
            )

        self._sessions[session.session_id] = session

        for integration_id, runtime in tuple(self._runtimes.items()):
            try:
                runtime.on_session_started(session)
            except Exception as error: # noqa: BLE001
                self._disable_runtime(
                    integration_id,
                    runtime,
                    "session_started",
                    error,
                )

    def session_ended(self, session_id: str) -> None:
        """Publish a session end to all healthy runtimes."""
        session = self._sessions.pop(session_id, None)
        if session is None:
            return

        for integration_id, runtime in tuple(self._runtimes.items()):
            try:
                runtime.on_session_ended(session)
            except Exception as error: # noqa: BLE001
                self._disable_runtime(
                    integration_id,
                    runtime,
                    "session_ended",
                    error,
                )

    def stop_all(self) -> None:
        """Stop healthy runtimes in reverse startup order."""
        if self._stopped:
            return

        self._stopped = True

        for integration_id, runtime in reversed(tuple(self._runtimes.items())):
            self._runtimes.pop(integration_id, None)
            self._cleanup_runtime(
                integration_id,
                runtime,
                tuple(self._sessions.values()),
            )

        self._sessions.clear()

    def _disable_runtime(
        self,
        integration_id: str,
        runtime: IntegrationRuntime,
        stage: str,
        error: Exception,
        *,
        cleanup_sessions: tuple[SessionContext, ...] | None = None,
    ) -> None:
        self._runtimes.pop(integration_id, None)
        self._failed.add(integration_id)
        self._record_issue(integration_id, stage, error)
        sessions = (
            tuple(self._sessions.values())
            if cleanup_sessions is None
            else cleanup_sessions
        )
        self._cleanup_runtime(integration_id, runtime, sessions)

    def _stop_failed_runtime(
        self,
        integration_id: str,
        runtime: IntegrationRuntime,
    ) -> None:
        try:
            runtime.stop()
        except Exception as error: # noqa: BLE001
            self._record_issue(integration_id, "cleanup", error)

    def _cleanup_runtime(
        self,
        integration_id: str,
        runtime: IntegrationRuntime,
        sessions: tuple[SessionContext, ...],
    ) -> bool:
        """End delivered sessions and stop a runtime exactly once."""
        failed = False

        for session in sessions:
            try:
                runtime.on_session_ended(session)
            except Exception as error:  # noqa: BLE001
                failed = True
                self._record_issue(integration_id, "session_ended", error)

        try:
            runtime.stop()
        except Exception as error:  # noqa: BLE001
            failed = True
            self._record_issue(integration_id, "stop", error)

        if failed:
            self._failed.add(integration_id)

        return not failed

    def _record_issue(
        self,
        integration_id: str,
        stage: str,
        error: Exception | str,
    ) -> None:
        self._issues.append(
            IntegrationRuntimeIssue(
                integration_id=integration_id,
                stage=stage,
                message=f"{type(error).__name__}: {error}"
                if isinstance(error, Exception)
                else error,
            )
        )
