"""Reconcile installed integration packages with persisted user settings.

Reconciliation is intentionally read-only: it never changes saved settings,
installs packages, or starts integration runtimes.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .integrations import Integration, IntegrationDiscovery, IntegrationIssue
from .setup import IntegrationEntry, Integrations


IntegrationStatus = Literal["available", "missing", "new", "unbound"]


@dataclass(frozen=True, slots=True)
class ReconciledIntegration:
    """One configured or discovered integration and its current status."""

    package_id: str | None
    status: IntegrationStatus
    configured_entry: IntegrationEntry | None
    integration: Integration | None


@dataclass(frozen=True, slots=True)
class IntegrationReconciliation:
    """Read-only result of comparing settings with installed packages."""

    entries: tuple[ReconciledIntegration, ...]
    discovery_issues: tuple[IntegrationIssue, ...]

    @property
    def available(self) -> tuple[ReconciledIntegration, ...]:
        return tuple(item for item in self.entries if item.status == "available")

    @property
    def missing(self) -> tuple[ReconciledIntegration, ...]:
        return tuple(item for item in self.entries if item.status == "missing")

    @property
    def new(self) -> tuple[ReconciledIntegration, ...]:
        return tuple(item for item in self.entries if item.status == "new")

    @property
    def unbound(self) -> tuple[ReconciledIntegration, ...]:
        return tuple(item for item in self.entries if item.status == "unbound")


def reconcile_integrations(
    settings: Integrations,
    discovery: IntegrationDiscovery,
) -> IntegrationReconciliation:
    """Combine persisted configuration and installed-package discovery.

    Configured entries retain their saved order. Newly discovered packages
    are appended in discovery order. Missing packages and unbound placeholders
    remain visible, and no settings are changed.
    """
    if not isinstance(settings, Integrations):
        raise TypeError("settings must be an Integrations instance.")
    if not isinstance(discovery, IntegrationDiscovery):
        raise TypeError("discovery must be an IntegrationDiscovery instance.")

    settings.validate()

    reconciled: list[ReconciledIntegration] = []
    configured_ids: set[str] = set()

    for entry in settings.entries:
        package_id = entry.resolved_package_id

        if package_id is None:
            reconciled.append(
                ReconciledIntegration(
                    package_id=None,
                    status="unbound",
                    configured_entry=entry,
                    integration=None,
                )
            )
            continue

        configured_ids.add(package_id)
        integration = discovery.integrations.get(package_id)

        reconciled.append(
            ReconciledIntegration(
                package_id=package_id,
                status="available" if integration is not None else "missing",
                configured_entry=entry,
                integration=integration,
            )
        )

    for package_id, integration in discovery.integrations.items():
        if package_id in configured_ids:
            continue

        reconciled.append(
            ReconciledIntegration(
                package_id=package_id,
                status="new",
                configured_entry=None,
                integration=integration,
            )
        )

    return IntegrationReconciliation(
        entries=tuple(reconciled),
        discovery_issues=discovery.issues,
    )
