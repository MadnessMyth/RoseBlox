"""Linux process identity and process-tree discovery using procfs."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

MAX_PROCESSES = 4096


@dataclass(frozen=True, slots=True)
class ProcessIdentity:
    """Identity and observable snapshot of one Linux process.

    PID plus start_time identifies a process lifetime. The other fields
    describe its current observable state and may change after exec or reparenting.
    """

    pid: int
    parent_pid: int
    process_group_id: int
    session_id: int
    start_time: int
    executable: str
    arguments: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _ProcStat:
    parent_pid: int
    process_group_id: int
    session_id: int
    start_time: int
    state: str


def _read_stat(path: Path) -> _ProcStat | None:
    """Read the relevant fields from procfs stat, handling ')' in comm."""
    try:
        contents = path.read_text(encoding="ascii")
    except (OSError, UnicodeError):
        return None

    closing = contents.rfind(")")
    if closing < 0:
        return None

    fields = contents[closing + 2 :].split()

    # fields[0] is stat field 3 (state).
    # fields[1] is stat field 4 (parent PID).
    # fields[19] is stat field 22 (start time).
    if len(fields) <= 19:
        return None

    try:
        parent_pid = int(fields[1])
        process_group_id = int(fields[2])
        session_id = int(fields[3])
        start_time = int(fields[19])
    except ValueError:
        return None

    state = fields[0]
    if state in {"Z", "X"}:
        return None

    return _ProcStat(
        parent_pid, process_group_id, session_id, start_time, state
    )


def read_process_identity(
    pid: int,
    proc: Path = Path("/proc"),
) -> ProcessIdentity | None:
    """Read a process snapshot, rejecting processes that exit or change PID identity.

    The stat file is read before and after cmdline/exe. Matching start times
    ensure that data from a recycled PID is not combined into one snapshot.
    """
    if pid <= 0:
        return None

    process_dir = proc / str(pid)
    before = _read_stat(process_dir / "stat")
    if before is None:
        return None

    try:
        raw_arguments = (process_dir / "cmdline").read_bytes()
        arguments = tuple(
            os.fsdecode(argument)
            for argument in raw_arguments.split(b"\0")
            if argument
        )
        executable = os.readlink(process_dir / "exe")
    except OSError:
        return None

    after = _read_stat(process_dir / "stat")
    if after is None or before.start_time != after.start_time:
        return None

    return ProcessIdentity(
        pid=pid,
        parent_pid=after.parent_pid,
        process_group_id=after.process_group_id,
        session_id=after.session_id,
        start_time=after.start_time,
        executable=executable,
        arguments=arguments,
    )


def verify_process_identity(
    identity: ProcessIdentity,
    proc: Path = Path("/proc"),
) -> ProcessIdentity | None:
    """Return a fresh snapshot only if the original PID lifetime still exists.

    Executable, arguments and parent PID are allowed to change. PID and
    kernel start time must still identify the same process.
    """
    current = read_process_identity(identity.pid, proc)
    if current is None or current.start_time != identity.start_time:
        return None
    return current


def process_tree_identities(
    root: ProcessIdentity,
    proc: Path = Path("/proc"),
) -> tuple[ProcessIdentity, ...]:
    """Return verified identities for root and its discoverable descendants.

    This is a best-effort procfs snapshot, not an atomic view of the process
    tree. Processes may exit or be reparented during discovery. Verify an
    identity again immediately before performing an operation on that process.
    """
    current_root = verify_process_identity(root, proc)
    if current_root is None:
        return ()

    children: dict[int, list[int]] = {}

    try:
        entries = tuple(proc.iterdir())
    except OSError:
        return ()

    for entry in entries:
        if not entry.name.isdigit():
            continue

        stat = _read_stat(entry / "stat")
        if stat is not None:
            children.setdefault(stat.parent_pid, []).append(int(entry.name))

    for child_pids in children.values():
        child_pids.sort()

    found = [current_root]
    pending = [root.pid]
    seen = {root.pid}

    while pending and len(found) < MAX_PROCESSES:
        parent_pid = pending.pop()
        for child_pid in children.get(parent_pid, ()):
            if child_pid in seen:
                continue
            seen.add(child_pid)

            child = read_process_identity(child_pid, proc)
            if child is None or child.parent_pid != parent_pid:
                continue

            found.append(child)
            pending.append(child_pid)

            if len(found) >= MAX_PROCESSES:
                break

    if verify_process_identity(root, proc) is None:
        return ()

    return tuple(found)



def process_session_identities(
    root: ProcessIdentity,
    proc: Path = Path("/proc"),
) -> tuple[ProcessIdentity, ...]:
    """Return verified processes belonging to the root's original session.

    Session membership survives ordinary reparenting, unlike parent-child
    ancestry. Processes that create a new session are intentionally excluded.

    This is a best-effort procfs snapshot, not an atomic view. Verify an
    identity again immediately before performing an operation on that process.
    """
    current_root = verify_process_identity(root, proc)
    if current_root is None or current_root.session_id != root.session_id:
        return ()

    try:
        entries = tuple(proc.iterdir())
    except OSError:
        return ()

    found = []
    for entry in entries:
        if not entry.name.isdigit():
            continue

        stat = _read_stat(entry / "stat")
        if stat is None or stat.session_id != root.session_id:
            continue

        identity = read_process_identity(int(entry.name), proc)
        if identity is None or identity.session_id != root.session_id:
            continue

        found.append(identity)

    if verify_process_identity(root, proc) is None:
        return ()

    found.sort(key=lambda identity: identity.pid)
    return tuple(found)
