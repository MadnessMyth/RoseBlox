"""Discover Roblox guest processes registered with a Rosemary server.

Rosemary's guest process table is authoritative for guest executable names.
Linux procfs supplies host-side process-lifetime verification.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .process import ProcessIdentity, read_process_identity
from .rosemary import LaunchSession, bundle_executable
from .rosemary_paths import guest_path


DEFAULT_QUERY_TIMEOUT = 3.0
_CRASH_HANDLER_NAME = re.compile(r"(?:^|/)RobloxCrashHandler(?=\s|$)")
_PLAYER_PID = re.compile(r"(?:^|\s)--annotation=PID=(\d+)(?=\s|$)")
_STUDIO_PID = re.compile(r"(?:^|\s)--studioPid(?:=|\s+)(\d+)(?=\s|$)")


class RosemaryProcessError(RuntimeError):
    """Rosemary's guest process table could not be queried or verified."""


@dataclass(frozen=True, slots=True)
class GuestProcessRecord:
    """One row from Rosemary's guest process table."""

    pid: int
    parent_pid: int
    state: str
    command: str


@dataclass(frozen=True, slots=True)
class ProcessAssociation:
    """A guest process row paired with its verified Linux process identity."""

    guest: GuestProcessRecord
    host: ProcessIdentity


@dataclass(frozen=True, slots=True)
class SessionProcessSnapshot:
    """A verified Roblox root and its explicitly associated CrashHandlers.

    ``processes`` is the complete Rosemary prefix/server process-table snapshot;
    entries other than ``root`` and ``crash_handlers`` are not attributed to
    this Roseblox launch session.
    """

    root: ProcessAssociation
    crash_handlers: tuple[ProcessAssociation, ...]
    processes: tuple[GuestProcessRecord, ...]


def parse_process_table(output: str) -> tuple[GuestProcessRecord, ...]:
    """Parse ``ps -ww -axo pid,ppid,stat,command`` output.

    The command column is preserved as one string. It is not shell-tokenized:
    Rosemary's human-readable command output is not a lossless argv format.
    """
    records: list[GuestProcessRecord] = []
    seen: set[int] = set()

    for line_number, line in enumerate(output.splitlines(), start=1):
        if not line.strip():
            continue

        columns = line.split(maxsplit=3)
        if not columns or not columns[0].isdigit():
            # Ignore the header and any non-process informational lines.
            continue

        if len(columns) != 4:
            raise ValueError(
                f"Malformed Rosemary process-table row at line {line_number}."
            )

        try:
            pid = int(columns[0])
            parent_pid = int(columns[1])
        except ValueError as error:
            raise ValueError(
                f"Invalid PID in Rosemary process-table row at line {line_number}."
            ) from error

        state = columns[2]
        command = columns[3].strip()

        if pid <= 0 or parent_pid < 0 or not state or not command:
            raise ValueError(
                f"Invalid Rosemary process-table row at line {line_number}."
            )

        if pid in seen:
            raise ValueError(f"Duplicate PID {pid} in Rosemary process table.")
        seen.add(pid)

        # BSD ps state strings can contain additional flags, e.g. Ss or R+.
        if "Z" in state or "X" in state:
            continue

        records.append(
            GuestProcessRecord(
                pid=pid,
                parent_pid=parent_pid,
                state=state,
                command=command,
            )
        )

    return tuple(records)


def query_process_table(
    session: LaunchSession,
    *,
    timeout: float = DEFAULT_QUERY_TIMEOUT,
) -> tuple[GuestProcessRecord, ...]:
    """Query the guest process table using the session's Rosemary environment.

    Call this from a worker thread, never from the GTK main thread.
    """
    if timeout <= 0:
        raise ValueError("The Rosemary process-table timeout must be positive.")

    if session.launch_environment is None:
        raise RosemaryProcessError(
            "This launch session has no captured Rosemary environment."
        )

    if session.process.poll() is not None:
        raise RosemaryProcessError("The Rosemary launch process has exited.")

    try:
        result = subprocess.run(
            [
                session.rosemary_path,
                "/bin/ps",
                "-ww",
                "-axo",
                "pid,ppid,stat,command",
            ],
            env=session.launch_environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise RosemaryProcessError(
            f"Rosemary's guest process query exceeded {timeout:g} seconds."
        ) from error
    except OSError as error:
        raise RosemaryProcessError(
            f"Could not execute Rosemary's guest process query: {error}"
        ) from error

    if result.returncode != 0:
        detail = result.stderr.strip() or "No diagnostic output was provided."
        raise RosemaryProcessError(
            f"Rosemary's guest process query failed: {detail}"
        )

    try:
        return parse_process_table(result.stdout)
    except ValueError as error:
        raise RosemaryProcessError(
            f"Could not parse Rosemary's guest process table: {error}"
        ) from error


def _matches_executable(command: str, expected: str) -> bool:
    """Match the exact executable prefix without splitting paths containing spaces."""
    return command == expected or command.startswith(expected + " ")


def _referenced_root_pid(command: str) -> int | None:
    """Extract an explicit Roblox root PID from a CrashHandler command."""
    match = _PLAYER_PID.search(command)
    if match is None:
        match = _STUDIO_PID.search(command)
    return int(match.group(1)) if match is not None else None


def _verified_association(
    record: GuestProcessRecord,
) -> ProcessAssociation | None:
    """Pair a guest PID with a stable host-side process snapshot."""
    identity = read_process_identity(record.pid)
    if identity is None:
        return None
    return ProcessAssociation(guest=record, host=identity)


def discover_session_processes(
    session: LaunchSession,
    *,
    timeout: float = DEFAULT_QUERY_TIMEOUT,
) -> SessionProcessSnapshot:
    """Discover the exact Roblox root and CrashHandlers for one launch session.

    The guest root PID must equal the Rosemary host PID, and its host
    start_time must match the launch session's previously verified lifetime.
    CrashHandlers are associated only through their explicit root-PID flags.
    """
    if session.process.poll() is not None:
        raise RosemaryProcessError("The Rosemary launch process has exited.")

    if session.start_time is None:
        raise RosemaryProcessError(
            "The Rosemary launch session has no verified process start time."
        )

    root_before = read_process_identity(session.process.pid)
    if root_before is None or root_before.start_time != session.start_time:
        raise RosemaryProcessError(
            "The Rosemary root process no longer matches the launch session."
        )

    if session.launch_environment is None:
        raise RosemaryProcessError(
            "This launch session has no captured Rosemary environment."
        )

    try:
        executable = bundle_executable(session.bundle_path)
    except (OSError, ValueError) as error:
        raise RosemaryProcessError(
            f"Could not identify the Roblox bundle executable: {error}"
        ) from error

    expected_guest_executable = guest_path(
        executable,
        session.launch_environment,
    )

    processes = query_process_table(session, timeout=timeout)

    root_records = tuple(
        record
        for record in processes
        if record.pid == session.process.pid
        and _matches_executable(record.command, expected_guest_executable)
    )

    if len(root_records) != 1:
        raise RosemaryProcessError(
            "Rosemary's process table did not contain exactly one matching "
            "Roblox root process for this launch session."
        )

    root_association = _verified_association(root_records[0])
    if (
        root_association is None
        or root_association.host.start_time != session.start_time
    ):
        raise RosemaryProcessError(
            "The Roblox root process could not be verified against its "
            "original Linux process lifetime."
        )

    crash_handlers: list[ProcessAssociation] = []

    for record in processes:
        if record.pid == root_records[0].pid:
            continue
        if not _CRASH_HANDLER_NAME.search(record.command):
            continue
        if _referenced_root_pid(record.command) != root_records[0].pid:
            continue

        association = _verified_association(record)
        if association is not None:
            crash_handlers.append(association)

    # Recheck the root after discovery to catch exit or PID reuse during the query.
    root_after = read_process_identity(session.process.pid)
    if root_after is None or root_after.start_time != session.start_time:
        raise RosemaryProcessError(
            "The Roblox root process exited or changed identity during discovery."
        )

    return SessionProcessSnapshot(
        root=ProcessAssociation(root_records[0], root_after),
        crash_handlers=tuple(crash_handlers),
        processes=processes,
    )
