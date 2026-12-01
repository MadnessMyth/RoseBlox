"""Quadra VR bridge — reuse Quadra's VR artifacts instead of rebuilding them.

Quadra (https://github.com/QuadraHQ/Quadra, GPL-3.0-only) cross-compiles a
Mach-O dylib (``libQuadraVR.dylib``) from three C sources at build time, embeds
it in its binary via ``include_bytes!``, and writes it to
``~/.cache/quadra/vr/libQuadraVR.dylib`` on first use. It injects the dylib into
the Rosemary process through ``ROSEMARY_DYLD_INSERT_LIBRARIES`` so the dylib
runs *inside* the macOS guest and bridges OpenXR / SteamVR to Roblox.

This module does **not** rebuild, embed, or ship the dylib. It reads the
artifacts Quadra already produced and rebuilds the same environment block, so
RoseBlox can launch Roblox with VR when Quadra is installed alongside it. The
single source of truth for the dylib and the VR-capable Rosemary stays with
Quadra; RoseBlox is a read-only client. This keeps RoseBlox's license clean
(we read files Quadra wrote; we do not include Quadra's source) and avoids a
fragile Mach-O cross-compile in RoseBlox's build.

The logic mirrors ``src/backend/{vr.rs, steamvr.rs, paths.rs}`` from Quadra.
Field/function names track the Quadra source so the two stay comparable.

Typical use in the launch path::

    from roseblox.backend import quadra_vr

    env = quadra_vr.environment(quadra_vr.VrConfig(
        mode=prefs.while_playing.quadra_vr_mode,
        scale=prefs.while_playing.quadra_vr_scale,
        zink=prefs.while_playing.quadra_vr_zink,
        rosemary_binary=Path(rosemary_executable),
    ))
    if env:
        subprocess_env.update(env)
        for flag, value in quadra_vr.opengl_fastflags().items():
            fast_flags.setdefault(flag, value)
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

# --- constants ported from Quadra src/backend/vr.rs -----------------------------------------

#: Name of the dylib Quadra writes into its VR cache directory.
VR_LIBRARY_NAME = "libQuadraVR.dylib"

#: Byte marker a Rosemary binary must contain to honour DYLD insertion.
#: Quadra streams the binary and searches for this exact byte sequence.
INSERT_FORCE_MARKER = b"ROSEMARY_DYLD_INSERT_FORCE"

#: Chunk size used when streaming the Rosemary binary looking for the marker.
SCAN_CHUNK_SIZE = 8 << 20  # 8 MiB

#: OpenXR runtime manifest paths tried when no ``active_runtime.json`` points at
#: a runtime. These are the WiVRn / Monado manifests that ship without a
#: symlink-style active_runtime.json.
FALLBACK_RUNTIME_MANIFESTS = (
    "/usr/share/openxr/1/openxr_wivrn.json",
    "/usr/share/openxr/1/openxr_monado.json",
    "/usr/local/share/openxr/1/openxr_wivrn.json",
    "/usr/local/share/openxr/1/openxr_monado.json",
)

#: Relative location of the user's chosen OpenXR runtime manifest.
ACTIVE_RUNTIME_MANIFEST = "openxr/1/active_runtime.json"

#: System-wide OpenXR runtime manifest.
SYSTEM_ACTIVE_RUNTIME_MANIFEST = "/etc/openxr/1/active_runtime.json"

#: Default ``XDG_CONFIG_DIRS`` when the env var is unset.
DEFAULT_XDG_CONFIG_DIRS = "/etc/xdg"

#: Directories searched to resolve a bare runtime ``library_path`` to an existing
#: ``.so``. Mirrors Quadra's ``LIBRARY_DIRECTORIES`` (used in the Flatpak sandbox).
LIBRARY_DIRECTORIES = (
    "/app/lib",
    "/usr/lib",
    "/usr/lib64",
    "/usr/lib/x86_64-linux-gnu",
    "/usr/local/lib",
)

#: Directories scanned for the Mesa EGL vendor JSON when zink is enabled.
EGL_VENDOR_DIRECTORIES = (
    "/usr/share/glvnd/egl_vendor.d",
    "/etc/glvnd/egl_vendor.d",
)

#: FastFlags Quadra forces so Roblox uses the OpenGL renderer, which is what the
#: injected VR dylib hooks. Applied alongside the env block.
OPENGL_RENDERER_FLAGS = ("FFlagDebugGraphicsPreferOpenGL", "FFlagDebugGraphicsDisableMetal")

# --- constants ported from Quadra src/backend/steamvr.rs -------------------------------------

#: Candidate Steam install roots, relative to $HOME.
STEAM_ROOTS_IN_HOME = (
    ".local/share/Steam",
    ".steam/steam",
    ".steam/root",
    ".steam/debian-installation",
)

#: VDF file listing every Steam library folder.
STEAM_LIBRARY_LIST = "steamapps/libraryfolders.vdf"

#: OpenXR manifest shipped inside a SteamVR install, relative to a Steam library.
STEAM_RUNTIME_MANIFEST_IN_LIBRARY = "steamapps/common/SteamVR/steamxr_linux64.json"

#: Process name of the SteamVR server, scanned under /proc.
STEAMVR_SERVER_PROCESS = "vrserver"

#: Where to scan for running processes. A constant so tests can redirect it.
PROC_DIRECTORY = "/proc"

# --- Quadra identity --------------------------------------------------------------------------

QUADRA_FLATPAK_ID = "org.quadrahq.Quadra"
FLATPAK_INFO = "/.flatpak-info"


# --- XDG / Quadra path resolution (mirrors paths.rs) ------------------------------------------


def _home() -> Path:
    return Path(os.path.expanduser("~"))


def _xdg(env: str, fallback_subdir: str) -> Path:
    value = os.environ.get(env)
    if value:
        return Path(value)
    return _home() / fallback_subdir


def is_flatpak() -> bool:
    """True if running inside a Flatpak sandbox (paths.rs checks /.flatpak-info)."""
    return os.path.exists(FLATPAK_INFO) or bool(os.environ.get("QUADRA_PRETEND_FLATPAK"))


def _flatpak_base(appid: str = QUADRA_FLATPAK_ID) -> Path:
    # Inside Flatpak, glib's user data/config/cache dirs resolve under
    # ~/.var/app/<id>/{data,config,.cache}; Quadra's own data lives there.
    return _home() / ".var" / "app" / appid


def quadra_data_dir() -> Path:
    """Where Quadra stores ``roblox/``, ``prefix/``, ``modifications/``, etc.

    (paths.rs ``quadra_data_directory``.)
    """
    if is_flatpak():
        return _flatpak_base() / "data" / "quadra"
    return _xdg("XDG_DATA_HOME", ".local/share") / "quadra"


def quadra_cache_dir() -> Path:
    """Where Quadra stores ``downloads/``, ``vr/``, regions cache (paths.rs)."""
    if is_flatpak():
        return _flatpak_base() / ".cache" / "quadra"
    return _xdg("XDG_CACHE_HOME", ".cache") / "quadra"


def quadra_config_dir() -> Path:
    """Where Quadra stores ``server-history.json``, ``mod-guard.json`` (paths.rs)."""
    if is_flatpak():
        return _flatpak_base() / "config" / "quadra"
    return _xdg("XDG_CONFIG_HOME", ".config") / "quadra"


def quadra_rosemary_dir(version: str | None = None) -> Path:
    """``~/.local/share/quadra/rosemary[/version]`` — Quadra's installed Rosemary."""
    base = quadra_data_dir() / "rosemary"
    return base / version if version else base


def dylib_path() -> Path:
    """Path Quadra materializes ``libQuadraVR.dylib`` to (paths.rs ``vr_directory``)."""
    return quadra_cache_dir() / "vr" / VR_LIBRARY_NAME


def active_runtime_manifest_path() -> Path:
    """``~/.config/openxr/1/active_runtime.json`` — the user's chosen OpenXR runtime."""
    return _xdg("XDG_CONFIG_HOME", ".config") / "openxr" / "1" / "active_runtime.json"


# --- detection ---------------------------------------------------------------------------------


def installed() -> bool:
    """True if a Quadra data directory exists on disk."""
    return quadra_data_dir().is_dir()


def dylib_available() -> bool:
    """True if Quadra has written a non-empty ``libQuadraVR.dylib`` to its cache."""
    path = dylib_path()
    return path.is_file() and path.stat().st_size > 0


# --- Rosemary binary marker scan (vr.rs rosemary_supports_vr / contains_marker) ----------------


def _resolve_real_rosemary(binary: Path) -> Path:
    """Quadra also checks ``<binary>/../libexec/rosemary`` for a wrapper-script case."""
    try:
        canon = binary.resolve(strict=False)
    except OSError:
        canon = binary
    candidate = canon.parent.parent / "libexec" / "rosemary"
    return candidate if candidate.exists() else canon


def contains_marker(path: Path) -> bool:
    """Stream ``path`` in 8 MiB chunks and search for ``INSERT_FORCE_MARKER``.

    Handles markers that straddle chunk boundaries by keeping the tail of each
    chunk. Returns False on a missing file or read error.
    """
    marker = INSERT_FORCE_MARKER
    overlap = b""
    try:
        with open(path, "rb") as handle:
            while True:
                chunk = handle.read(SCAN_CHUNK_SIZE)
                if not chunk:
                    break
                if marker in overlap + chunk:
                    return True
                overlap = chunk[-(len(marker) - 1):] if len(chunk) >= len(marker) else overlap + chunk
    except OSError:
        return False
    return False


def rosemary_supports_vr(binary: Path) -> bool:
    """Verify a Rosemary binary was built with DYLD-insertion support."""
    real = _resolve_real_rosemary(binary)
    return real.is_file() and contains_marker(real)


# --- SteamVR detection (steamvr.rs) ------------------------------------------------------------


def _steam_library_paths(library_list: str) -> list[Path]:
    """Parse ``"path" "..."`` lines out of a ``libraryfolders.vdf`` file."""
    paths: list[Path] = []
    for line in library_list.splitlines():
        stripped = line.strip()
        if not stripped.startswith('"path"'):
            continue
        value = stripped[len('"path"'):].strip()
        if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
            inner = value[1:-1].replace("\\\\", "\\").replace('\\"', '"')
            paths.append(Path(inner))
    return paths


def steamvr_runtime_manifests() -> list[Path]:
    """Find SteamVR OpenXR manifests under every Steam library (steamvr.rs)."""
    home = _home()
    roots = [home / root for root in STEAM_ROOTS_IN_HOME]
    manifests: list[Path] = []
    for root in roots:
        try:
            text = (root / STEAM_LIBRARY_LIST).read_text(encoding="utf-8", errors="replace")
            listed = _steam_library_paths(text)
        except OSError:
            listed = []
        for library in [root, *listed]:
            manifest = library / STEAM_RUNTIME_MANIFEST_IN_LIBRARY
            if manifest.exists() and manifest not in manifests:
                manifests.append(manifest)
    return manifests


def steamvr_is_running() -> bool:
    """True if a ``vrserver`` process is alive (steamvr.rs scans ``/proc``)."""
    try:
        entries = list(Path(PROC_DIRECTORY).iterdir())
    except OSError:
        return False
    for entry in entries:
        try:
            name = (entry / "comm").read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if name == STEAMVR_SERVER_PROCESS:
            return True
    return False


# --- OpenXR runtime selection (vr.rs active_runtime / configured_runtime_manifests) ------------


def _configured_runtime_manifests() -> list[Path]:
    """Candidate OpenXR runtime manifests from XDG config + system + WiVRn/Monado."""
    candidates = [active_runtime_manifest_path()]
    xdg_config_dirs = os.environ.get("XDG_CONFIG_DIRS") or DEFAULT_XDG_CONFIG_DIRS
    for part in xdg_config_dirs.split(":"):
        part = part.strip()
        if part:
            candidates.append(Path(part) / ACTIVE_RUNTIME_MANIFEST)
    candidates.append(Path(SYSTEM_ACTIVE_RUNTIME_MANIFEST))
    candidates.extend(Path(p) for p in FALLBACK_RUNTIME_MANIFESTS)
    return candidates


def _resolve_runtime_library(library_path: str) -> Path | None:
    """Resolve a manifest ``library_path`` to an existing ``.so`` (vr.rs runtime_library)."""
    path = Path(library_path)
    if library_path.startswith("/"):
        return path if path.exists() else None
    # Bare filename — search the standard library directories (sandbox case).
    for directory in LIBRARY_DIRECTORIES:
        candidate = Path(directory) / library_path
        if candidate.exists():
            return candidate
    return None


def _usable_runtime(manifest: Path) -> bool:
    """Parse the manifest and confirm its library resolves (vr.rs usable_runtime)."""
    try:
        data = json.loads(manifest.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return False
    runtime = data.get("runtime") or {}
    library_path = runtime.get("library_path")
    if not library_path:
        return False
    return _resolve_runtime_library(library_path) is not None


def active_runtime() -> Path | None:
    """Pick the OpenXR runtime manifest in Quadra's priority order.

    Order: ``XR_RUNTIME_JSON`` env → running SteamVR → configured manifests
    (XDG active_runtime.json, system, WiVRn/Monado fallbacks) → installed
    SteamVR. The first candidate whose manifest parses and resolves to an
    existing ``.so`` wins. Returns None if nothing usable is found.
    """
    order: list[Path] = []
    env_manifest = os.environ.get("XR_RUNTIME_JSON")
    if env_manifest:
        order.append(Path(env_manifest))

    steam_manifests = steamvr_runtime_manifests()
    running = steamvr_is_running()
    if running:
        order.extend(steam_manifests)
    order.extend(_configured_runtime_manifests())
    if not running:
        order.extend(steam_manifests)

    for manifest in order:
        if manifest.exists() and _usable_runtime(manifest):
            return manifest
    return None


# --- Mesa EGL vendor for zink (vr.rs mesa_egl_vendor) -----------------------------------------


def mesa_egl_vendor() -> Path | None:
    """First EGL vendor JSON mentioning Mesa, sorted alphabetically (vr.rs)."""
    for directory in EGL_VENDOR_DIRECTORIES:
        if not Path(directory).is_dir():
            continue
        try:
            files = sorted(p for p in Path(directory).iterdir() if p.suffix == ".json")
        except OSError:
            continue
        for candidate in files:
            try:
                text = candidate.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if "mesa" in text:
                return candidate
    return None


# --- the subprocess env block (vr.rs VrSession::environment) ----------------------------------


@dataclass(frozen=True)
class VrConfig:
    """Knobs for the VR launch, mirroring Quadra's ``VrSession`` fields."""

    #: ``openxr`` mirrors the headset view to the desktop; ``openxr-headset``
    #: renders only to the headset (lower latency).
    mode: str = "openxr"

    #: Render scale percentage passed to the guest as ``QUADRA_VR_SCALE``.
    scale: int = 100

    #: Render OpenGL-over-Vulkan via zink (for GPUs whose Metal backend breaks
    #: the VR dylib's GL hooks).
    zink: bool = False

    #: If set, the binary is scanned for the insertion marker; if it lacks it,
    #: ``environment()`` returns ``{}`` so the launch falls back to non-VR.
    rosemary_binary: Path | None = None


def _guest_environment(config: VrConfig, runtime_manifest: Path | None) -> str:
    """Serialize the guest-side vars Rosemary's macOS env can't carry directly.

    Rosemary reads ``ROSEMARY_ENVIRON`` as newline-joined ``KEY=value`` lines
    inside the macOS guest, so the injected dylib can see Linux-side OpenXR
    paths. This is Quadra's bridge for vars that must reach the guest.
    """
    lines = [f"QUADRA_VR={config.mode}", f"QUADRA_VR_SCALE={config.scale}"]
    if runtime_manifest is not None:
        lines.append(f"QUADRA_XR_RUNTIME_JSON={runtime_manifest}")
    return "\n".join(lines)


def environment(config: VrConfig | None = None) -> dict[str, str]:
    """Build the Rosemary subprocess env block. Empty dict if VR is unavailable.

    Returns ``{}`` (and the caller should fall back to a non-VR launch) when the
    dylib Quadra wrote is missing — i.e. Quadra hasn't been launched with VR yet
    — or when ``config.rosemary_binary`` is set and that binary lacks the
    ``ROSEMARY_DYLD_INSERT_FORCE`` marker. Missing OpenXR runtime is *not* a
    hard blocker here: the block is still returned and the dylib does its own
    runtime discovery; see :func:`status` for a UI-facing readiness check.
    """
    config = config or VrConfig()
    library = dylib_path()
    if not library.is_file() or library.stat().st_size == 0:
        return {}
    if config.rosemary_binary is not None and not rosemary_supports_vr(Path(config.rosemary_binary)):
        return {}

    runtime_manifest = active_runtime()
    env: dict[str, str] = {
        "ROSEMARY_DYLD_INSERT_LIBRARIES": str(library),
        "ROSEMARY_DYLD_INSERT_FORCE": "1",
        "ROSEMARY_ENVIRON": _guest_environment(config, runtime_manifest),
        "SDL_VIDEO_FORCE_EGL": "1",
    }
    if config.zink:
        vendor = mesa_egl_vendor()
        if vendor is not None:
            env["MESA_LOADER_DRIVER_OVERRIDE"] = "zink"
            env["__EGL_VENDOR_LIBRARY_FILENAMES"] = str(vendor)
    return env


def opengl_fastflags() -> dict[str, bool]:
    """The FastFlags Quadra sets to force the OpenGL renderer (so VR hooks land)."""
    return {flag: True for flag in OPENGL_RENDERER_FLAGS}


# --- diagnostics for the UI --------------------------------------------------------------------


def status(rosemary_binary: Path | None = None) -> dict:
    """A diagnostic snapshot the UI can show when VR won't engage.

    ``blockers`` are reasons the launch path will return ``{}`` and fall back to
    non-VR; ``warnings`` are reasons VR may not engage even though the block is
    returned. ``ready`` is True when there are no blockers.
    """
    library = dylib_path()
    runtime = active_runtime()
    binary_ok = None
    if rosemary_binary is not None:
        binary_ok = rosemary_supports_vr(Path(rosemary_binary))

    blockers: list[str] = []
    warnings: list[str] = []
    if not installed():
        blockers.append("Quadra is not installed (no ~/.local/share/quadra).")
    if not library.is_file() or library.stat().st_size == 0:
        blockers.append(
            "libQuadraVR.dylib is missing — launch Quadra once with VR enabled "
            "so it materializes the dylib into ~/.cache/quadra/vr/."
        )
    if binary_ok is False:
        blockers.append(
            "The selected Rosemary binary lacks the ROSEMARY_DYLD_INSERT_FORCE "
            "marker; use the Rosemary Quadra installs."
        )
    if runtime is None:
        warnings.append(
            "No usable OpenXR runtime manifest found. Install SteamVR, WiVRn, or "
            "Monado, or set XR_RUNTIME_JSON."
        )

    return {
        "installed": installed(),
        "dylib": str(library) if library.is_file() else None,
        "runtime": str(runtime) if runtime else None,
        "rosemary_supports_vr": binary_ok,
        "steamvr_running": steamvr_is_running(),
        "ready": not blockers,
        "blockers": blockers,
        "warnings": warnings,
    }
