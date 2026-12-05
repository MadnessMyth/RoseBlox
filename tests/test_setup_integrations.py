"""Tests for the Integrations preference model and its SetupStore round-trip.

Covers IntegrationEntry/Integrations validation, document conversion, duplicate-name
rejection, and the SetupStore.save_integrations -> load().integrations round-trip
through a real JSON file (the SetupStore read/write/lock path is the production one).
"""

from __future__ import annotations

import pytest

from roseblox.backend.setup import (
    Integrations,
    IntegrationEntry,
    SetupSettingsError,
    SetupStore,
)

# --- IntegrationEntry -----------------------------------------------------------------------

def test_entry_defaults():
    entry = IntegrationEntry(name="dive", kind="null_bind_dive")
    assert entry.enabled is False
    assert entry.config == {}

def test_entry_validate_round_trips():
    entry = IntegrationEntry(name="dive", kind="null_bind_dive", enabled=True, config={"window_ms": 300})
    validated = entry.validate()
    assert validated is entry
    assert validated.to_document() == {
        "name": "dive",
        "package_id": "null_bind_dive",
        "enabled": True,
        "config": {"window_ms": 300},
    }

def test_entry_from_document_round_trips():
    entry = IntegrationEntry.from_document(
        {"name": "dive", "kind": "null_bind_dive", "enabled": True, "config": {"keys": ["a", "d"]}}
    )
    assert entry.config == {"keys": ["a", "d"]}
    assert entry.to_document()["config"] == {"keys": ["a", "d"]}

@pytest.mark.parametrize("bad", [
    {"name": "", "kind": "k"},
    {"name": "n", "kind": ""},
    {"name": "n", "kind": "k", "enabled": "yes"},
    {"name": "n", "kind": "k", "config": "not a dict"},
    {"name": "n", "kind": "k", "config": {"": "x"}},
])
def test_entry_validate_rejects_bad_fields(bad):
    with pytest.raises(ValueError):
        IntegrationEntry(**bad).validate()

def test_entry_rejects_non_json_config():
    # A set is not JSON-serializable and must be rejected at validate time.
    entry = IntegrationEntry(name="n", kind="k", config={"bad": {1, 2, 3}})
    with pytest.raises(ValueError):
        entry.validate()

# --- Integrations ---------------------------------------------------------------------------

def test_integrations_default_empty():
    integrations = Integrations()
    assert integrations.entries == ()
    assert integrations.any_enabled is False

def test_integrations_from_document_none_is_empty():
    assert Integrations.from_document(None).entries == ()

def test_integrations_from_document_empty_dict_is_empty():
    assert Integrations.from_document({}).entries == ()

def test_integrations_from_document_missing_entries_is_empty():
    assert Integrations.from_document({"other": 1}).entries == ()

def test_integrations_round_trip():
    entries = (
        IntegrationEntry(name="dive", kind="null_bind_dive", enabled=True, config={"window_ms": 300}),
        IntegrationEntry(name="other", kind="something", enabled=False),
    )
    integrations = Integrations(entries=entries)
    assert integrations.any_enabled is True
    restored = Integrations.from_document({"entries": integrations.to_document()})
    assert restored.entries[0].name == "dive"
    assert restored.entries[0].enabled is True
    assert restored.entries[0].config == {"window_ms": 300}
    assert restored.entries[1].name == "other"

def test_integrations_rejects_duplicate_package_ids():
    entries = (
        IntegrationEntry(name="Dive", package_id="null_bind_dive"),
        IntegrationEntry(name="Dive alternate", package_id="null_bind_dive"),
    )
    with pytest.raises(ValueError, match="package ID"):
        Integrations(entries=entries).validate()

def test_integrations_allow_multiple_unbound_placeholders():
    entries = (
        IntegrationEntry(name="New integration", kind="placeholder"),
        IntegrationEntry(name="New integration 2", kind="placeholder"),
    )
    assert len(Integrations(entries=entries).validate().entries) == 2

def test_integrations_reject_non_ascii_package_ids():
    with pytest.raises(ValueError, match="package ID"):
        IntegrationEntry(name="Invalid", package_id="dívé").validate()

def test_integrations_rejects_duplicate_names():
    entries = (
        IntegrationEntry(name="dive", kind="null_bind_dive"),
        IntegrationEntry(name="dive", kind="other"),
    )
    with pytest.raises(ValueError):
        Integrations(entries=entries).validate()

def test_integrations_from_document_rejects_malformed():
    with pytest.raises(ValueError):
        Integrations.from_document({"entries": "not a list"})
    with pytest.raises(ValueError):
        Integrations.from_document("not a dict")

# --- SetupStore round-trip ------------------------------------------------------------------

def test_store_default_integrations_empty(tmp_path):
    store = SetupStore(path=tmp_path / "setup.json")
    assert store.load().integrations.entries == ()

def test_store_save_and_reload_integrations(tmp_path):
    path = tmp_path / "setup.json"
    store = SetupStore(path=path)
    entries = (
        IntegrationEntry(name="dive", kind="null_bind_dive", enabled=True, config={"window_ms": 300, "keys": ["a", "d"]}),
        IntegrationEntry(name="overlay", kind="hud", enabled=False),
    )
    state = store.save_integrations(Integrations(entries=entries))
    assert state.integrations.entries[0].name == "dive"
    assert state.integrations.any_enabled is True

    reloaded = SetupStore(path=path).load()
    assert [e.name for e in reloaded.integrations.entries] == ["dive", "overlay"]
    assert reloaded.integrations.entries[0].enabled is True
    assert reloaded.integrations.entries[0].config == {"window_ms": 300, "keys": ["a", "d"]}
    assert reloaded.integrations.entries[1].enabled is False

def test_store_save_integrations_validates_first(tmp_path):
    store = SetupStore(path=tmp_path / "setup.json")
    bad = Integrations(entries=(IntegrationEntry(name="", kind="k"),))
    with pytest.raises(ValueError):
        store.save_integrations(bad)

def test_store_load_rejects_malformed_integrations(tmp_path):
    path = tmp_path / "setup.json"
    path.write_text('{"version": 1, "integrations": {"entries": "not a list"}}', encoding="utf-8")
    with pytest.raises(SetupSettingsError):
        SetupStore(path=path).load()

def test_store_preserves_other_settings_when_saving_integrations(tmp_path):
    path = tmp_path / "setup.json"
    store = SetupStore(path=path)
    store.save_integrations(Integrations(entries=(IntegrationEntry(name="dive", kind="null_bind_dive"),)))
    state = store.load()
    # Saving integrations must not clobber unrelated settings.
    assert state.integrations.entries[0].name == "dive"
    assert state.network_settings.max_servers == 200
    assert state.while_playing.discord_presence is False

def test_legacy_kind_is_migrated_to_package_id():
    legacy = {
        "entries": [
            {
                "name": "Dive",
                "kind": "null_bind_dive",
                "enabled": True,
                "config": {"window_ms": 300},
            }
        ]
    }

    integrations = Integrations.from_document(legacy)
    entry = integrations.entries[0]

    assert entry.package_id == "null_bind_dive"
    assert entry.resolved_package_id == "null_bind_dive"
    assert entry.enabled is True
    assert entry.config == {"window_ms": 300}
    assert "kind" not in entry.to_document()
    assert entry.to_document()["package_id"] == "null_bind_dive"

def test_missing_package_configuration_is_preserved():
    entry = IntegrationEntry(
        name="Previously installed Dive",
        package_id="null_bind_dive",
        enabled=True,
        config={"window_ms": 300},
    )
    restored = Integrations.from_document(
        {"entries": [entry.to_document()]}
    ).entries[0]

    assert restored.package_id == "null_bind_dive"
    assert restored.enabled is True
    assert restored.config == {"window_ms": 300}

def test_unbound_placeholder_round_trips_without_package_id():
    entry = IntegrationEntry(name="New integration", kind="placeholder")
    restored = IntegrationEntry.from_document(entry.to_document())

    assert restored.resolved_package_id is None
    assert restored.name == "New integration"
