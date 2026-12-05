from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from roseblox.backend.process import ProcessIdentity
from roseblox.backend.rosemary import LaunchSession
from roseblox.backend.rosemary_processes import (
    GuestProcessRecord,
    RosemaryProcessError,
    discover_session_processes,
    parse_process_table,
    query_process_table,
)


def make_session(pid=100, start_time=123):
    return LaunchSession(
        process=SimpleNamespace(pid=pid, poll=lambda: None),
        rosemary_path="/usr/bin/rosemary",
        bundle_path="/tmp/RobloxPlayer.app",
        start_time=start_time,
        launch_environment={"HOME": "/home/test"},
    )


def make_identity(pid, start_time):
    return ProcessIdentity(
        pid=pid,
        parent_pid=1,
        process_group_id=pid,
        session_id=pid,
        start_time=start_time,
        executable="/usr/bin/rosemary",
        arguments=("/usr/bin/rosemary",),
    )


def test_parse_process_table_preserves_full_command():
    output = """\
  PID  PPID STAT COMMAND
  100     1 Ss   /Volumes/Host/RobloxPlayer --some-argument value
  101     1 S    /Volumes/Host/RobloxCrashHandler --annotation=PID=100
"""
    records = parse_process_table(output)

    assert len(records) == 2
    assert records[0] == GuestProcessRecord(
        100, 1, "Ss", "/Volumes/Host/RobloxPlayer --some-argument value"
    )
    assert records[1].command.endswith("--annotation=PID=100")


def test_parse_process_table_excludes_zombies_and_dead_processes():
    output = """\
PID PPID STAT COMMAND
100 1 Ss /RobloxPlayer
101 1 Z  /RobloxCrashHandler <defunct>
102 1 X  /old-process
"""
    records = parse_process_table(output)

    assert [record.pid for record in records] == [100]


def test_parse_process_table_rejects_duplicate_pids():
    output = """\
PID PPID STAT COMMAND
100 1 Ss /RobloxPlayer
100 1 S  /RobloxCrashHandler
"""
    with pytest.raises(ValueError, match="Duplicate PID"):
        parse_process_table(output)


def test_parse_process_table_rejects_malformed_process_rows():
    with pytest.raises(ValueError, match="Malformed"):
        parse_process_table("PID PPID STAT COMMAND\n100 1 Ss")


def test_query_process_table_uses_session_environment():
    session = make_session()

    with patch(
        "roseblox.backend.rosemary_processes.subprocess.run"
    ) as run:
        run.return_value = SimpleNamespace(
            returncode=0,
            stdout="PID PPID STAT COMMAND\n100 1 Ss /RobloxPlayer\n",
            stderr="",
        )

        records = query_process_table(session)

    assert [record.pid for record in records] == [100]
    args, kwargs = run.call_args
    assert args[0] == [
        "/usr/bin/rosemary",
        "/bin/ps",
        "-ww",
        "-axo",
        "pid,ppid,stat,command",
    ]
    assert kwargs["env"] == {"HOME": "/home/test"}
    assert kwargs["timeout"] == 3.0


def test_query_process_table_rejects_missing_environment():
    session = make_session()
    session.launch_environment = None

    with pytest.raises(RosemaryProcessError, match="no captured"):
        query_process_table(session)


def test_discovery_associates_only_explicit_crash_handler_pid():
    session = make_session()

    records = (
        GuestProcessRecord(
            100, 1, "Ss", "/Volumes/Host/RobloxPlayer"
        ),
        GuestProcessRecord(
            101,
            1,
            "S",
            "/Volumes/Host/RobloxCrashHandler --annotation=PID=100",
        ),
        GuestProcessRecord(
            102,
            1,
            "S",
            "/Volumes/Host/RobloxCrashHandler --annotation=PID=999",
        ),
        GuestProcessRecord(
            103,
            1,
            "S",
            "/Volumes/Host/RobloxMenuBar",
        ),
    )

    def identity_for(pid):
        return {
            100: make_identity(100, 123),
            101: make_identity(101, 456),
            102: make_identity(102, 789),
            103: make_identity(103, 987),
        }.get(pid)

    with (
        patch(
            "roseblox.backend.rosemary_processes.bundle_executable",
            return_value=Path("/tmp/RobloxPlayer.app/Contents/MacOS/RobloxPlayer"),
        ),
        patch(
            "roseblox.backend.rosemary_processes.guest_path",
            return_value="/Volumes/Host/RobloxPlayer",
        ),
        patch(
            "roseblox.backend.rosemary_processes.query_process_table",
            return_value=records,
        ),
        patch(
            "roseblox.backend.rosemary_processes.read_process_identity",
            side_effect=identity_for,
        ),
    ):
        snapshot = discover_session_processes(session)

    assert snapshot.root.guest.pid == 100
    assert snapshot.root.host.start_time == 123
    assert [item.guest.pid for item in snapshot.crash_handlers] == [101]
    assert len(snapshot.processes) == 4


def test_discovery_rejects_root_pid_reuse():
    session = make_session(start_time=123)

    with patch(
        "roseblox.backend.rosemary_processes.read_process_identity",
        return_value=make_identity(100, 999),
    ):
        with pytest.raises(RosemaryProcessError, match="no longer matches"):
            discover_session_processes(session)


def test_discovery_requires_verified_session_start_time():
    session = make_session(start_time=None)

    with pytest.raises(RosemaryProcessError, match="no verified process start time"):
        discover_session_processes(session)
