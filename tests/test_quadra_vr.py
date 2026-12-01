"""Tests for roseblox.backend.quadra_vr.

The module is a read-only client of Quadra's VR artifacts; these tests cover the
path resolution, the Rosemary binary marker scan, SteamVR manifest discovery,
OpenXR runtime selection, the Mesa EGL vendor lookup, and the env block builder.
Filesystem state is faked with tmp_path and monkeypatch so nothing touches the
real ~/.local/share/quadra or /proc.
"""

import json
import os
from pathlib import Path

import pytest

import roseblox.backend.quadra_vr as vr


# --- path resolution --------------------------------------------------------------------------


def test_quadra_data_dir_native(monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", "/tmp/fake-data")
    monkeypatch.setattr(vr, "is_flatpak", lambda: False)
    assert vr.quadra_data_dir() == Path("/tmp/fake-data/quadra")


def test_quadra_data_dir_flatpak(monkeypatch, tmp_path):
    monkeypatch.setattr(vr, "is_flatpak", lambda: True)
    monkeypatch.setattr(vr, "_home", lambda: tmp_path)
    assert vr.quadra_data_dir() == tmp_path / ".var/app/org.quadrahq.Quadra/data/quadra"


def test_dylib_path_under_cache(monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", "/tmp/fake-cache")
    monkeypatch.setattr(vr, "is_flatpak", lambda: False)
    assert vr.dylib_path() == Path("/tmp/fake-cache/quadra/vr/libQuadraVR.dylib")


def test_quadra_rosemary_dir_versioned(monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", "/tmp/fake-data")
    monkeypatch.setattr(vr, "is_flatpak", lambda: False)
    assert vr.quadra_rosemary_dir("1.2.3") == Path("/tmp/fake-data/quadra/rosemary/1.2.3")


# --- marker scan ------------------------------------------------------------------------------


def test_contains_marker_hit(tmp_path):
    binary = tmp_path / "rosemary"
    binary.write_bytes(b"prefix" + vr.INSERT_FORCE_MARKER + b"suffix")
    assert vr.contains_marker(binary) is True


def test_contains_marker_miss(tmp_path):
    binary = tmp_path / "rosemary"
    binary.write_bytes(b"nothing to see here" * 1000)
    assert vr.contains_marker(binary) is False


def test_contains_marker_spans_chunk_boundary(tmp_path):
    binary = tmp_path / "rosemary"
    head = b"A" * (vr.SCAN_CHUNK_SIZE - 5)
    binary.write_bytes(head + vr.INSERT_FORCE_MARKER + b"tail")
    assert vr.contains_marker(binary) is True


def test_contains_marker_missing_file(tmp_path):
    assert vr.contains_marker(tmp_path / "nope") is False


def test_rosemary_supports_vr_checks_libexec(tmp_path):
    # A wrapper script at .../bin/rosemary with the real binary at .../libexec/rosemary.
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "rosemary").write_bytes(b"wrapper, no marker")
    (tmp_path / "libexec").mkdir()
    (tmp_path / "libexec" / "rosemary").write_bytes(b"x" + vr.INSERT_FORCE_MARKER)
    assert vr.rosemary_supports_vr(tmp_path / "bin" / "rosemary") is True


def test_rosemary_supports_vr_false_without_marker(tmp_path):
    binary = tmp_path / "rosemary"
    binary.write_bytes(b"plain build, no marker")
    assert vr.rosemary_supports_vr(binary) is False


# --- SteamVR parsing --------------------------------------------------------------------------


def test_steam_library_paths_parses_quoted():
    # Real libraryfolders.vdf puts "path" at the start of its own indented line;
    # Quadra's parser strips the prefix exactly from there.
    text = '''
    "libraryfolders"
    {
        "0"
        {
            "path" "/home/me/games"
        }
        "1"
        {
            "path" "/opt/steam2"
        }
    }
    '''
    assert vr._steam_library_paths(text) == [Path("/home/me/games"), Path("/opt/steam2")]


def test_steam_library_paths_ignores_non_path_keys():
    text = '''
    "libraryfolders"
    {
        "0"
        {
            "name" "Main"
            "path" "/x"
        }
    }
    '''
    assert vr._steam_library_paths(text) == [Path("/x")]


def test_steamvr_runtime_manifests_finds_library(tmp_path, monkeypatch):
    steam_root = tmp_path / ".local/share/Steam"
    library = tmp_path / "extra"
    manifest = library / vr.STEAM_RUNTIME_MANIFEST_IN_LIBRARY
    manifest.parent.mkdir(parents=True)
    manifest.write_text("{}")
    (steam_root / "steamapps").mkdir(parents=True)
    (steam_root / "steamapps" / "libraryfolders.vdf").write_text(
        '"libraryfolders"\n{\n\t"0"\n\t{\n\t\t"path" "%s"\n\t}\n}\n' % library
    )
    monkeypatch.setattr(vr, "_home", lambda: tmp_path)
    monkeypatch.setattr(vr, "STEAM_ROOTS_IN_HOME", (".local/share/Steam",))
    assert vr.steamvr_runtime_manifests() == [manifest]


def test_steamvr_is_running_detects_vrserver(tmp_path, monkeypatch):
    proc = tmp_path / "proc"
    (proc / "1").mkdir(parents=True)
    (proc / "1" / "comm").write_text("systemd")
    (proc / "42").mkdir(parents=True)
    (proc / "42" / "comm").write_text("vrserver")
    monkeypatch.setattr(vr, "PROC_DIRECTORY", str(proc))
    assert vr.steamvr_is_running() is True


def test_steamvr_is_running_false_when_absent(tmp_path, monkeypatch):
    proc = tmp_path / "proc"
    (proc / "1").mkdir(parents=True)
    (proc / "1" / "comm").write_text("systemd")
    monkeypatch.setattr(vr, "PROC_DIRECTORY", str(proc))
    assert vr.steamvr_is_running() is False


# --- OpenXR runtime selection -----------------------------------------------------------------


def _write_manifest(path: Path, library_path: str, name: str = "TestRuntime") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {"file_format_version": "1.0.0", "runtime": {"name": name, "library_path": library_path}}
        )
    )


def test_usable_runtime_absolute_existing(tmp_path):
    lib = tmp_path / "libopenxr.so.1"
    lib.write_bytes(b"so")
    manifest = tmp_path / "rt.json"
    _write_manifest(manifest, str(lib))
    assert vr._usable_runtime(manifest) is True


def test_usable_runtime_absolute_missing(tmp_path):
    manifest = tmp_path / "rt.json"
    _write_manifest(manifest, "/nope/libopenxr.so.1")
    assert vr._usable_runtime(manifest) is False


def test_usable_runtime_bare_name_searched(tmp_path, monkeypatch):
    lib = tmp_path / "lib" / "libopenxr_loader.so.1"
    lib.parent.mkdir(parents=True)
    lib.write_bytes(b"so")
    manifest = tmp_path / "rt.json"
    _write_manifest(manifest, "libopenxr_loader.so.1")
    monkeypatch.setattr(vr, "LIBRARY_DIRECTORIES", (str(tmp_path / "lib"),))
    assert vr._usable_runtime(manifest) is True


def test_active_runtime_env_var_wins(tmp_path, monkeypatch):
    env_manifest = tmp_path / "env.json"
    _write_manifest(env_manifest, str(tmp_path / "lib.so"))
    (tmp_path / "lib.so").write_bytes(b"so")
    other = tmp_path / "other.json"
    _write_manifest(other, str(tmp_path / "lib2.so"))
    (tmp_path / "lib2.so").write_bytes(b"so")
    monkeypatch.setenv("XR_RUNTIME_JSON", str(env_manifest))
    monkeypatch.setattr(vr, "steamvr_runtime_manifests", lambda: [other])
    monkeypatch.setattr(vr, "_configured_runtime_manifests", lambda: [other])
    assert vr.active_runtime() == env_manifest


def test_active_runtime_falls_back_to_configured(tmp_path, monkeypatch):
    manifest = tmp_path / "cfg.json"
    _write_manifest(manifest, str(tmp_path / "lib.so"))
    (tmp_path / "lib.so").write_bytes(b"so")
    monkeypatch.delenv("XR_RUNTIME_JSON", raising=False)
    monkeypatch.setattr(vr, "steamvr_runtime_manifests", lambda: [])
    monkeypatch.setattr(vr, "_configured_runtime_manifests", lambda: [manifest])
    assert vr.active_runtime() == manifest


def test_active_runtime_returns_none_when_nothing(monkeypatch):
    monkeypatch.delenv("XR_RUNTIME_JSON", raising=False)
    monkeypatch.setattr(vr, "steamvr_runtime_manifests", lambda: [])
    monkeypatch.setattr(vr, "_configured_runtime_manifests", lambda: [])
    assert vr.active_runtime() is None


# --- Mesa EGL vendor --------------------------------------------------------------------------


def test_mesa_egl_vendor_picks_first_mesa(tmp_path, monkeypatch):
    d = tmp_path / "egl"
    d.mkdir()
    (d / "10_nvidia.json").write_text('{"ICD":{"library_path":"nvidia"}}')
    (d / "50_mesa.json").write_text('{"ICD":{"library_path":"mesa_gl"}}')
    monkeypatch.setattr(vr, "EGL_VENDOR_DIRECTORIES", (str(d),))
    assert vr.mesa_egl_vendor() == d / "50_mesa.json"


def test_mesa_egl_vendor_none_when_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(vr, "EGL_VENDOR_DIRECTORIES", (str(tmp_path / "missing"),))
    assert vr.mesa_egl_vendor() is None


# --- env block --------------------------------------------------------------------------------


def test_environment_empty_when_dylib_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(vr, "dylib_path", lambda: tmp_path / "nope.dylib")
    assert vr.environment() == {}


def test_environment_empty_when_dylib_empty(tmp_path, monkeypatch):
    dylib = tmp_path / "libQuadraVR.dylib"
    dylib.write_bytes(b"")
    monkeypatch.setattr(vr, "dylib_path", lambda: dylib)
    assert vr.environment() == {}


def test_environment_full_block(tmp_path, monkeypatch):
    dylib = tmp_path / "libQuadraVR.dylib"
    dylib.write_bytes(b"dylib")
    runtime = tmp_path / "rt.json"
    _write_manifest(runtime, str(tmp_path / "lib.so"))
    (tmp_path / "lib.so").write_bytes(b"so")
    monkeypatch.setattr(vr, "dylib_path", lambda: dylib)
    monkeypatch.setattr(vr, "active_runtime", lambda: runtime)
    env = vr.environment(vr.VrConfig(mode="openxr-headset", scale=150))
    assert env["ROSEMARY_DYLD_INSERT_LIBRARIES"] == str(dylib)
    assert env["ROSEMARY_DYLD_INSERT_FORCE"] == "1"
    assert env["SDL_VIDEO_FORCE_EGL"] == "1"
    assert "QUADRA_VR=openxr-headset" in env["ROSEMARY_ENVIRON"]
    assert "QUADRA_VR_SCALE=150" in env["ROSEMARY_ENVIRON"]
    assert f"QUADRA_XR_RUNTIME_JSON={runtime}" in env["ROSEMARY_ENVIRON"]


def test_environment_omits_runtime_line_when_none(tmp_path, monkeypatch):
    dylib = tmp_path / "libQuadraVR.dylib"
    dylib.write_bytes(b"dylib")
    monkeypatch.setattr(vr, "dylib_path", lambda: dylib)
    monkeypatch.setattr(vr, "active_runtime", lambda: None)
    env = vr.environment(vr.VrConfig())
    assert "QUADRA_XR_RUNTIME_JSON" not in env["ROSEMARY_ENVIRON"]


def test_environment_zink_adds_mesa_vars(tmp_path, monkeypatch):
    dylib = tmp_path / "libQuadraVR.dylib"
    dylib.write_bytes(b"dylib")
    vendor = tmp_path / "mesa.json"
    vendor.write_text("mesa")
    monkeypatch.setattr(vr, "dylib_path", lambda: dylib)
    monkeypatch.setattr(vr, "active_runtime", lambda: None)
    monkeypatch.setattr(vr, "mesa_egl_vendor", lambda: vendor)
    env = vr.environment(vr.VrConfig(zink=True))
    assert env["MESA_LOADER_DRIVER_OVERRIDE"] == "zink"
    assert env["__EGL_VENDOR_LIBRARY_FILENAMES"] == str(vendor)


def test_environment_zink_without_vendor_skips_mesa_vars(tmp_path, monkeypatch):
    dylib = tmp_path / "libQuadraVR.dylib"
    dylib.write_bytes(b"dylib")
    monkeypatch.setattr(vr, "dylib_path", lambda: dylib)
    monkeypatch.setattr(vr, "active_runtime", lambda: None)
    monkeypatch.setattr(vr, "mesa_egl_vendor", lambda: None)
    env = vr.environment(vr.VrConfig(zink=True))
    assert "MESA_LOADER_DRIVER_OVERRIDE" not in env


def test_environment_rejects_unsupported_rosemary(tmp_path, monkeypatch):
    dylib = tmp_path / "libQuadraVR.dylib"
    dylib.write_bytes(b"dylib")
    binary = tmp_path / "rosemary"
    binary.write_bytes(b"no marker here")
    monkeypatch.setattr(vr, "dylib_path", lambda: dylib)
    env = vr.environment(vr.VrConfig(rosemary_binary=binary))
    assert env == {}


def test_environment_accepts_supported_rosemary(tmp_path, monkeypatch):
    dylib = tmp_path / "libQuadraVR.dylib"
    dylib.write_bytes(b"dylib")
    binary = tmp_path / "rosemary"
    binary.write_bytes(b"x" + vr.INSERT_FORCE_MARKER)
    monkeypatch.setattr(vr, "dylib_path", lambda: dylib)
    monkeypatch.setattr(vr, "active_runtime", lambda: None)
    env = vr.environment(vr.VrConfig(rosemary_binary=binary))
    assert env["ROSEMARY_DYLD_INSERT_LIBRARIES"] == str(dylib)


def test_opengl_fastflags():
    flags = vr.opengl_fastflags()
    assert flags == {"FFlagDebugGraphicsPreferOpenGL": True, "FFlagDebugGraphicsDisableMetal": True}


# --- diagnostics ------------------------------------------------------------------------------


def test_status_reports_missing_dylib(tmp_path, monkeypatch):
    monkeypatch.setattr(vr, "installed", lambda: True)
    monkeypatch.setattr(vr, "dylib_path", lambda: tmp_path / "missing.dylib")
    monkeypatch.setattr(vr, "active_runtime", lambda: None)
    monkeypatch.setattr(vr, "steamvr_is_running", lambda: False)
    snap = vr.status()
    assert snap["ready"] is False
    assert any("libQuadraVR.dylib is missing" in b for b in snap["blockers"])


def test_status_ready_when_everything_present(tmp_path, monkeypatch):
    dylib = tmp_path / "libQuadraVR.dylib"
    dylib.write_bytes(b"dylib")
    runtime = tmp_path / "rt.json"
    monkeypatch.setattr(vr, "installed", lambda: True)
    monkeypatch.setattr(vr, "dylib_path", lambda: dylib)
    monkeypatch.setattr(vr, "active_runtime", lambda: runtime)
    monkeypatch.setattr(vr, "steamvr_is_running", lambda: False)
    snap = vr.status()
    assert snap["ready"] is True
    assert snap["blockers"] == []


def test_status_warns_on_missing_runtime(tmp_path, monkeypatch):
    dylib = tmp_path / "libQuadraVR.dylib"
    dylib.write_bytes(b"dylib")
    monkeypatch.setattr(vr, "installed", lambda: True)
    monkeypatch.setattr(vr, "dylib_path", lambda: dylib)
    monkeypatch.setattr(vr, "active_runtime", lambda: None)
    monkeypatch.setattr(vr, "steamvr_is_running", lambda: False)
    snap = vr.status()
    # No blockers → ready to launch, but a warning explains why VR won't engage.
    assert snap["ready"] is True
    assert any("OpenXR runtime" in w for w in snap["warnings"])
