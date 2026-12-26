"""Windowless runner of the launch and exit hooks of one Roblox Player or Studio launch.

It runs as ``roseblox --hooks APP_TYPE PID START_TIME`` so the exit hook still runs after the Roseblox window
closes, and exits once that Rosemary process has exited and the exit hook is done.
"""

from __future__ import annotations

import subprocess
import sys
import time

from .backend.appimage import appimage_path
from .backend.hooks import EXIT, LAUNCH, AppHooks, run_hook
from .backend.rosemary import read_process_snapshot
from .backend.setup import APP_TYPES, SetupSettingsError, SetupStore

USAGE = "Usage: roseblox --hooks APP_TYPE PID START_TIME"
POLL_SECONDS = 1.0


def _log(message: str) -> None:
    print(f"roseblox hooks: {message}", file=sys.stderr, flush=True)


class HookRunner:
    """Runs the hooks as they were when Roblox started, so a launch and its exit always belong together."""

    def __init__(
        self,
        app_type: str,
        pid: int,
        start_time: int,
        hooks: AppHooks,
        *,
        run=run_hook,
        sleep=time.sleep,
        process_snapshot=read_process_snapshot,
    ) -> None:
        self.app_type = app_type
        self.pid = pid
        self.start_time = start_time
        self.hooks = hooks
        self.run_hook = run
        self.sleep = sleep
        self.process_snapshot = process_snapshot

    def alive(self) -> bool:
        snapshot = self.process_snapshot(self.pid)
        return snapshot is not None and snapshot.start_time == self.start_time

    def run(self) -> int:
        if not self.hooks.active:
            return 0
        # Roseblox saw this process running a moment ago, so both hooks run even if it has exited since.
        launch = self._start(LAUNCH)
        while self.alive():
            self.sleep(POLL_SECONDS)
            if launch is not None and launch.poll() is not None:
                self._finished(LAUNCH, launch)
                launch = None
        exit_hook = self._start(EXIT)
        if exit_hook is not None:
            exit_hook.wait()
            self._finished(EXIT, exit_hook)
        return 0

    def _start(self, event: str) -> subprocess.Popen | None:
        command = self.hooks.command(event)
        if not command:
            return None
        # The command itself stays out of the log, because it may contain a password or token.
        _log(f"running the {self.app_type} {event} hook")
        try:
            return self.run_hook(command, self.app_type, event, self.pid)
        except OSError as error:
            _log(f"the {self.app_type} {event} hook did not start: {error}")
            return None

    def _finished(self, event: str, process: subprocess.Popen) -> None:
        if process.returncode != 0:
            _log(f"the {self.app_type} {event} hook failed with status {process.returncode}")


def hooks_arguments(app_type: str, pid: int, start_time: int) -> list[str]:
    executable = appimage_path()
    command = [executable] if executable else [sys.executable, "-m", "roseblox"]
    return [*command, "--hooks", app_type, str(pid), str(start_time)]


def main(argv: list[str]) -> int:
    arguments = [item for item in argv[1:] if item != "--hooks"]
    if (
        len(arguments) != 3
        or arguments[0] not in APP_TYPES
        or not arguments[1].isdigit()
        or not arguments[2].isdigit()
    ):
        print(USAGE, file=sys.stderr)
        return 2
    try:
        hooks = SetupStore().load().app_hooks(arguments[0])
    except SetupSettingsError as error:
        _log(str(error))
        return 1
    return HookRunner(arguments[0], int(arguments[1]), int(arguments[2]), hooks).run()
