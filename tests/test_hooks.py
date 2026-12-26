import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from roseblox import hooks_service  # noqa: E402
from roseblox.backend.hooks import EXIT, LAUNCH, AppHooks, run_hook  # noqa: E402
from roseblox.backend.rosemary import read_process_snapshot  # noqa: E402
from roseblox.backend.setup import SetupSettingsError, SetupStore  # noqa: E402
from roseblox.hooks_service import HookRunner, hooks_arguments, main  # noqa: E402

SOURCE = Path(__file__).resolve().parents[1] / "src"


class HookSettingsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.store = SetupStore(Path(self.temporary.name) / "setup.json")

    def test_hooks_are_off_until_turned_on_with_a_command(self):
        self.assertEqual(AppHooks(), self.store.load().app_hooks("player"))
        self.assertFalse(AppHooks(False, "a", "b").active)
        self.assertFalse(AppHooks(True, " ", "").active)
        self.assertTrue(AppHooks(True, "", "b").active)

    def test_hooks_are_saved_separately_per_application(self):
        self.store.save_multiple_players(True)
        self.store.save_hooks("player", AppHooks(True, " notify-send hi ", ""))
        self.store.save_hooks("studio", AppHooks(False, "", "echo bye"))
        state = SetupStore(self.store.path).load()
        self.assertEqual(AppHooks(True, "notify-send hi", ""), state.app_hooks("player"))
        self.assertEqual(AppHooks(False, "", "echo bye"), state.app_hooks("studio"))
        self.assertTrue(state.multiple_players)

    def test_bad_values_are_refused_and_leave_the_file_alone(self):
        with self.assertRaises(ValueError):
            self.store.save_hooks("roblox", AppHooks())
        with self.assertRaises(ValueError):
            self.store.save_hooks("player", AppHooks(True, "a\0b"))
        for hooks in ([], {"phone": {}}, {"player": "ls"}, {"player": {"enabled": 1}}, {"player": {"on_exit": ["ls"]}}):
            with self.subTest(hooks=hooks):
                text = json.dumps({"version": 1, "hooks": hooks})
                self.store.path.write_text(text, encoding="utf-8")
                with self.assertRaises(SetupSettingsError):
                    self.store.load()
                self.assertEqual(text, self.store.path.read_text(encoding="utf-8"))


class HookRunnerTests(unittest.TestCase):
    def setUp(self):
        log = patch.object(hooks_service, "_log")
        self.log = log.start()
        self.addCleanup(log.stop)
        self.events = []

    def _runner(self, hooks, alive_checks, *, start_time=777, status=0, error=None):
        checks = iter(alive_checks)

        def run(command, app_type, event, pid):
            self.events.append((event, command, app_type, pid))
            if error is not None:
                raise error
            return SimpleNamespace(poll=lambda: status, wait=lambda: status, returncode=status)

        return HookRunner(
            "studio", 4242, start_time, hooks, run=run, sleep=lambda _seconds: self.events.append("sleep"),
            process_snapshot=lambda _pid: SimpleNamespace(start_time=777) if next(checks, False) else None,
        )

    def test_launch_runs_first_and_exit_only_once_roblox_is_gone(self):
        self._runner(AppHooks(True, "up", "down"), [True, True]).run()
        self.assertEqual(
            [(LAUNCH, "up", "studio", 4242), "sleep", "sleep", (EXIT, "down", "studio", 4242)], self.events
        )

    def test_an_empty_command_is_skipped(self):
        self._runner(AppHooks(True, "", "down"), [True]).run()
        self.assertEqual(["sleep", (EXIT, "down", "studio", 4242)], self.events)
        self.events.clear()
        self._runner(AppHooks(True, "up", " "), [True]).run()
        self.assertEqual([(LAUNCH, "up", "studio", 4242), "sleep"], self.events)

    def test_hooks_that_are_off_do_nothing(self):
        self._runner(AppHooks(False, "up", "down"), [True]).run()
        self.assertEqual([], self.events)

    def test_a_reused_process_id_counts_as_an_exit(self):
        self._runner(AppHooks(True, "up", "down"), [True] * 5, start_time=1).run()
        self.assertEqual([LAUNCH, EXIT], [event[0] for event in self.events])

    def test_a_failing_launch_hook_does_not_stop_the_exit_hook(self):
        self._runner(AppHooks(True, "up", "down"), [True], error=OSError("no shell")).run()
        self.assertEqual([LAUNCH, "sleep", EXIT], [e if isinstance(e, str) else e[0] for e in self.events])
        self.log.reset_mock()
        self._runner(AppHooks(True, "up --token=secret", "down"), [True], status=3).run()
        messages = [call.args[0] for call in self.log.call_args_list]
        self.assertIn("the studio launch hook failed with status 3", messages)
        self.assertIn("the studio exit hook failed with status 3", messages)
        self.assertNotIn("secret", " ".join(messages))


class CommandTests(unittest.TestCase):
    def test_a_hook_runs_in_the_shell_from_home_and_knows_what_happened(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {"HOME": home}):
            process = run_hook(
                'echo "$ROSEBLOX_APP $ROSEBLOX_EVENT $ROSEBLOX_PID" | tr a-z A-Z > ~/out; pwd >> out', "player", LAUNCH, 7
            )
            self.assertEqual(0, process.wait(timeout=10))
            self.assertEqual(["PLAYER LAUNCH 7", os.path.realpath(home)], (Path(home) / "out").read_text().split("\n")[:2])

    def test_command_line(self):
        with patch.object(hooks_service, "HookRunner") as runner, patch.object(hooks_service, "SetupStore") as store:
            runner.return_value.run.return_value = 0
            store.return_value.load.return_value.app_hooks.return_value = AppHooks(True, "up")
            self.assertEqual(0, main(["roseblox", "--hooks", "player", "1", "2"]))
            runner.assert_called_once_with("player", 1, 2, AppHooks(True, "up"))
            store.return_value.load.side_effect = SetupSettingsError("broken")
            with patch("sys.stderr"):
                self.assertEqual(1, main(["roseblox", "--hooks", "player", "1", "2"]))
                self.assertEqual(2, main(["roseblox", "--hooks", "roblox", "1", "2"]))
                self.assertEqual(2, main(["roseblox", "--hooks", "player", "x", "2"]))
                self.assertEqual(2, main(["roseblox", "--hooks", "player", "1"]))

    def test_hooks_arguments(self):
        with patch.object(hooks_service, "appimage_path", return_value=None):
            self.assertEqual(["-m", "roseblox", "--hooks", "player", "4", "7"], hooks_arguments("player", 4, 7)[1:])
        with patch.object(hooks_service, "appimage_path", return_value="/apps/Roseblox.AppImage"):
            self.assertEqual(["/apps/Roseblox.AppImage", "--hooks", "studio", "5", "6"], hooks_arguments("studio", 5, 6))

    def test_the_background_process_follows_a_real_process_without_loading_gtk(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            SetupStore(home / "config" / "roseblox" / "setup.json").save_hooks(
                "player", AppHooks(True, "echo launch >> events", "echo exit >> events")
            )
            environment = {**os.environ, "HOME": directory, "XDG_CONFIG_HOME": str(home / "config"),
                           "PYTHONPATH": str(SOURCE)}
            roblox = subprocess.Popen(["sleep", "60"])
            self.addCleanup(roblox.kill)
            start_time = read_process_snapshot(roblox.pid).start_time
            code = (
                "import sys; from roseblox.__main__ import main; status = main(); "
                "assert 'gi.repository.Gtk' not in sys.modules; sys.exit(status)"
            )
            runner = subprocess.Popen(
                [sys.executable, "-c", code, "--hooks", "player", str(roblox.pid), str(start_time)],
                env=environment, stderr=subprocess.DEVNULL,
            )
            self.addCleanup(runner.kill)
            events = home / "events"
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and not (events.exists() and events.read_text()):
                time.sleep(0.05)
            self.assertEqual("launch\n", events.read_text())
            self.assertIsNone(runner.poll())
            roblox.kill()
            roblox.wait()
            self.assertEqual(0, runner.wait(timeout=15))
            self.assertEqual("launch\nexit\n", events.read_text())


if __name__ == "__main__":
    unittest.main()
