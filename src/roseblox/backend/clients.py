"""Programs other than Rosemary that can run Roblox: Sober for Player and Vinegar for Studio.

Both are Flatpaks the user installs; Roseblox never installs or updates them. The process Roseblox starts is
Flatpak's sandbox wrapper (``bwrap``). It lives exactly as long as the app, so playtime, hooks and integrations
follow it, but it ignores what happens to it: signals go to the app's own processes inside the sandbox.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from . import game_overlay, gamemode, mangohud
from .measure import process_tree
from .rosemary import LaunchSession, _open_launch_log, default_log_directory, read_process_snapshot

ROSEMARY = "rosemary"
WRAPPER = "bwrap"
MANGOHUD_EXTENSION = "org.freedesktop.Platform.VulkanLayer.MangoHud"
NO_MANGOHUD = (
    f"MangoHud for Flatpak ({MANGOHUD_EXTENSION}) is not installed, so nothing is shown inside the game."
)


class ClientError(RuntimeError):
    """Raised when another client cannot be started or stopped."""


@dataclass(frozen=True)
class FlatpakClient:
    key: str
    name: str
    app_type: str
    app_id: str
    # Where the app keeps Roblox's own logs, below ~/.var/app/<app_id>.
    roblox_logs: str | None = None


CLIENTS = {
    client.key: client
    for client in (
        FlatpakClient("sober", "Sober", "player", "org.vinegarhq.Sober", "data/sober/appData/logs"),
        FlatpakClient("vinegar", "Vinegar", "studio", "org.vinegarhq.Vinegar"),
    )
}


def client_for(app_type: str, key: str) -> FlatpakClient | None:
    """The client ``key`` of ``app_type``, or None for Rosemary and for a name this version does not know."""
    client = CLIENTS.get(key)
    return client if client is not None and client.app_type == app_type else None


def clients_of(app_type: str) -> list[FlatpakClient]:
    return [client for client in CLIENTS.values() if client.app_type == app_type]


def session_key(client: FlatpakClient) -> str:
    """Stands in for an installation ID, because these clients manage Roblox themselves."""
    return f"client-{client.key}"


def _flatpak_roots(env: Mapping[str, str]) -> tuple[Path, Path]:
    home = Path(env.get("HOME") or Path.home())
    data = Path(env.get("XDG_DATA_HOME") or home / ".local" / "share")
    return data / "flatpak", Path("/var/lib/flatpak")


def installed(client: FlatpakClient, env: Mapping[str, str] | None = None, roots=None) -> bool:
    env = os.environ if env is None else env
    return any((root / "app" / client.app_id / "current").exists() for root in roots or _flatpak_roots(env))


def mangohud_installed(env: Mapping[str, str] | None = None, roots=None) -> bool:
    env = os.environ if env is None else env
    return any((root / "runtime" / MANGOHUD_EXTENSION).is_dir() for root in roots or _flatpak_roots(env))


def _sandbox_path(path: Path, env: Mapping[str, str]) -> str:
    """How Flatpak names a host path: it only accepts the runtime directory as ``xdg-run``."""
    runtime = env.get("XDG_RUNTIME_DIR")
    if runtime:
        try:
            return f"xdg-run/{path.relative_to(runtime)}"
        except ValueError:
            pass
    return str(path)


def launch_client(
    client: FlatpakClient,
    uri: str | None = None,
    *,
    show_mangohud: bool = False,
    in_game_banner: bool = False,
    use_gamemode: bool = False,
    log_directory: Path | None = None,
) -> LaunchSession:
    """Start ``client`` in its own session, with its output in the same log a Rosemary launch would use."""
    if not installed(client):
        raise ClientError(f"{client.name} is not installed. Install {client.app_id} from Flathub.")
    flatpak = shutil.which("flatpak")
    if flatpak is None:
        raise ClientError(f"Flatpak is required to launch {client.name}.")

    environment = os.environ.copy()
    options: list[str] = []
    overlay = problem = None
    if show_mangohud or in_game_banner:
        if not mangohud_installed():
            problem = NO_MANGOHUD
        else:
            changes = {mangohud.ENABLE_VARIABLE: "1"} if show_mangohud else {}
            if in_game_banner and client.app_type == "player":
                overlay, added, problem = game_overlay.prepare_launch(
                    {**environment, **changes}, client.key, layer_installed=lambda _env: True
                )
                changes.update(added)
                if overlay is not None:
                    options.append(f"--filesystem={_sandbox_path(overlay.path.parent, environment)}:ro")
            options.extend(f"--env={name}={value}" for name, value in changes.items())

    arguments = [flatpak, "run", *options, client.app_id]
    if uri:
        arguments.append(uri)
    try:
        log_path, stream = _open_launch_log(log_directory or default_log_directory(), client.app_type)
    except OSError as error:
        if overlay is not None:
            overlay.remove()
        raise ClientError(f"Could not create the {client.name} log file: {error}") from error
    with stream:
        try:
            process = subprocess.Popen(
                arguments,
                stdin=subprocess.DEVNULL,
                stdout=stream,
                stderr=subprocess.STDOUT,
                env=environment,
                start_new_session=True,
            )
        except OSError as error:
            if overlay is not None:
                overlay.remove()
            raise ClientError(f"Could not start {client.name}: {error}") from error

    gamemode_error = None
    if use_gamemode:
        try:
            gamemode.register(process.pid)
        except gamemode.GameModeError as error:
            gamemode_error = str(error)
    logs = Path.home() / ".var" / "app" / client.app_id / client.roblox_logs if client.roblox_logs else None
    return LaunchSession(
        process=process,
        rosemary_path=flatpak,
        bundle_path=client.app_id,
        log_path=log_path,
        gamemode_error=gamemode_error,
        roblox_log_directory=logs,
        game_overlay=overlay,
        game_overlay_problem=problem,
        client=client.key,
    )


def wait_for_client(
    session: LaunchSession, timeout: float = 15.0, *, snapshot=read_process_snapshot, sleep=time.sleep
) -> None:
    """Wait until Flatpak has turned into the sandbox; it does so in place, so the process stays the same."""
    name = CLIENTS[session.client].name
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = session.process.poll()
        if status is not None:
            details = session.output_text()[-1000:]
            raise ClientError(details or f"{name} closed right away (status {status}). It may already be open.")
        current = snapshot(session.process.pid)
        if current is not None and Path(current.executable).name == WRAPPER:
            session.start_time = current.start_time
            return
        sleep(0.1)
    raise ClientError(f"{name} did not start in time.")


def game_processes(pid: int, *, tree=process_tree, snapshot=read_process_snapshot) -> list[int]:
    """The processes to signal for a launch: ``pid`` itself, or for a sandbox the programs running in it."""
    current = snapshot(pid)
    if current is None or Path(current.executable).name != WRAPPER:
        return [pid]
    members = []
    for member in tree(pid):
        details = snapshot(member)
        if details is not None and Path(details.executable).name != WRAPPER:
            members.append(member)
    return members


def signal_game(pid: int, sig: int, *, processes=game_processes, kill=os.kill) -> None:
    """``os.kill`` that reaches the game of a sandboxed client. The caller has verified ``pid``."""
    members = processes(pid)
    reached = False
    for member in members:
        try:
            kill(member, sig)
            reached = True
        except ProcessLookupError:
            continue
    if not reached:
        raise ProcessLookupError(pid)


def stop_client(session: LaunchSession, timeout: float = 5.0) -> None:
    """Ask the client to close, and end it if it does not. Only this launch's own processes are signaled."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if session.process.poll() is not None:
            return
        current = read_process_snapshot(session.process.pid)
        if current is None or current.start_time != session.start_time:
            raise ClientError("The process no longer matches this launch; it was not signaled.")
        try:
            signal_game(session.process.pid, sig)
        except ProcessLookupError:
            pass
        try:
            session.process.wait(timeout=timeout)
            return
        except subprocess.TimeoutExpired:
            continue
    raise ClientError(f"{CLIENTS[session.client].name} did not close.")
