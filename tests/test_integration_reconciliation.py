"""Tests for read-only integration settings and discovery reconciliation."""

from dataclasses import FrozenInstanceError

import pytest

from roseblox.backend.integration_reconciliation import (
    reconcile_integrations,
)
from roseblox.backend.integrations import (
    IntegrationDiscovery,
    IntegrationIssue,
)
from roseblox.backend.setup import IntegrationEntry, Integrations


def configured(package_id, *, name=None, enabled=False, config=None):
    return IntegrationEntry(
        name=name or package_id,
        package_id=package_id,
        enabled=enabled,
        config=config or {},
    )


def discovery(*package_ids, issues=()):
    return IntegrationDiscovery(
        integrations={package_id: object() for package_id in package_ids},
        issues=tuple(issues),
    )


def test_configured_installed_integration_is_available():
    entry = configured(
        "example",
        enabled=True,
        config={"keybind": "LeftCtrl"},
    )

    result = reconcile_integrations(
        Integrations(entries=(entry,)),
        discovery("example"),
    )

    assert len(result.entries) == 1
    item = result.entries[0]
    assert item.status == "available"
    assert item.package_id == "example"
    assert item.configured_entry is entry
    assert item.integration is not None
    assert result.available == (item,)


def test_configured_missing_integration_preserves_settings():
    entry = configured(
        "missing_package",
        enabled=True,
        config={"setting": "preserve me"},
    )

    result = reconcile_integrations(
        Integrations(entries=(entry,)),
        discovery(),
    )

    item = result.entries[0]
    assert item.status == "missing"
    assert item.package_id == "missing_package"
    assert item.configured_entry is entry
    assert item.configured_entry.enabled is True
    assert item.configured_entry.config == {"setting": "preserve me"}
    assert item.integration is None
    assert result.missing == (item,)


def test_newly_discovered_integration_has_no_saved_configuration():
    installed = object()

    result = reconcile_integrations(
        Integrations(),
        IntegrationDiscovery(integrations={"new_package": installed}),
    )

    item = result.entries[0]
    assert item.status == "new"
    assert item.package_id == "new_package"
    assert item.configured_entry is None
    assert item.integration is installed
    assert result.new == (item,)


def test_new_discovery_does_not_create_or_enable_saved_settings():
    settings = Integrations()

    reconcile_integrations(settings, discovery("new_package"))

    assert settings.entries == ()


def test_unbound_placeholders_are_preserved():
    placeholder = IntegrationEntry(
        name="Not configured yet",
        kind="placeholder",
    )

    result = reconcile_integrations(
        Integrations(entries=(placeholder,)),
        discovery("installed_package"),
    )

    assert result.entries[0].status == "unbound"
    assert result.entries[0].configured_entry is placeholder
    assert result.entries[0].package_id is None
    assert result.entries[1].status == "new"
    assert result.unbound == (result.entries[0],)


def test_configured_order_is_preserved_and_new_packages_are_appended():
    first = configured("first")
    missing = configured("missing")
    third = configured("third")

    result = reconcile_integrations(
        Integrations(entries=(first, missing, third)),
        discovery("third", "new_a", "first", "new_b"),
    )

    assert [
        (item.package_id, item.status)
        for item in result.entries
    ] == [
        ("first", "available"),
        ("missing", "missing"),
        ("third", "available"),
        ("new_a", "new"),
        ("new_b", "new"),
    ]


def test_discovery_issues_are_preserved():
    issue = IntegrationIssue(
        entry_point="broken",
        message="Import failed",
    )

    result = reconcile_integrations(
        Integrations(),
        discovery(issues=(issue,)),
    )

    assert result.discovery_issues == (issue,)


def test_reconciliation_does_not_mutate_configuration():
    entry = configured(
        "example",
        enabled=True,
        config={"nested": {"value": 42}},
    )
    settings = Integrations(entries=(entry,))
    original_config = {"nested": {"value": 42}}

    reconcile_integrations(settings, discovery("example", "new_package"))

    assert entry.enabled is True
    assert entry.config == original_config
    assert settings.entries == (entry,)


def test_reconciliation_rejects_duplicate_configured_package_ids():
    settings = Integrations(
        entries=(
            configured("duplicate", name="First"),
            configured("duplicate", name="Second"),
        )
    )

    with pytest.raises(ValueError, match="package ID"):
        reconcile_integrations(settings, discovery("duplicate"))


def test_reconciliation_rejects_invalid_arguments():
    with pytest.raises(TypeError, match="settings"):
        reconcile_integrations(None, discovery())

    with pytest.raises(TypeError, match="discovery"):
        reconcile_integrations(Integrations(), None)


def test_result_is_immutable():
    result = reconcile_integrations(
        Integrations(),
        discovery("example"),
    )

    with pytest.raises(FrozenInstanceError):
        result.entries = ()
