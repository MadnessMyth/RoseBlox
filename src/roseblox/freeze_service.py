"""Runs the Roblox freeze toggle next to a Player and answers ``roseblox --freeze``.

A windowless companion of the ActivityWatcher, mirroring the microphone service:
its own thread holds a GLib main loop that owns a GlobalShortcuts session and a
D-Bus interface. Holding the bound key (or ``roseblox --freeze press``) sends
``SIGSTOP`` to the verified Roblox process; releasing it sends ``SIGCONT``.

Linux has no equivalent of the Windows "hold the title bar" modal move loop, so
the whole Roblox process is stopped. That pauses every thread, including the
network one, so holding the freeze past Roblox's network timeout (~20–30 s)
drops you from the server — the same way a long Windows tab-freeze does. The
service always resumes Roblox before it stops, so a closed watcher or a turned-
off setting never leaves the game stopped.
"""

from __future__ import annotations

import signal
import sys
import threading
from typing import Callable

from gi.repository import Gio, GLib

from .backend.clients import signal_game
from .backend.global_shortcuts import (
    FREEZE_DESCRIPTION,
    FREEZE_SHORTCUT,
    ShortcutsSession,
    open_connection,
)
from .backend.rosemary import read_process_snapshot

APP_ID = "io.github.roseblox.Roseblox"
BUS_NAME = "io.github.roseblox.Roseblox.Freeze"
OBJECT_PATH = "/io/github/roseblox/Roseblox/Freeze"
INTERFACE = "io.github.roseblox.Roseblox.Freeze"
INTERFACE_XML = f"""
<node>
  <interface name="{INTERFACE}">
    <method name="Toggle"/>
    <method name="Press"/>
    <method name="Release"/>
    <method name="SetFrozen"><arg name="frozen" type="b" direction="in"/></method>
    <property name="Frozen" type="b" access="read"/>
    <property name="Mode" type="s" access="read"/>
    <property name="Hotkey" type="s" access="read"/>
  </interface>
</node>
"""
COMMANDS = ("toggle", "press", "release", "on", "off", "status")
FREEZE_USAGE = "Usage: roseblox --freeze toggle|press|release|on|off|status"
NOT_RUNNING = (
    "The freeze toggle is not running. It runs while Roblox Player is open with "
    "Settings > While Playing > Freeze keybind turned on."
)


class FreezeService:
    """Owns a shortcuts session and a D-Bus interface while Roblox Player is open."""

    def __init__(
        self,
        pid: int,
        start_time: int,
        mode: str,
        *,
        log: Callable[[str], None] = lambda message: print(f"roseblox freeze: {message}", file=sys.stderr, flush=True),
        process_snapshot=read_process_snapshot,
        signal_process=signal_game,
        connection_factory=lambda: open_connection(APP_ID),
        shortcuts_factory=ShortcutsSession,
    ) -> None:
        self.pid = pid
        self.start_time = start_time
        self.mode = mode
        self.log = log
        self.process_snapshot = process_snapshot
        self.signal_process = signal_process
        self.connection_factory = connection_factory
        self.shortcuts_factory = shortcuts_factory
        self.context: GLib.MainContext | None = None
        self.loop: GLib.MainLoop | None = None
        self.thread: threading.Thread | None = None
        self.frozen = False
        self.hotkey = ""
        self._ready = threading.Event()
        self._connection: Gio.DBusConnection | None = None
        self._owner_id = 0
        self._registration = 0
        self._shortcuts: ShortcutsSession | None = None

    # Called from the watcher's thread.

    def start(self) -> None:
        self.thread = threading.Thread(target=self._run, name="roseblox-freeze", daemon=True)
        self.thread.start()
        self._ready.wait(5)

    def configure(self, mode: str) -> None:
        self._invoke(lambda: self._configure(mode))

    def stop(self, timeout: float = 5.0) -> None:
        self._invoke(self._shutdown)
        if self.thread is not None:
            self.thread.join(timeout)

    def _invoke(self, function: Callable[[], None]) -> None:
        if self.context is None:
            return

        def call(*_data) -> bool:
            function()
            return GLib.SOURCE_REMOVE

        source = GLib.idle_source_new()
        source.set_priority(GLib.PRIORITY_DEFAULT)
        source.set_callback(call)
        source.attach(self.context)

    # Everything below runs on the service thread.

    def _run(self) -> None:
        self.context = GLib.MainContext.new()
        self.context.push_thread_default()
        self.loop = GLib.MainLoop.new(self.context, False)
        try:
            try:
                self._connection = self.connection_factory()
            except GLib.Error as error:
                self.log(f"no session bus: {error.message}")
                return
            node = Gio.DBusNodeInfo.new_for_xml(INTERFACE_XML)
            self._interface = node.interfaces[0]
            self._owner_id = Gio.bus_own_name_on_connection(
                self._connection, BUS_NAME, Gio.BusNameOwnerFlags.NONE, self._acquired, self._lost,
            )
            self._ready.set()
            self.loop.run()
        finally:
            self._ready.set()
            self.context.pop_thread_default()

    def _acquired(self, connection, _name) -> None:
        self.log(f"in charge of Roblox's freeze ({self.mode} mode, pid {self.pid})")
        self._registration = connection.register_object(
            OBJECT_PATH, self._interface, self._method_call, self._get_property, None,
        )
        self._shortcuts = self.shortcuts_factory(
            connection, on_activated=self._activated, on_deactivated=self._deactivated, on_changed=self._hotkey_changed,
        )
        self._shortcuts.start([(FREEZE_SHORTCUT, FREEZE_DESCRIPTION)], self._shortcuts_bound)

    def _lost(self, _connection, _name) -> None:
        # Called with no connection when the bus goes away, and while queued behind another service.
        self._release_control()

    def _release_control(self) -> None:
        if self._shortcuts is not None:
            self._shortcuts.close()
            self._shortcuts = None
        if self._registration and self._connection is not None:
            self._connection.unregister_object(self._registration)
            self._registration = 0

    def _shutdown(self) -> None:
        # Never leave Roblox stopped: resume it before tearing down, even when the
        # watcher is stopping because the setting was turned off mid-game.
        self._set_frozen(False)
        self._release_control()
        if self._owner_id:
            Gio.bus_unown_name(self._owner_id)
            self._owner_id = 0
        if self._connection is not None:
            try:
                self._connection.flush_sync(None)
            except GLib.Error:
                pass
        if self.loop is not None:
            self.loop.quit()

    def _configure(self, mode: str) -> None:
        self.mode = mode

    def _shortcuts_bound(self, shortcuts, error) -> None:
        if error:
            self.log(f"{error} Bind a key to `roseblox --freeze toggle` in your desktop's keyboard settings instead.")
            return
        self._hotkey_changed(shortcuts)

    def _hotkey_changed(self, shortcuts) -> None:
        for shortcut in shortcuts or []:
            if shortcut.id == FREEZE_SHORTCUT:
                self.hotkey = shortcut.trigger
                self.log(f"hotkey: {shortcut.trigger or 'not set yet'}")

    def _activated(self, identifier: str) -> None:
        if identifier != FREEZE_SHORTCUT:
            return
        # Toggle mode flips on each press and ignores the release; hold mode freezes on press.
        if self.mode == "toggle":
            self._set_frozen(not self.frozen)
        else:
            self._set_frozen(True)

    def _deactivated(self, identifier: str) -> None:
        if identifier != FREEZE_SHORTCUT:
            return
        if self.mode == "hold":
            self._set_frozen(False)

    def _alive(self) -> bool:
        snapshot = self.process_snapshot(self.pid)
        return snapshot is not None and snapshot.start_time == self.start_time

    def _signal(self, sig: int) -> bool:
        if not self._alive():
            return False
        try:
            self.signal_process(self.pid, sig)
        except ProcessLookupError:
            return False
        except OSError as error:
            self.log(f"could not signal Roblox: {error}")
            return False
        return True

    def _set_frozen(self, frozen: bool) -> None:
        if frozen == self.frozen:
            return
        if frozen:
            if self._signal(signal.SIGSTOP):
                self.frozen = True
        else:
            # A SIGCONT is harmless to a process that already exited, but is not sent to a
            # recycled pid: the start-time check above guards against signaling the wrong process.
            if self._alive():
                try:
                    self.signal_process(self.pid, signal.SIGCONT)
                except (ProcessLookupError, OSError):
                    pass
            self.frozen = False
        self._emit_frozen()

    def _emit_frozen(self) -> None:
        if self._connection is None or not self._registration:
            return
        self._connection.emit_signal(
            None, OBJECT_PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged",
            GLib.Variant("(sa{sv}as)", (INTERFACE, {"Frozen": GLib.Variant("b", self.frozen)}, [])),
        )

    def _method_call(self, _connection, _sender, _path, _interface, method, parameters, invocation) -> None:
        if method == "Toggle":
            self._set_frozen(not self.frozen)
        elif method == "Press":
            self._set_frozen(True)
        elif method == "Release":
            self._set_frozen(False)
        elif method == "SetFrozen":
            self._set_frozen(parameters.unpack()[0])
        invocation.return_value(None)

    def _get_property(self, _connection, _sender, _path, _interface, name):
        if name == "Frozen":
            return GLib.Variant("b", bool(self.frozen))
        if name == "Mode":
            return GLib.Variant("s", self.mode)
        return GLib.Variant("s", self.hotkey)


def command_main(argv: list[str], bus: Gio.DBusConnection | None = None) -> int:
    """``roseblox --freeze COMMAND`` for desktops without global shortcuts, or for scripts."""
    arguments = [item for item in argv[1:] if item != "--freeze"]
    if len(arguments) != 1 or arguments[0] not in COMMANDS:
        print(FREEZE_USAGE, file=sys.stderr)
        return 2
    command = arguments[0]
    try:
        bus = bus or Gio.bus_get_sync(Gio.BusType.SESSION, None)
        if command == "status":
            reply = bus.call_sync(
                BUS_NAME, OBJECT_PATH, "org.freedesktop.DBus.Properties", "GetAll", GLib.Variant("(s)", (INTERFACE,)),
                GLib.VariantType.new("(a{sv})"), Gio.DBusCallFlags.NO_AUTO_START, 3000, None,
            )
            properties = reply.unpack()[0]
            state = "frozen" if properties.get("Frozen") else "running"
            hotkey = properties.get("Hotkey") or "none"
            mode = properties.get("Mode", "toggle")
            print(f"{state} ({mode} mode, hotkey: {hotkey})")
            return 0
        method, parameters = {
            "toggle": ("Toggle", None),
            "press": ("Press", None),
            "release": ("Release", None),
            "on": ("SetFrozen", GLib.Variant("(b)", (True,))),
            "off": ("SetFrozen", GLib.Variant("(b)", (False,))),
        }[command]
        bus.call_sync(BUS_NAME, OBJECT_PATH, INTERFACE, method, parameters, None,
                      Gio.DBusCallFlags.NO_AUTO_START, 3000, None)
    except GLib.Error as error:
        if Gio.DBusError.is_remote_error(error) and Gio.DBusError.get_remote_error(error) in (
            "org.freedesktop.DBus.Error.ServiceUnknown", "org.freedesktop.DBus.Error.NameHasNoOwner",
        ):
            print(NOT_RUNNING, file=sys.stderr)
        else:
            print(f"roseblox --freeze: {error.message}", file=sys.stderr)
        return 1
    return 0
