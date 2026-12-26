"""Commands the user wants run when Roblox Player or Roblox Studio starts and exits."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

LAUNCH = "launch"
EXIT = "exit"
SHELL = "/bin/sh"


@dataclass(frozen=True)
class AppHooks:
    """One application's hooks. Turning them off keeps the commands."""

    enabled: bool = False
    on_launch: str = ""
    on_exit: str = ""

    @property
    def active(self) -> bool:
        return self.enabled and bool(self.on_launch.strip() or self.on_exit.strip())

    def command(self, event: str) -> str:
        return {LAUNCH: self.on_launch, EXIT: self.on_exit}[event].strip()

    def validate(self) -> "AppHooks":
        if not isinstance(self.enabled, bool):
            raise ValueError("Hooks must be on or off.")
        for command in (self.on_launch, self.on_exit):
            if not isinstance(command, str) or "\0" in command:
                raise ValueError("A hook command must be text without NUL characters.")
        return self


def hook_environment(app_type: str, event: str, pid: int, environ: Mapping[str, str] | None = None) -> dict[str, str]:
    return {
        **(os.environ if environ is None else environ),
        "ROSEBLOX_APP": app_type,
        "ROSEBLOX_EVENT": event,
        "ROSEBLOX_PID": str(pid),
    }


def run_hook(command: str, app_type: str, event: str, pid: int) -> subprocess.Popen:
    """Start a hook without waiting for it.

    The user typed the command, so it goes through the shell and may use pipes, ``&&`` and ``~``. It gets its own
    session, so it is not tied to Roblox or Roseblox, and writes to the caller's output.
    """
    return subprocess.Popen(
        [SHELL, "-c", command],
        stdin=subprocess.DEVNULL,
        env=hook_environment(app_type, event, pid),
        cwd=Path.home(),
        start_new_session=True,
    )
