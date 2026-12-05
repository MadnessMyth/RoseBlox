"""Manage configured integrations and inspect discovered integration packages."""

from __future__ import annotations

from dataclasses import replace

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")

from gi.repository import Adw, Gtk

from ..backend.integration_reconciliation import reconcile_integrations
from ..backend.integration_settings import (
    IntegrationSettingsError,
    validate_integration_config,
)
from ..backend.setup import (
    IntegrationEntry,
    Integrations,
    SetupSettingsError,
    SetupStore,
)


class IntegrationsPage(Gtk.Box):
    """Manage saved integrations and display installed integration packages."""

    def __init__(self, window, *, setup_store: SetupStore | None = None) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        self.set_hexpand(True)
        self.set_margin_top(28)
        self.set_margin_bottom(28)
        self.set_margin_start(28)
        self.set_margin_end(28)
        self.window = window
        self.setup_store = setup_store or SetupStore()

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        heading = Gtk.Label(label="Integrations", xalign=0, hexpand=True)
        heading.add_css_class("title-1")
        header.append(heading)

        self.add_button = Gtk.Button(label="Add integration")
        self.add_button.add_css_class("suggested-action")
        self.add_button.set_valign(Gtk.Align.CENTER)
        self.add_button.set_tooltip_text("Add an unbound integration placeholder")
        self.add_button.connect("clicked", self._on_add)
        header.append(self.add_button)
        self.append(header)

        self.summary_label = Gtk.Label(xalign=0, wrap=True)
        self.summary_label.add_css_class("title-3")
        self.append(self.summary_label)

        self.entries_list = self._boxed_list()
        self.append(
            self._section(
                "Configured integrations",
                "Saved integrations and their current installation status.",
                self.entries_list,
            )
        )

        self.discovered_list = self._boxed_list()
        self.append(
            self._section(
                "Newly discovered",
                "Installed packages not yet added to your configuration. "
                "Adding one does not enable it.",
                self.discovered_list,
            )
        )

        self.issues_list = self._boxed_list()
        self.append(
            self._section(
                "Discovery issues",
                "Packages that could not be loaded or did not pass validation.",
                self.issues_list,
            )
        )

        self._refresh()

    # --- layout helpers -----------------------------------------------------

    @staticmethod
    def _boxed_list() -> Gtk.ListBox:
        listbox = Gtk.ListBox()
        listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        listbox.add_css_class("boxed-list")
        return listbox

    @staticmethod
    def _section(
        title: str, subtitle: str, content: Gtk.Widget
    ) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup()
        group.set_title(title)
        group.set_description(subtitle)
        group.add(content)
        return group

    @staticmethod
    def _clear_list(listbox: Gtk.ListBox) -> None:
        child = listbox.get_first_child()
        while child is not None:
            next_child = child.get_next_sibling()
            listbox.remove(child)
            child = next_child

    @staticmethod
    def _empty_row(title: str, subtitle: str) -> Adw.ActionRow:
        row = Adw.ActionRow()
        row.set_title(title)
        row.set_subtitle(subtitle)
        row.set_activatable(False)
        return row

    # --- state --------------------------------------------------------------

    def _current(self) -> Integrations:
        try:
            return self.setup_store.load().integrations
        except SetupSettingsError:
            return Integrations()

    def _refresh(self) -> None:
        integrations = self._current()
        discovery = getattr(self.window, "integration_discovery", None)
        manager = getattr(self.window, "integration_runtime_manager", None)

        self._clear_list(self.entries_list)
        self._clear_list(self.discovered_list)
        self._clear_list(self.issues_list)

        if discovery is None:
            self.entries_list.append(
                self._empty_row(
                    "Integration discovery unavailable",
                    "Installed packages have not been discovered yet.",
                )
            )
            self.discovered_list.append(
                self._empty_row("No packages to display", "Discovery is not available.")
            )
            self.issues_list.append(
                self._empty_row(
                    "No discovery information", "Discovery has not run yet."
                )
            )
            self.summary_label.set_label("Integration discovery unavailable")
            return

        reconciliation = reconcile_integrations(integrations, discovery)
        failed_ids = set(manager.failed_ids) if manager is not None else set()

        configured = [
            item for item in reconciliation.entries if item.configured_entry is not None
        ]
        newly_discovered = reconciliation.new

        for item in configured:
            entry = item.configured_entry
            assert entry is not None
            manifest = (
                discovery.manifests.get(item.package_id)
                if item.package_id is not None
                else None
            )

            self.entries_list.append(
                self._build_configured_row(
                    entry,
                    item.status,
                    item.package_id in failed_ids
                    if item.package_id is not None
                    else False,
                    manifest,
                )
            )

        if not configured:
            self.entries_list.append(
                self._empty_row(
                    "No integrations configured yet",
                    "Add an installed integration below, or create "
                    "an unbound placeholder.",
                )
            )

        for item in newly_discovered:
            manifest = discovery.manifests.get(item.package_id)

            display_name = manifest.name if manifest is not None else item.package_id
            description = manifest.description if manifest is not None else ""

            self.discovered_list.append(
                self._build_discovered_row(
                    item.package_id,
                    display_name,
                    description,
                )
            )

        if not newly_discovered:
            self.discovered_list.append(
                self._empty_row(
                    "No new integrations found",
                    "All discovered packages are already represented "
                    "in your configuration.",
                )
            )

        for issue in reconciliation.discovery_issues:
            row = self._empty_row(issue.entry_point, issue.message)
            self.issues_list.append(row)

        if not reconciliation.discovery_issues:
            self.issues_list.append(
                self._empty_row(
                    "No discovery issues", "All discovered packages passed validation."
                )
            )

        configured_count = len(configured)
        enabled_count = sum(
            1
            for item in configured
            if item.configured_entry is not None and item.configured_entry.enabled
        )
        failed_count = sum(
            1
            for item in configured
            if (item.package_id is not None and item.package_id in failed_ids)
        )

        self.summary_label.set_label(
            f"{configured_count} configured · {enabled_count} enabled · "
            f"{len(newly_discovered)} new · {len(reconciliation.missing)} missing · "
            f"{failed_count} failed"
        )

    def _build_configured_row(
        self,
        entry: IntegrationEntry,
        status: str,
        failed: bool,
        manifest=None,
    ) -> Adw.ActionRow:
        row = Adw.ActionRow()
        row.set_title(entry.name)

        package_id = entry.resolved_package_id
        if status == "unbound":
            details = "Unbound placeholder"
        elif status == "missing":
            details = "Package not installed"
        else:
            details = "Installed"

        details += " · enabled" if entry.enabled else " · disabled"
        if failed:
            details += " · runtime failed"

        if package_id:
            details = f"{package_id} — {details}"

        row.set_subtitle(details)
        row.set_activatable(False)

        switch = Gtk.Switch()
        switch.set_active(entry.enabled)
        switch.set_state(entry.enabled)
        switch.set_valign(Gtk.Align.CENTER)
        switch.connect("state-set", self._on_toggle, entry.name)
        row.add_suffix(switch)

        if status == "available" and manifest is not None:
            configure = Gtk.Button(label="Configure")
            configure.set_valign(Gtk.Align.CENTER)
            configure.set_tooltip_text("Configure this integration")
            configure.connect("clicked", self._on_configure, entry.resolved_package_id)
            row.add_suffix(configure)

        remove = Gtk.Button.new_from_icon_name("user-trash-symbolic")
        remove.set_valign(Gtk.Align.CENTER)
        remove.set_tooltip_text("Remove this integration configuration")
        remove.add_css_class("flat")
        remove.connect("clicked", self._on_remove, entry.name)
        row.add_suffix(remove)
        return row

    def _build_discovered_row(
        self,
        package_id: str,
        name: str,
        description: str,
    ) -> Adw.ActionRow:
        row = Adw.ActionRow()
        row.set_title(name)
        subtitle = package_id
        if description:
            subtitle = f"{package_id} — {description}"
        row.set_subtitle(subtitle)
        row.set_activatable(False)

        add = Gtk.Button(label="Add")
        add.set_valign(Gtk.Align.CENTER)
        add.add_css_class("suggested-action")
        add.set_tooltip_text("Save this integration as disabled")
        add.connect("clicked", self._on_add_discovered, package_id, name)
        row.add_suffix(add)
        return row

    def _on_configure(self, _button: Gtk.Button, package_id: str) -> None:
        discovery = getattr(self.window, "integration_discovery", None)
        if discovery is None:
            return

        manifest = discovery.manifests.get(package_id)
        if manifest is None:
            return

        integrations = self._current()
        entry = next(
            (
                item
                for item in integrations.entries
                if item.resolved_package_id == package_id
            ),
            None,
        )
        if entry is None:
            return

        schema = manifest.settings_schema
        fields = schema["fields"]

        dialog = Gtk.Window()
        dialog.set_title(f"{manifest.name} settings")
        dialog.set_transient_for(self.window)
        dialog.set_modal(True)
        dialog.set_default_size(520, 480)

        content = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=12,
        )
        content.set_margin_top(18)
        content.set_margin_bottom(18)
        content.set_margin_start(18)
        content.set_margin_end(18)
        dialog.set_child(content)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(
            Gtk.PolicyType.NEVER,
            Gtk.PolicyType.AUTOMATIC,
        )
        scrolled.set_vexpand(True)
        content.append(scrolled)

        fields_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=14,
        )
        scrolled.set_child(fields_box)

        controls = {}

        for field in fields:
            key = field["key"]
            field_type = field["type"]
            value = entry.config.get(key, field["default"])

            row = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=12,
            )
            row.set_hexpand(True)

            label = Gtk.Label(
                label=field["label"],
                xalign=0,
                hexpand=True,
            )
            label.set_wrap(True)
            row.append(label)

            if field_type == "boolean":
                control = Gtk.Switch()
                control.set_active(value)
                control.set_state(value)
                control.set_valign(Gtk.Align.CENTER)

            elif field_type == "choice":
                choices = field["choices"]
                model = Gtk.StringList.new([choice["label"] for choice in choices])
                control = Gtk.DropDown.new(model, None)
                selected = next(
                    (
                        index
                        for index, choice in enumerate(choices)
                        if choice["value"] == value
                    ),
                    0,
                )
                control.set_selected(selected)
                control.set_size_request(150, -1)

            else:
                control = Gtk.Entry()
                control.set_text(str(value))
                control.set_width_chars(20)
                control.set_max_width_chars(32)
                control.set_hexpand(True)

            row.append(control)
            fields_box.append(row)

            description = field.get("description", "")
            if description:
                help_label = Gtk.Label(
                    label=description,
                    xalign=0,
                    wrap=True,
                )
                help_label.add_css_class("dim-label")
                fields_box.append(help_label)

            controls[key] = (field, control)

        if not fields:
            fields_box.append(
                Gtk.Label(
                    label="This integration has no configurable settings.",
                    wrap=True,
                )
            )

        error_label = Gtk.Label(xalign=0, wrap=True)
        error_label.add_css_class("error")
        content.append(error_label)

        buttons = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=8,
            halign=Gtk.Align.END,
        )
        content.append(buttons)

        cancel_button = Gtk.Button(label="Cancel")
        cancel_button.connect("clicked", lambda _button: dialog.close())
        buttons.append(cancel_button)

        save_button = Gtk.Button(label="Save")
        save_button.add_css_class("suggested-action")
        save_button.set_sensitive(bool(fields))
        buttons.append(save_button)

        def on_save(_button: Gtk.Button) -> None:
            config = dict(entry.config)

            try:
                for key, (field, control) in controls.items():
                    field_type = field["type"]

                    if field_type == "boolean":
                        value = control.get_active()

                    elif field_type == "choice":
                        selected = control.get_selected()
                        choices = field["choices"]

                        if selected >= len(choices):
                            raise IntegrationSettingsError(
                                f"Invalid selection for {field['label']}."
                            )

                        value = choices[selected]["value"]

                    elif field_type == "integer":
                        try:
                            value = int(control.get_text())
                        except ValueError as exc:
                            raise IntegrationSettingsError(
                                f"{field['label']} must be an integer."
                            ) from exc

                    else:
                        value = control.get_text()

                    config[key] = value

                validated_config = validate_integration_config(
                    schema,
                    config,
                )

                current = self._current()
                found = False
                updated_entries = []

                for current_entry in current.entries:
                    if current_entry.resolved_package_id == package_id:
                        updated_entries.append(
                            replace(
                                current_entry,
                                config=validated_config,
                            )
                        )
                        found = True
                    else:
                        updated_entries.append(current_entry)

                if not found:
                    raise SetupSettingsError(
                        "This integration is no longer configured."
                    )

                self.setup_store.save_integrations(
                    Integrations(entries=tuple(updated_entries))
                )

            except (
                IntegrationSettingsError,
                SetupSettingsError,
                ValueError,
            ) as exc:
                error_label.set_label(str(exc))
                return

            dialog.close()
            self._refresh()

        save_button.connect("clicked", on_save)
        dialog.present()

    # --- actions ------------------------------------------------------------

    def _on_add(self, _button: Gtk.Button) -> None:
        integrations = self._current()
        existing = {entry.name for entry in integrations.entries}
        name = "New integration"
        index = 2
        while name in existing:
            name = f"New integration {index}"
            index += 1
        entries = (
            *integrations.entries,
            IntegrationEntry(name=name, kind="placeholder", enabled=False),
        )
        self._save(Integrations(entries=entries))

    def _on_add_discovered(
        self,
        _button: Gtk.Button,
        package_id: str,
        display_name: str,
    ) -> None:
        integrations = self._current()

        if any(
            entry.resolved_package_id == package_id for entry in integrations.entries
        ):
            self._refresh()
            return

        existing_names = {entry.name for entry in integrations.entries}
        name = display_name
        if name in existing_names:
            name = f"{display_name} ({package_id})"

        entries = (
            *integrations.entries,
            IntegrationEntry(
                name=name,
                package_id=package_id,
                enabled=False,
                config={},
            ),
        )
        self._save(Integrations(entries=entries))

    def _on_toggle(self, _switch: Gtk.Switch, state: bool, name: str) -> None:
        integrations = self._current()
        entries = tuple(
            replace(entry, enabled=state) if entry.name == name else entry
            for entry in integrations.entries
        )
        self._save(Integrations(entries=entries))

    def _on_remove(self, _button: Gtk.Button, name: str) -> None:
        integrations = self._current()
        entries = tuple(entry for entry in integrations.entries if entry.name != name)
        self._save(Integrations(entries=entries))

    def _save(self, integrations: Integrations) -> None:
        error: Exception | None = None
        try:
            self.setup_store.save_integrations(integrations)
        except (SetupSettingsError, ValueError) as exc:
            error = exc
        self._refresh()
        if error is not None:
            self.summary_label.set_label(f"Could not save: {error}")
