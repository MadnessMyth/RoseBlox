
"""Compositor-specific focused-window PID detection."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Mapping, Set


def _run(command: list[str], timeout: float = 0.25) -> str | None:
    try:
        result = subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return None

    return result.stdout.strip()


def focused_window_pid() -> int | None:
    """Return the focused window's PID on supported Wayland compositors."""
    if os.environ.get("NIRI_SOCKET"):
        output = _run(["niri", "msg", "--json", "focused-window"])
        if not output:
            return None

        try:
            data = json.loads(output)
        except (TypeError, ValueError):
            return None

        def find_pid(value: object) -> int | None:
            if isinstance(value, Mapping):
                pid = value.get("pid")
                if isinstance(pid, int) and not isinstance(pid, bool):
                    return pid

                for child in value.values():
                    result = find_pid(child)
                    if result is not None:
                        return result

            elif isinstance(value, list):
                for child in value:
                    result = find_pid(child)
                    if result is not None:
                        return result

            return None

        return find_pid(data)

    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
    if (
        os.environ.get("KDE_SESSION_VERSION")
        or "kde" in desktop
        or "plasma" in desktop
    ):
        output = _run(["kdotool", "getactivewindow", "getwindowpid"])
        if output:
            try:
                return int(output.splitlines()[0].strip())
            except (ValueError, IndexError):
                return None

    return None


def is_expected_window_focused(expected_pids: Set[int]) -> bool:
    """Return whether the focused window belongs to an expected Player PID."""
    if not expected_pids:
        return False

    pid = focused_window_pid()
    return pid is not None and pid in expected_pids
