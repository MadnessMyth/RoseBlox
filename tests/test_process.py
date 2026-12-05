import tempfile
import unittest
from pathlib import Path

from roseblox.backend.process import (
    ProcessIdentity,
    process_tree_identities,
    read_process_identity,
    process_session_identities,
    verify_process_identity,
)


class FakeProc:
    def __init__(self, root: Path):
        self.root = root
        self.executable = root / "fake-roblox"
        self.executable.write_text("fake executable")

    def process(
        self,
        pid: int,
        parent: int,
        start_time: int,
        arguments: tuple[str, ...] = ("RobloxPlayer",),
        comm: str = "Roblox Player",
        process_group: int | None = None,
        session: int | None = None,
    ) -> None:
        directory = self.root / str(pid)
        directory.mkdir(exist_ok=True)

        # /proc/<pid>/stat fields after the parenthesized comm:
        # state, ppid, fields 5-21, starttime (field 22).
        fields = [
            "S",
            str(parent),
            str(process_group if process_group is not None else pid),
            str(session if session is not None else pid),
        ] + ["0"] * 15 + [str(start_time)]
        (directory / "stat").write_text(
            f"{pid} ({comm}) {' '.join(fields)}\n"
        )

        (directory / "cmdline").write_bytes(
            b"\0".join(argument.encode() for argument in arguments) + b"\0"
        )
        executable_link = directory / "exe"
        if executable_link.is_symlink() or executable_link.exists():
            executable_link.unlink()
        executable_link.symlink_to(self.executable)


class ProcessIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.proc = FakeProc(Path(self.temporary.name))

    def tearDown(self):
        self.temporary.cleanup()

    def test_reads_process_identity(self):
        self.proc.process(
            100,
            1,
            12345,
            ("RobloxPlayer", "--test", "value"),
            comm="Roblox Player) with parentheses",
        )

        identity = read_process_identity(100, self.proc.root)

        self.assertEqual(
            ProcessIdentity(
                pid=100,
                parent_pid=1,
                process_group_id=100,
                session_id=100,
                start_time=12345,
                executable=str(self.proc.executable),
                arguments=("RobloxPlayer", "--test", "value"),
            ),
            identity,
        )

    def test_missing_and_invalid_processes_return_none(self):
        self.assertIsNone(read_process_identity(999, self.proc.root))
        self.assertIsNone(read_process_identity(0, self.proc.root))
        self.assertIsNone(read_process_identity(-1, self.proc.root))

        directory = self.proc.root / "200"
        directory.mkdir()
        (directory / "stat").write_text("invalid stat")

        self.assertIsNone(read_process_identity(200, self.proc.root))

    def test_verification_rejects_pid_reuse(self):
        self.proc.process(100, 1, 12345)
        original = read_process_identity(100, self.proc.root)
        self.assertIsNotNone(original)

        self.proc.process(100, 1, 67890, ("DifferentProcess",))

        self.assertIsNone(verify_process_identity(original, self.proc.root))

    def test_verification_allows_same_process_state_changes(self):
        self.proc.process(100, 1, 12345, ("Original",))
        original = read_process_identity(100, self.proc.root)
        self.assertIsNotNone(original)

        # An exec can change executable and arguments without changing
        # the identity of the underlying PID lifetime.
        self.proc.process(100, 1, 12345, ("Replacement",))

        current = verify_process_identity(original, self.proc.root)

        self.assertIsNotNone(current)
        self.assertEqual(12345, current.start_time)
        self.assertEqual(("Replacement",), current.arguments)

    def test_process_tree_returns_only_descendants(self):
        self.proc.process(100, 1, 1000)
        self.proc.process(101, 100, 1001)
        self.proc.process(102, 101, 1002)
        self.proc.process(200, 1, 2000)
        self.proc.process(201, 200, 2001)

        root = read_process_identity(100, self.proc.root)
        self.assertIsNotNone(root)

        tree = process_tree_identities(root, self.proc.root)

        self.assertEqual({100, 101, 102}, {item.pid for item in tree})
        self.assertEqual(
            {1000, 1001, 1002},
            {item.start_time for item in tree},
        )

    def test_process_tree_rejects_reused_root_pid(self):
        self.proc.process(100, 1, 1000)
        original = read_process_identity(100, self.proc.root)
        self.assertIsNotNone(original)

        self.proc.process(100, 1, 2000)

        self.assertEqual((), process_tree_identities(original, self.proc.root))

    def test_process_tree_ignores_disappearing_or_reparented_children(self):
        self.proc.process(100, 1, 1000)
        self.proc.process(101, 200, 1001)

        root = read_process_identity(100, self.proc.root)
        self.assertIsNotNone(root)

        tree = process_tree_identities(root, self.proc.root)

        self.assertEqual({100}, {item.pid for item in tree})


    def test_process_session_finds_reparented_processes(self):
        self.proc.process(100, 1, 1000)
        self.proc.process(101, 100, 1001, session=100, process_group=100)
        self.proc.process(102, 101, 1002, session=100, process_group=100)

        # Reparented and in a different process group, but same session.
        self.proc.process(103, 1, 1003, session=100, process_group=103)

        # Unrelated process in a different session.
        self.proc.process(200, 1, 2000, session=200)

        root = read_process_identity(100, self.proc.root)
        self.assertIsNotNone(root)

        members = process_session_identities(root, self.proc.root)

        self.assertEqual(
            {100, 101, 102, 103},
            {item.pid for item in members},
        )
        self.assertEqual({100}, {item.session_id for item in members})

    def test_process_session_rejects_reused_root_pid(self):
        self.proc.process(100, 1, 1000)
        original = read_process_identity(100, self.proc.root)
        self.assertIsNotNone(original)

        self.proc.process(100, 1, 2000)

        self.assertEqual(
            (),
            process_session_identities(original, self.proc.root),
        )


if __name__ == "__main__":
    unittest.main()

