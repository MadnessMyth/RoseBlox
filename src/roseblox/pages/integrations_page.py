"""Integrations: optional mods and behaviors applied when Roblox launches.

Each integration is a named entry with a ``kind`` (naming the mod, such as a future
``null_bind_dive``), an ``enabled`` switch and a free-form ``config`` mapping. Entries
persist through :class:`roseblox.backend.setup.SetupStore` and round-trip to the setup
JSON. This page only manages the list -- applying integrations at launch is handled
separately, keyed off ``setup_state.integrations.any_enabled``.
"""

from __future__ import annotations

from dataclasses import replace

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gtk  # noqa: E402

from ..backend.setup import (  # noqa: E402
    Integrations,
    IntegrationEntry,
    SetupSettingsError,
    SetupStore,
)


class IntegrationsPage(Gtk.Box):
    """A list of configured integrations with add, toggle and remove controls."""

    def __init__(self, window, *, setup_store: SetupStore | None = None) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        self.set_hexpand(True)
        self.set_margin_top(28)
        self.set_margin_bottom(28)
        self.set_margin_start(28)
        self.set_margin_end(28)
        self.window = window
        self.setup_store = setup_store or SetupStore()
        self._rows: list[Adw.ActionRow] = []

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        heading = Gtk.Label(label="Integrations", xalign=0, hexpand=True)
        heading.add_css_class("title-1")
        header.append(heading)
        self.add_button = Gtk.Button(label="Add integration")
        self.add_button.add_css_class("suggested-action")
        self.add_button.set_valign(Gtk.Align.CENTER)
        self.add_button.set_tooltip_text("Add a new integration")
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
                "Mods and behaviors applied when Roblox launches through Roseblox.",
                self.entries_list,
            )
        )

        self._refresh()

    # --- layout helpers -----------------------------------------------------

    def _boxed_list(self) -> Gtk.ListBox:
        listbox = Gtk.ListBox()
        listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        listbox.add_css_class("boxed-list")
        return listbox

    def _section(self, title: str, subtitle: str, content: Gtk.Widget) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup()
        group.set_title(title)
        group.set_description(subtitle)
        group.add(content)
        return group

    # --- state --------------------------------------------------------------

    def _current(self) -> Integrations:
        try:
            return self.setup_store.load().integrations
        except SetupSettingsError:
            return Integrations()

    def _refresh(self) -> None:
        integrations = self._current()
        child = self.entries_list.get_first_child()
        while child is not None:
            next_child = child.get_next_sibling()
            self.entries_list.remove(child)
            child = next_child
        self._rows.clear()

        if not integrations.entries:
            empty = Adw.ActionRow()
            empty.set_title("No integrations configured yet")
            empty.set_subtitle("Add one to apply a mod or behavior when Roblox launches.")
            empty.set_activatable(False)
            self.entries_list.append(empty)
            self.summary_label.set_label("No integrations configured")
            return

        for entry in integrations.entries:
            row = self._build_row(entry)
            self.entries_list.append(row)
            self._rows.append(row)

        count = len(integrations.entries)
        enabled = sum(1 for entry in integrations.entries if entry.enabled)
        self.summary_label.set_label(
            f"{count} integration{'s' if count != 1 else ''} configured, {enabled} enabled"
        )

    def _build_row(self, entry: IntegrationEntry) -> Adw.ActionRow:
        row = Adw.ActionRow()
        row.set_title(entry.name)
        package_label = entry.resolved_package_id or "Unbound placeholder"
        row.set_subtitle(f"{package_label} — {'enabled' if entry.enabled else 'disabled'}")
        row.set_activatable(False)

        switch = Gtk.Switch()
        switch.set_active(entry.enabled)
        switch.set_valign(Gtk.Align.CENTER)
        switch.connect("state-set", self._on_toggle, entry.name)
        row.add_suffix(switch)

        remove = Gtk.Button.new_from_icon_name("user-trash-symbolic")
        remove.set_valign(Gtk.Align.CENTER)
        remove.set_tooltip_text("Remove this integration")
        remove.add_css_class("flat")
        remove.connect("clicked", self._on_remove, entry.name)
        row.add_suffix(remove)
        return row

    # --- actions ------------------------------------------------------------

    def _on_add(self, _button: Gtk.Button) -> None:
        integrations = self._current()
        existing = {entry.name for entry in integrations.entries}
        name = "New integration"
        index = 2
        while name in existing:
            name = f"New integration {index}"
            index += 1
        entries = (*integrations.entries, IntegrationEntry(name=name, kind="placeholder", enabled=False))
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
