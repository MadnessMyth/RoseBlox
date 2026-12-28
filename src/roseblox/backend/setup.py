"""Persistent onboarding, URL-handler, launch, and update preferences."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path

from .hooks import AppHooks
from .microphone import DEFAULT_RELEASE_DELAY_MS, MICROPHONE_MODES, MODE_TOGGLE, validate_release_delay
from .microphone_sounds import DEFAULT_VOLUME, MicrophoneSounds, validate_sound_path, validate_volume

def _is_valid_integration_package_id(value: object) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= 128
        and "a" <= value[0] <= "z"
        and all(
            "a" <= char <= "z" or "0" <= char <= "9" or char in "_.-"
            for char in value[1:]
        )
    )

APP_TYPES = ("player", "studio")

class SetupSettingsError(RuntimeError):
    """Raised when setup preferences cannot safely be read or written."""

def default_setup_path() -> Path:
    config_home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return config_home / "roseblox" / "setup.json"

@dataclass(frozen=True)
class ClosePreference:
    """Whether Roseblox closes itself once an application has started."""

    enabled: bool = False
    only_from_link: bool = False

    def applies(self, from_link: bool) -> bool:
        return self.enabled and (from_link or not self.only_from_link)

COLOR_THEMES = ("roseblox", "system")
COLOR_STYLES = ("dark", "light", "system")
ACCENT_CHOICES = (
    "roseblox", "system", "blue", "teal", "green", "yellow", "orange", "red", "pink", "purple", "slate",
)

@dataclass(frozen=True)
class Appearance:
    """``colors`` picks Roseblox's palette or the desktop's; ``style`` is dark, light or system."""

    colors: str = "roseblox"
    style: str = "dark"
    accent: str = "roseblox"

    def validate(self) -> "Appearance":
        if self.colors not in COLOR_THEMES or self.style not in COLOR_STYLES or self.accent not in ACCENT_CHOICES:
            raise ValueError("Unknown appearance setting.")
        return self

@dataclass(frozen=True)
class WhilePlaying:
    """Roblox Player activity features; all off until the user turns them on.

    ``server_location_in_game`` and ``server_location_toast`` only choose how the server location is shown once
    it is on.
    """

    discord_presence: bool = False
    discord_join_button: bool = True
    discord_application_id: str = ""
    server_location: bool = False
    close_on_leave: bool = False
    microphone_toggle: bool = False
    microphone_mode: str = MODE_TOGGLE
    microphone_release_delay_ms: int = DEFAULT_RELEASE_DELAY_MS
    microphone_inverted: bool = False
    microphone_sounds: bool = False
    microphone_sound_volume: int = DEFAULT_VOLUME
    microphone_sound_on: str = ""
    microphone_sound_off: str = ""
    freeze_keybind: bool = False
    freeze_mode: str = MODE_TOGGLE
    server_location_in_game: bool = True
    server_ping: bool = False
    server_ping_constant: bool = False
    server_ping_yellow: bool = False
    server_location_toast: bool = False

    @property
    def any_enabled(self) -> bool:
        return (
            self.discord_presence
            or self.server_location
            or self.server_ping
            or self.close_on_leave
            or self.microphone_toggle
            or self.freeze_keybind
        )

    @property
    def sounds(self) -> MicrophoneSounds:
        return MicrophoneSounds(
            self.microphone_sounds, self.microphone_sound_volume, self.microphone_sound_on, self.microphone_sound_off
        )

    def validate(self) -> "WhilePlaying":
        for value in (
            self.discord_presence, self.discord_join_button, self.server_location, self.server_location_in_game,
            self.server_ping, self.server_ping_constant, self.server_ping_yellow, self.server_location_toast,
            self.close_on_leave, self.microphone_toggle, self.microphone_inverted, self.microphone_sounds,
            self.freeze_keybind,
        ):
            if not isinstance(value, bool):
                raise ValueError("While Playing switches must be on or off.")
        if self.microphone_mode not in MICROPHONE_MODES:
            raise ValueError("The microphone mode must be Toggle or Hold.")
        if self.freeze_mode not in MICROPHONE_MODES:
            raise ValueError("The freeze mode must be Toggle or Hold.")
        validate_release_delay(self.microphone_release_delay_ms)
        validate_volume(self.microphone_sound_volume)
        validate_sound_path(self.microphone_sound_on)
        validate_sound_path(self.microphone_sound_off)
        application_id = self.discord_application_id
        if not isinstance(application_id, str) or (application_id and not application_id.isdigit()) or len(application_id) > 22:
            raise ValueError("The Discord application ID must be a number.")
        return self

@dataclass(frozen=True)
class NetworkSettings:
    """How much the Networking tab remembers about servers you join.

    ``record_connections`` turns logging off without removing what is already stored.
    ``retention_days`` drops servers not seen in that many days; 0 keeps them until the
    ``max_servers`` cap pushes the oldest out. ``prune_on_startup`` runs those caps on
    every launch so the history file cannot grow between joins. ``min_connections``
    drops servers joined fewer than that many times, filtering one-off servers.
    """

    record_connections: bool = True
    retention_days: int = 30
    max_servers: int = 200
    prune_on_startup: bool = True
    min_connections: int = 1

    def validate(self) -> "NetworkSettings":
        if not isinstance(self.record_connections, bool):
            raise ValueError("The record-connections setting must be on or off.")
        if isinstance(self.retention_days, bool) or not isinstance(self.retention_days, int) or self.retention_days < 0:
            raise ValueError("Retention days must be a whole number of 0 or more.")
        if isinstance(self.max_servers, bool) or not isinstance(self.max_servers, int) or self.max_servers < 1:
            raise ValueError("The server cap must be a whole number of 1 or more.")
        if not isinstance(self.prune_on_startup, bool):
            raise ValueError("The prune-on-startup setting must be on or off.")
        if isinstance(self.min_connections, bool) or not isinstance(self.min_connections, int) or self.min_connections < 1:
            raise ValueError("The minimum joins to keep must be a whole number of 1 or more.")
        return self

@dataclass(frozen=True)
class IntegrationEntry:
    """Persisted configuration for one integration package or an unbound placeholder.

    ``package_id`` is the stable identity used to match installed packages.
    ``name`` is a display label. ``kind`` remains temporarily accepted for
    compatibility with older callers and is migrated to ``package_id`` when
    reading legacy settings.
    """

    name: str = ""
    kind: str = ""
    enabled: bool = False
    config: dict[str, object] = field(default_factory=dict)
    package_id: str | None = None

    @property
    def resolved_package_id(self) -> str | None:
        """Return the canonical ID, including legacy constructor compatibility."""
        if self.package_id is not None:
            return self.package_id
        if self.kind and self.kind != "placeholder":
            return self.kind
        return None

    def validate(self) -> "IntegrationEntry":
        if not isinstance(self.name, str) or not self.name:
            raise ValueError("An integration needs a name.")
        if not isinstance(self.kind, str):
            raise ValueError("An integration's legacy kind must be text.")
        if self.package_id is not None:
            if not _is_valid_integration_package_id(self.package_id):
                raise ValueError("An integration needs a valid package ID.")
            if self.kind and self.kind not in ("placeholder", self.package_id):
                raise ValueError("The legacy kind conflicts with the package ID.")
        elif self.kind != "placeholder":
            if not self.kind:
                raise ValueError("An integration needs a package ID.")
            if not _is_valid_integration_package_id(self.kind):
                raise ValueError("An integration needs a valid package ID.")
        if not isinstance(self.enabled, bool):
            raise ValueError("An integration's enabled setting must be on or off.")
        if not isinstance(self.config, dict):
            raise ValueError("An integration's config must be a mapping of names to values.")
        if any(not isinstance(key, str) or not key for key in self.config):
            raise ValueError("An integration's config keys must be non-empty text.")
        try:
            json.dumps(self.config)
        except (TypeError, ValueError) as error:
            raise ValueError("An integration's config must be JSON-serializable.") from error
        return self

    def to_document(self) -> dict:
        return {
            "name": self.name,
            "package_id": self.resolved_package_id,
            "enabled": self.enabled,
            "config": dict(self.config),
        }

    @classmethod
    def from_document(cls, document: object) -> "IntegrationEntry":
        if not isinstance(document, dict):
            raise ValueError("A saved integration is not a JSON object.")

        legacy_kind = document.get("kind", "")
        package_id = document.get("package_id")
        if package_id is None and legacy_kind != "placeholder":
            package_id = legacy_kind or None

        config = document.get("config", {})
        if config is None:
            config = {}
        if not isinstance(config, dict):
            raise ValueError("An integration's config must be a mapping.")

        return cls(
            name=document.get("name", ""),
            enabled=document.get("enabled", False),
            config=dict(config),
            package_id=package_id,
            kind=(
                "placeholder"
                if legacy_kind == "placeholder"
                or ("package_id" in document and package_id is None)
                else ""
            ),
        ).validate()

@dataclass(frozen=True)
class Integrations:
    """Ordered integration settings, including settings for currently missing packages."""

    entries: tuple[IntegrationEntry, ...] = ()

    @property
    def any_enabled(self) -> bool:
        return any(entry.enabled for entry in self.entries)

    def validate(self) -> "Integrations":
        names: set[str] = set()
        package_ids: set[str] = set()
        for entry in self.entries:
            if not isinstance(entry, IntegrationEntry):
                raise ValueError("An integration entry is malformed.")
            entry.validate()
            if entry.name in names:
                raise ValueError(f"Two integrations share the name {entry.name!r}; names must be unique.")
            names.add(entry.name)

            package_id = entry.resolved_package_id
            if package_id is not None:
                if package_id in package_ids:
                    raise ValueError(f"Integration package ID {package_id!r} is configured more than once.")
                package_ids.add(package_id)
        return self

    def to_document(self) -> list[dict]:
        return [entry.to_document() for entry in self.entries]

    @classmethod
    def from_document(cls, document: object) -> "Integrations":
        if document is None:
            return cls()
        if not isinstance(document, dict):
            raise ValueError("Saved integrations are malformed.")
        raw_entries = document.get("entries")
        if raw_entries is None:
            return cls()
        if not isinstance(raw_entries, list):
            raise ValueError("Saved integrations are malformed.")
        entries = tuple(IntegrationEntry.from_document(entry) for entry in raw_entries)
        return cls(entries=entries).validate()

@dataclass(frozen=True)
class SetupState:
    onboarding_completed: bool = False
    url_handlers_enabled: bool = False
    previous_url_defaults: dict[str, str | None] | None = None
    close_after_launch: dict[str, ClosePreference] = field(default_factory=dict)
    update_checks_enabled: bool = False
    roseblox_update_checks: bool = True
    skipped_versions: dict[str, str] = field(default_factory=dict)
    update_apps: dict[str, bool] = field(default_factory=dict)
    auto_updates: dict[str, bool] = field(default_factory=dict)
    appearance: Appearance = field(default_factory=Appearance)
    plain_ctrl_click: bool = True
    multiple_players: bool = False
    expanded_sections: dict[str, bool] = field(default_factory=dict)
    while_playing: WhilePlaying = field(default_factory=WhilePlaying)
    network_settings: NetworkSettings = field(default_factory=NetworkSettings)
    integrations: Integrations = field(default_factory=Integrations)
    hooks: dict[str, AppHooks] = field(default_factory=dict)
    clients: dict[str, str] = field(default_factory=dict)

    def close_preference(self, app_type: str) -> ClosePreference:
        return self.close_after_launch.get(app_type, ClosePreference())

    def app_hooks(self, app_type: str) -> AppHooks:
        return self.hooks.get(app_type, AppHooks())

    def client(self, app_type: str) -> str:
        """What launches ``app_type``: "rosemary" or a key of ``clients.CLIENTS``."""
        return self.clients.get(app_type, "rosemary")

    def checks_updates(self, app_type: str) -> bool:
        """Whether the background checker looks for ``app_type`` updates; apps not listed are checked."""
        return self.update_checks_enabled and self.update_apps.get(app_type, True)

    def auto_update(self, app_type: str) -> bool:
        """Install new versions of ``app_type`` without asking; only while its update checks are on."""
        return self.checks_updates(app_type) and self.auto_updates.get(app_type, False)

_LOCKS: dict[Path, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()

def _path_lock(path: Path) -> threading.RLock:
    key = path.resolve()
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.RLock())

class SetupStore:
    """Small atomic JSON store separate from Library and version settings."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else default_setup_path()
        self._lock = _path_lock(self.path)

    def load(self) -> SetupState:
        with self._lock:
            document = self._read()
        completed = document.get("onboarding_completed", False)
        enabled = document.get("url_handlers_enabled", False)
        previous = document.get("previous_url_defaults", {})
        if not isinstance(completed, bool) or not isinstance(enabled, bool) or not isinstance(previous, dict):
            raise SetupSettingsError("Roseblox setup settings have an invalid format; the file was not changed.")
        if any(
            not isinstance(key, str)
            or (value is not None and not isinstance(value, str))
            for key, value in previous.items()
        ):
            raise SetupSettingsError("Saved URL-handler defaults are invalid; the file was not changed.")
        return SetupState(
            completed,
            enabled,
            dict(previous),
            close_after_launch=self._close_preferences(document.get("close_after_launch", {})),
            update_checks_enabled=self._boolean(document, "update_checks_enabled"),
            roseblox_update_checks=self._boolean(document, "roseblox_update_checks", True),
            skipped_versions=self._skipped_versions(document.get("skipped_versions", {})),
            update_apps=self._app_switches(document.get("update_apps", {}), "update checks"),
            auto_updates=self._app_switches(document.get("auto_updates", {}), "automatic update settings"),
            appearance=self._appearance(document.get("appearance", {})),
            plain_ctrl_click=self._boolean(document, "plain_ctrl_click", True),
            multiple_players=self._boolean(document, "multiple_players"),
            expanded_sections=self._expanded_sections(document.get("expanded_sections", {})),
            while_playing=self._while_playing(document.get("while_playing", {})),
            network_settings=self._network_settings(document.get("network_settings", {})),
            integrations=self._integrations(document.get("integrations", {})),
            hooks=self._hooks(document.get("hooks", {})),
            clients=self._clients(document.get("clients", {})),
        )

    def complete_onboarding(self) -> SetupState:
        return self._update(onboarding_completed=True)

    def save_url_handlers(
        self,
        enabled: bool,
        previous_defaults: dict[str, str | None] | None = None,
    ) -> SetupState:
        if not isinstance(enabled, bool):
            raise ValueError("URL-handler preference must be enabled or disabled.")
        return self._update(
            url_handlers_enabled=enabled,
            previous_url_defaults=dict(previous_defaults or {}),
        )

    def save_close_after_launch(self, app_type: str, preference: ClosePreference) -> SetupState:
        self._require_app_type(app_type)
        if not isinstance(preference.enabled, bool) or not isinstance(preference.only_from_link, bool):
            raise ValueError("Close-after-launch preferences must be enabled or disabled.")

        def change(document: dict) -> None:
            preferences = dict(document.get("close_after_launch") or {})
            preferences[app_type] = {
                "enabled": preference.enabled,
                "only_from_link": preference.only_from_link,
            }
            document["close_after_launch"] = preferences

        return self._modify(change)

    def save_update_checks(self, enabled: bool) -> SetupState:
        if not isinstance(enabled, bool):
            raise ValueError("The update-check preference must be enabled or disabled.")
        return self._update(update_checks_enabled=enabled)

    def save_roseblox_update_checks(self, enabled: bool) -> SetupState:
        if not isinstance(enabled, bool):
            raise ValueError("The Roseblox update-check preference must be enabled or disabled.")
        return self._update(roseblox_update_checks=enabled)

    def skip_version(self, app_type: str, version: str) -> SetupState:
        self._require_app_type(app_type)
        if not isinstance(version, str) or not version:
            raise ValueError("A Roblox version is required.")

        def change(document: dict) -> None:
            skipped = dict(document.get("skipped_versions") or {})
            skipped[app_type] = version
            document["skipped_versions"] = skipped

        return self._modify(change)

    def clear_skipped_versions(self) -> SetupState:
        return self._update(skipped_versions={})

    def save_auto_update(self, app_type: str, enabled: bool) -> SetupState:
        return self._save_app_switch("auto_updates", app_type, enabled)

    def save_update_app(self, app_type: str, enabled: bool) -> SetupState:
        """Choose whether ``app_type`` is checked; the checker itself is turned on by UpdateCheckerService."""
        return self._save_app_switch("update_apps", app_type, enabled)

    def _save_app_switch(self, key: str, app_type: str, enabled: bool) -> SetupState:
        self._require_app_type(app_type)
        if not isinstance(enabled, bool):
            raise ValueError("This setting must be on or off.")

        def change(document: dict) -> None:
            document[key] = {**(document.get(key) or {}), app_type: enabled}

        return self._modify(change)

    @staticmethod
    def _require_app_type(app_type: str) -> None:
        if app_type not in APP_TYPES:
            raise ValueError(f"Unknown Roblox application type: {app_type!r}")

    def save_appearance(self, appearance: Appearance) -> SetupState:
        appearance.validate()
        return self._update(appearance={
            "colors": appearance.colors, "style": appearance.style, "accent": appearance.accent,
        })

    def save_plain_ctrl_click(self, enabled: bool) -> SetupState:
        if not isinstance(enabled, bool):
            raise ValueError("The Ctrl + left-click setting must be on or off.")
        return self._update(plain_ctrl_click=enabled)

    def save_multiple_players(self, enabled: bool) -> SetupState:
        if not isinstance(enabled, bool):
            raise ValueError("The multiple Player setting must be on or off.")
        return self._update(multiple_players=enabled)

    def save_while_playing(self, settings: WhilePlaying) -> SetupState:
        settings.validate()
        return self._update(while_playing={
            "discord_presence": settings.discord_presence,
            "discord_join_button": settings.discord_join_button,
            "discord_application_id": settings.discord_application_id,
            "server_location": settings.server_location,
            "server_location_in_game": settings.server_location_in_game,
            "server_ping": settings.server_ping,
            "server_ping_constant": settings.server_ping_constant,
            "server_ping_yellow": settings.server_ping_yellow,
            "server_location_toast": settings.server_location_toast,
            "close_on_leave": settings.close_on_leave,
            "microphone_toggle": settings.microphone_toggle,
            "microphone_mode": settings.microphone_mode,
            "microphone_release_delay_ms": settings.microphone_release_delay_ms,
            "microphone_inverted": settings.microphone_inverted,
            "microphone_sounds": settings.microphone_sounds,
            "microphone_sound_volume": settings.microphone_sound_volume,
            "microphone_sound_on": settings.microphone_sound_on,
            "microphone_sound_off": settings.microphone_sound_off,
            "freeze_keybind": settings.freeze_keybind,
            "freeze_mode": settings.freeze_mode,
        })

    def save_network_settings(self, settings: NetworkSettings) -> SetupState:
        settings.validate()
        return self._update(network_settings={
            "record_connections": settings.record_connections,
            "retention_days": settings.retention_days,
            "max_servers": settings.max_servers,
            "prune_on_startup": settings.prune_on_startup,
            "min_connections": settings.min_connections,
        })

    def save_integrations(self, integrations: Integrations) -> SetupState:
        integrations.validate()
        return self._update(integrations={"entries": integrations.to_document()})

    def save_hooks(self, app_type: str, hooks: AppHooks) -> SetupState:
        self._require_app_type(app_type)
        hooks.validate()

        def change(document: dict) -> None:
            document["hooks"] = {
                **(document.get("hooks") or {}),
                app_type: {
                    "enabled": hooks.enabled,
                    "on_launch": hooks.on_launch.strip(),
                    "on_exit": hooks.on_exit.strip(),
                },
            }

        return self._modify(change)

    def save_client(self, app_type: str, client: str) -> SetupState:
        self._require_app_type(app_type)
        if not isinstance(client, str) or not client:
            raise ValueError("A Roblox client is required.")

        def change(document: dict) -> None:
            document["clients"] = {**(document.get("clients") or {}), app_type: client}

        return self._modify(change)

    def save_section_expanded(self, section: str, expanded: bool) -> SetupState:
        if not isinstance(section, str) or not section or not isinstance(expanded, bool):
            raise ValueError("Invalid Settings section state.")

        def change(document: dict) -> None:
            sections = dict(document.get("expanded_sections") or {})
            sections[section] = expanded
            document["expanded_sections"] = sections

        return self._modify(change)

    @staticmethod
    def _appearance(value: object) -> Appearance:
        invalid = SetupSettingsError("Saved appearance settings are invalid; the file was not changed.")
        if not isinstance(value, dict):
            raise invalid
        defaults = Appearance()
        try:
            return Appearance(
                value.get("colors", defaults.colors),
                value.get("style", defaults.style),
                value.get("accent", defaults.accent),
            ).validate()
        except ValueError as error:
            raise invalid from error

    @staticmethod
    def _while_playing(value: object) -> WhilePlaying:
        invalid = SetupSettingsError("Saved While Playing settings are invalid; the file was not changed.")
        if not isinstance(value, dict):
            raise invalid
        defaults = WhilePlaying()
        try:
            return WhilePlaying(**{
                name: value.get(name, getattr(defaults, name))
                for name in (
                    "discord_presence", "discord_join_button", "discord_application_id",
                    "server_location", "server_location_in_game", "server_ping", "server_ping_constant",
                    "server_ping_yellow", "server_location_toast", "close_on_leave", "microphone_toggle",
                    "microphone_mode",
                    "microphone_release_delay_ms", "microphone_inverted", "microphone_sounds",
                    "microphone_sound_volume", "microphone_sound_on", "microphone_sound_off",
                    "freeze_keybind", "freeze_mode",
                )
            }).validate()
        except ValueError as error:
            raise invalid from error

    @staticmethod
    def _network_settings(value: object) -> NetworkSettings:
        invalid = SetupSettingsError("Saved Networking settings are invalid; the file was not changed.")
        if not isinstance(value, dict):
            raise invalid
        defaults = NetworkSettings()
        record = value.get("record_connections", defaults.record_connections)
        retention = value.get("retention_days", defaults.retention_days)
        max_servers = value.get("max_servers", defaults.max_servers)
        prune = value.get("prune_on_startup", defaults.prune_on_startup)
        min_connections = value.get("min_connections", defaults.min_connections)
        try:
            return NetworkSettings(
                record_connections=record if isinstance(record, bool) else defaults.record_connections,
                retention_days=retention if isinstance(retention, int) and not isinstance(retention, bool) else defaults.retention_days,
                max_servers=max_servers if isinstance(max_servers, int) and not isinstance(max_servers, bool) else defaults.max_servers,
                prune_on_startup=prune if isinstance(prune, bool) else defaults.prune_on_startup,
                min_connections=min_connections if isinstance(min_connections, int) and not isinstance(min_connections, bool) else defaults.min_connections,
            ).validate()
        except ValueError as error:
            raise invalid from error

    @staticmethod
    def _integrations(value: object) -> Integrations:
        invalid = SetupSettingsError("Saved integration settings are invalid; the file was not changed.")
        try:
            return Integrations.from_document(value).validate()
        except ValueError as error:
            raise invalid from error

    @staticmethod
    def _hooks(value: object) -> dict[str, AppHooks]:
        invalid = SetupSettingsError("Saved hooks are invalid; the file was not changed.")
        if not isinstance(value, dict):
            raise invalid
        hooks = {}
        for app_type, entry in value.items():
            if app_type not in APP_TYPES or not isinstance(entry, dict):
                raise invalid
            try:
                hooks[app_type] = AppHooks(
                    entry.get("enabled", False), entry.get("on_launch", ""), entry.get("on_exit", "")
                ).validate()
            except ValueError as error:
                raise invalid from error
        return hooks

    @staticmethod
    def _clients(value: object) -> dict[str, str]:
        if not isinstance(value, dict) or any(
            key not in APP_TYPES or not isinstance(client, str) for key, client in value.items()
        ):
            raise SetupSettingsError("Saved Roblox clients are invalid; the file was not changed.")
        return dict(value)

    @staticmethod
    def _expanded_sections(value: object) -> dict[str, bool]:
        if not isinstance(value, dict) or any(
            not isinstance(key, str) or not isinstance(state, bool) for key, state in value.items()
        ):
            raise SetupSettingsError("Saved Settings layout is invalid; the file was not changed.")
        return dict(value)

    @staticmethod
    def _boolean(document: dict, key: str, default: bool = False) -> bool:
        value = document.get(key, default)
        if not isinstance(value, bool):
            raise SetupSettingsError("Roseblox setup settings have an invalid format; the file was not changed.")
        return value

    @staticmethod
    def _close_preferences(value: object) -> dict[str, ClosePreference]:
        invalid = SetupSettingsError("Saved close-after-launch settings are invalid; the file was not changed.")
        if not isinstance(value, dict):
            raise invalid
        preferences = {}
        for app_type, entry in value.items():
            if app_type not in APP_TYPES or not isinstance(entry, dict):
                raise invalid
            enabled = entry.get("enabled", False)
            only_from_link = entry.get("only_from_link", False)
            if not isinstance(enabled, bool) or not isinstance(only_from_link, bool):
                raise invalid
            preferences[app_type] = ClosePreference(enabled, only_from_link)
        return preferences

    @staticmethod
    def _skipped_versions(value: object) -> dict[str, str]:
        if not isinstance(value, dict) or any(
            key not in APP_TYPES or not isinstance(version, str) for key, version in value.items()
        ):
            raise SetupSettingsError("Saved skipped Roblox versions are invalid; the file was not changed.")
        return dict(value)

    @staticmethod
    def _app_switches(value: object, name: str) -> dict[str, bool]:
        if not isinstance(value, dict) or any(
            key not in APP_TYPES or not isinstance(enabled, bool) for key, enabled in value.items()
        ):
            raise SetupSettingsError(f"Saved per-app {name} are invalid; the file was not changed.")
        return dict(value)

    def _update(self, **updates: object) -> SetupState:
        return self._modify(lambda document: document.update(updates))

    def _modify(self, change) -> SetupState:
        # The update checker runs as a separate process and writes skipped versions,
        # so read-modify-write cycles are serialized across processes too.
        with self._lock, self._file_lock():
            document = self._read()
            change(document)
            document["version"] = 1
            self._write(document)
        return self.load()

    @contextlib.contextmanager
    def _file_lock(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            stream = open(self.path.with_name(self.path.name + ".lock"), "a")
        except OSError as error:
            raise SetupSettingsError(f"Could not lock Roseblox setup settings: {error}") from error
        with stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(stream, fcntl.LOCK_UN)

    def _read(self) -> dict:
        try:
            document = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {
                "version": 1,
                "onboarding_completed": False,
                "url_handlers_enabled": False,
                "previous_url_defaults": {},
            }
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise SetupSettingsError(f"Could not read Roseblox setup settings: {error}") from error
        if not isinstance(document, dict) or document.get("version") != 1:
            raise SetupSettingsError("Roseblox setup settings have an invalid format; the file was not changed.")
        return document

    def _write(self, document: dict) -> None:
        temporary_path: Path | None = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.path.parent, delete=False
            ) as stream:
                temporary_path = Path(stream.name)
                json.dump(document, stream, indent=2, sort_keys=True)
                stream.write("\n")
            os.replace(temporary_path, self.path)
        except OSError as error:
            if temporary_path is not None:
                try:
                    temporary_path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise SetupSettingsError(f"Could not save Roseblox setup settings: {error}") from error
