import signal
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import MethodType, SimpleNamespace
from unittest.mock import Mock, patch

from roseblox.backend import clients
from roseblox.backend.clients import CLIENTS, ClientError
from roseblox.backend.microphone import is_roblox_stream
from roseblox.backend.rosemary import LaunchSession, ProcessSnapshot
from roseblox.backend.setup import SetupSettingsError, SetupStore
from roseblox.pages.manager_page import InstallationPage

SOBER = CLIENTS["sober"]


class ChoiceTests(unittest.TestCase):
    def test_the_choice_is_saved_per_application_and_defaults_to_rosemary(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SetupStore(Path(directory) / "setup.json")
            self.assertEqual("rosemary", store.load().client("player"))
            store.save_client("player", "sober")
            self.assertEqual(("sober", "rosemary"), tuple(map(store.load().client, ("player", "studio"))))
            with self.assertRaises(ValueError):
                store.save_client("other", "sober")
            store.path.write_text('{"version": 1, "clients": {"player": 3}}')
            with self.assertRaises(SetupSettingsError):
                store.load()

    def test_a_client_only_belongs_to_its_application(self):
        self.assertIs(SOBER, clients.client_for("player", "sober"))
        for app_type, key in (("studio", "sober"), ("player", "rosemary"), ("player", "unknown")):
            self.assertIsNone(clients.client_for(app_type, key))

    def test_installed_looks_in_both_flatpak_installations(self):
        with tempfile.TemporaryDirectory() as directory:
            user, system = Path(directory) / "user", Path(directory) / "system"
            self.assertFalse(clients.installed(SOBER, roots=(user, system)))
            (system / "app" / SOBER.app_id / "current").mkdir(parents=True)
            self.assertTrue(clients.installed(SOBER, roots=(user, system)))

    def test_the_microphone_toggle_knows_sober(self):
        self.assertTrue(is_roblox_stream({"application.name": "Sober"}))
        self.assertFalse(is_roblox_stream({"application.name": "Discord"}))


class LaunchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        environment = {"HOME": str(self.root), "XDG_RUNTIME_DIR": str(self.root), "XDG_CONFIG_HOME": str(self.root)}
        for patcher in (
            patch.dict("os.environ", environment),
            patch.object(clients, "installed", return_value=True),
            patch.object(clients, "mangohud_installed", return_value=True),
            patch.object(clients.shutil, "which", return_value="/usr/bin/flatpak"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def launch(self, *arguments, **options):
        with patch.object(clients.subprocess, "Popen") as popen:
            popen.return_value = SimpleNamespace(pid=4242)
            session = clients.launch_client(SOBER, *arguments, log_directory=self.root / "logs", **options)
        return session, popen.call_args

    def test_a_link_is_passed_on_and_roblox_logs_are_found(self):
        session, call = self.launch("roblox://placeId=1")
        self.assertEqual(["/usr/bin/flatpak", "run", SOBER.app_id, "roblox://placeId=1"], call.args[0])
        self.assertTrue(call.kwargs["start_new_session"])
        self.assertEqual("sober", session.client)
        self.assertEqual(
            self.root / ".var/app/org.vinegarhq.Sober/data/sober/appData/logs", session.roblox_log_directory
        )
        self.assertEqual(self.root / "logs" / "player.log", session.log_path)

    def test_the_overlay_config_is_readable_in_the_sandbox(self):
        session, call = self.launch(show_mangohud=True, in_game_banner=True)
        command = call.args[0]
        self.assertIn("--filesystem=xdg-run/roseblox/overlay:ro", command)
        self.assertIn("--env=MANGOHUD=1", command)
        self.assertIn(f"--env=MANGOHUD_CONFIGFILE={session.game_overlay.path}", command)
        self.assertEqual(SOBER.app_id, command[-1])

    def test_missing_mangohud_only_turns_the_overlay_off(self):
        with patch.object(clients, "mangohud_installed", return_value=False):
            session, call = self.launch(show_mangohud=True, in_game_banner=True)
        self.assertEqual(["/usr/bin/flatpak", "run", SOBER.app_id], call.args[0])
        self.assertIsNone(session.game_overlay)
        self.assertEqual(clients.NO_MANGOHUD, session.game_overlay_problem)

    def test_a_client_that_is_not_installed_is_named(self):
        with patch.object(clients, "installed", return_value=False), self.assertRaisesRegex(
            ClientError, "Sober is not installed"
        ):
            clients.launch_client(SOBER)


def session(poll=None, output=""):
    process = SimpleNamespace(pid=10, poll=lambda: poll, wait=Mock())
    return LaunchSession(process, "flatpak", SOBER.app_id, start_time=5, stdout=output.encode(), client="sober")


class ProcessTests(unittest.TestCase):
    def test_waits_for_the_sandbox_and_keeps_its_start_time(self):
        launched = session()
        launched.start_time = None
        snapshots = iter([None, ProcessSnapshot("/usr/bin/flatpak", (), 7), ProcessSnapshot("/usr/bin/bwrap", (), 7)])
        clients.wait_for_client(launched, snapshot=lambda _pid: next(snapshots), sleep=lambda _seconds: None)
        self.assertEqual(7, launched.start_time)
        with self.assertRaisesRegex(ClientError, "may already be open"):
            clients.wait_for_client(session(poll=0))
        with self.assertRaisesRegex(ClientError, "no such app"):
            clients.wait_for_client(session(poll=1, output="no such app"))

    def test_signals_reach_the_game_and_never_the_sandbox_wrapper(self):
        executables = {10: "/usr/bin/bwrap", 11: "/usr/bin/bwrap", 12: "/app/bin/sober", 13: "/app/bin/sober"}

        def snapshot(pid):
            return ProcessSnapshot(executables[pid], (), 5) if pid in executables else None

        def members(pid):
            return clients.game_processes(pid, tree=lambda _pid: [10, 11, 12, 13, 14], snapshot=snapshot)

        self.assertEqual([12, 13], members(10))
        executables[10] = "/usr/bin/rosemary"
        self.assertEqual([10], members(10))

        kill = Mock(side_effect=[ProcessLookupError, None])
        clients.signal_game(10, signal.SIGSTOP, processes=lambda _pid: [12, 13], kill=kill)
        self.assertEqual([(12, signal.SIGSTOP), (13, signal.SIGSTOP)], [call.args for call in kill.call_args_list])
        with self.assertRaises(ProcessLookupError):
            clients.signal_game(10, signal.SIGCONT, processes=lambda _pid: [], kill=kill)

    def test_stop_escalates_and_refuses_a_recycled_pid(self):
        launched = session()
        launched.process.wait.side_effect = [subprocess.TimeoutExpired("x", 5), 0]
        with patch.object(clients, "signal_game") as signals, patch.object(
            clients, "read_process_snapshot", return_value=ProcessSnapshot("/usr/bin/bwrap", (), 5)
        ):
            clients.stop_client(launched)
        self.assertEqual([(10, signal.SIGTERM), (10, signal.SIGKILL)], [call.args for call in signals.call_args_list])
        with patch.object(clients, "signal_game") as signals, patch.object(
            clients, "read_process_snapshot", return_value=ProcessSnapshot("/usr/bin/other", (), 6)
        ), self.assertRaises(ClientError):
            clients.stop_client(launched)
        signals.assert_not_called()


class PageTests(unittest.TestCase):
    def page(self):
        page = SimpleNamespace(
            _sessions={}, _launching_ids=set(), _stopping_ids=set(), _refresh_all=Mock(), _show_error=Mock(),
            _stop_worker=Mock(), _client_worker=Mock(), _launch_ready=Mock(), _launch_failed=Mock(),
            window=SimpleNamespace(setup_state=None),
        )
        for name in ("_active", "request_client_toggle", "request_client_url", "_begin_client_launch"):
            setattr(page, name, MethodType(getattr(InstallationPage, name), page))
        return page

    def test_launch_stop_and_links_share_one_session(self):
        page = self.page()
        with patch(
            "roseblox.pages.manager_page.threading.Thread",
            side_effect=lambda target, args, daemon: SimpleNamespace(start=lambda: target(*args)),
        ):
            page.request_client_toggle(SOBER)
            page.request_client_toggle(SOBER)
            page._client_worker.assert_called_once_with(SOBER, None)
            page.request_client_url(SOBER, "roblox://placeId=1")
            page._show_error.assert_called_once()

            page._launching_ids.clear()
            running = page._sessions["client-sober"] = object()
            page.request_client_toggle(SOBER)
            page.request_client_toggle(SOBER)
        page._stop_worker.assert_called_once_with("client-sober", running)

    def test_the_session_goes_through_the_same_launch_steps_as_rosemary(self):
        page = self.page()
        launched, config = object(), SimpleNamespace(mangohud=True, gamemode=True)
        with patch("roseblox.pages.manager_page.LaunchConfigStore") as store, patch(
            "roseblox.pages.manager_page.launch_client", return_value=launched
        ) as launch, patch("roseblox.pages.manager_page.wait_for_client"), patch(
            "roseblox.pages.manager_page.GLib.idle_add"
        ) as idle:
            store.return_value.load.return_value = config
            InstallationPage._client_worker(page, SOBER, "roblox://placeId=1")
        launch.assert_called_once_with(
            SOBER, "roblox://placeId=1", show_mangohud=True, in_game_banner=True, use_gamemode=True
        )
        idle.assert_called_once_with(page._launch_ready, "client-sober", launched, "player", True)


if __name__ == "__main__":
    unittest.main()
