"""Tests for the Quadra VR wiring in rosemary.launch_application.

These cover the two helpers the launch path calls: ``_quadra_vr_env_block``
(resolving the ``quadra_vr`` option plus the ``ROSEBLOX_QUADRA_VR`` override into
an env block, with silent ``{}`` fallback) and ``_merge_quadra_vr_environment``
(folding VR host vars and the guest blob into the Rosemary env without
clobbering the user's guest_environment). ``launch_application`` itself spawns a
subprocess and is exercised through the manager page, not here.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import roseblox.backend.rosemary as rm
from roseblox.backend.launch_config import GUEST_ENVIRONMENT_VARIABLE
from roseblox.backend.rosemary import _merge_quadra_vr_environment, _quadra_vr_env_block


# --- _merge_quadra_vr_environment -----------------------------------------------------------


def test_merge_sets_host_vars():
    env = {"EXISTING": "1"}
    vr_env = {
        "ROSEMARY_DYLD_INSERT_LIBRARIES": "/path/libQuadraVR.dylib",
        "ROSEMARY_DYLD_INSERT_FORCE": "1",
        "SDL_VIDEO_FORCE_EGL": "1",
        GUEST_ENVIRONMENT_VARIABLE: "QUADRA_VR=openxr\nQUADRA_VR_SCALE=100",
    }
    _merge_quadra_vr_environment(env, vr_env)
    assert env["ROSEMARY_DYLD_INSERT_LIBRARIES"] == "/path/libQuadraVR.dylib"
    assert env["ROSEMARY_DYLD_INSERT_FORCE"] == "1"
    assert env["SDL_VIDEO_FORCE_EGL"] == "1"
    assert env["EXISTING"] == "1"


def test_merge_appends_guest_blob_without_clobbering_user_vars():
    env = {GUEST_ENVIRONMENT_VARIABLE: "MY_VAR=keep"}
    vr_env = {GUEST_ENVIRONMENT_VARIABLE: "QUADRA_VR=openxr"}
    _merge_quadra_vr_environment(env, vr_env)
    blob = env[GUEST_ENVIRONMENT_VARIABLE]
    assert "MY_VAR=keep" in blob
    assert "QUADRA_VR=openxr" in blob


def test_merge_vr_overrides_same_guest_key():
    # If the user already set QUADRA_VR (unlikely, but possible), the VR line wins
    # because it is appended last and dedup keeps the later entry.
    env = {GUEST_ENVIRONMENT_VARIABLE: "QUADRA_VR=headset"}
    vr_env = {GUEST_ENVIRONMENT_VARIABLE: "QUADRA_VR=openxr"}
    _merge_quadra_vr_environment(env, vr_env)
    assert env[GUEST_ENVIRONMENT_VARIABLE] == "QUADRA_VR=openxr"


def test_merge_with_no_existing_guest_blob():
    env = {}
    vr_env = {GUEST_ENVIRONMENT_VARIABLE: "QUADRA_VR=openxr\nQUADRA_VR_SCALE=150"}
    _merge_quadra_vr_environment(env, vr_env)
    assert env[GUEST_ENVIRONMENT_VARIABLE] == "QUADRA_VR=openxr\nQUADRA_VR_SCALE=150"


def test_merge_no_vr_guest_blob_leaves_existing_alone():
    env = {GUEST_ENVIRONMENT_VARIABLE: "MY_VAR=x", "OTHER": "y"}
    vr_env = {"ROSEMARY_DYLD_INSERT_LIBRARIES": "/p"}
    _merge_quadra_vr_environment(env, vr_env)
    assert env[GUEST_ENVIRONMENT_VARIABLE] == "MY_VAR=x"
    assert env["ROSEMARY_DYLD_INSERT_LIBRARIES"] == "/p"


def test_merge_preserves_guest_blob_order_and_dedup():
    env = {GUEST_ENVIRONMENT_VARIABLE: "A=1\nB=2"}
    vr_env = {GUEST_ENVIRONMENT_VARIABLE: "B=20\nC=3"}
    _merge_quadra_vr_environment(env, vr_env)
    # A kept, B overridden by VR, C added. Check exact lines, not substrings,
    # since "B=2" is contained in "B=20".
    lines = env[GUEST_ENVIRONMENT_VARIABLE].split("\n")
    assert "A=1" in lines
    assert "B=20" in lines
    assert "B=2" not in lines
    assert "C=3" in lines


# --- _quadra_vr_env_block --------------------------------------------------------------------


def test_env_block_none_returns_empty(monkeypatch):
    monkeypatch.delenv("ROSEBLOX_QUADRA_VR", raising=False)
    assert _quadra_vr_env_block(None, "/usr/bin/rosemary") == {}


def test_env_block_false_returns_empty(monkeypatch):
    monkeypatch.delenv("ROSEBLOX_QUADRA_VR", raising=False)
    assert _quadra_vr_env_block(False, "/usr/bin/rosemary") == {}


def test_env_block_true_fills_rosemary_binary(monkeypatch):
    monkeypatch.delenv("ROSEBLOX_QUADRA_VR", raising=False)
    seen: dict = {}

    def fake(cfg: rm.QuadraVrConfig) -> dict:
        seen["cfg"] = cfg
        return {"SDL_VIDEO_FORCE_EGL": "1"}

    monkeypatch.setattr(rm, "quadra_vr_environment", fake)
    block = _quadra_vr_env_block(True, "/opt/rosemary/bin/rosemary")
    assert block == {"SDL_VIDEO_FORCE_EGL": "1"}
    assert seen["cfg"].rosemary_binary == Path("/opt/rosemary/bin/rosemary")


def test_env_block_env_var_override_enables(monkeypatch):
    monkeypatch.setenv("ROSEBLOX_QUADRA_VR", "1")
    seen: dict = {}

    def fake(cfg: rm.QuadraVrConfig) -> dict:
        seen["cfg"] = cfg
        return {"ROSEMARY_DYLD_INSERT_LIBRARIES": "/x"}

    monkeypatch.setattr(rm, "quadra_vr_environment", fake)
    block = _quadra_vr_env_block(None, "/usr/bin/rosemary")
    assert block == {"ROSEMARY_DYLD_INSERT_LIBRARIES": "/x"}
    assert seen["cfg"].rosemary_binary == Path("/usr/bin/rosemary")


def test_env_block_config_passed_through(monkeypatch):
    monkeypatch.delenv("ROSEBLOX_QUADRA_VR", raising=False)
    seen: dict = {}

    def fake(cfg: rm.QuadraVrConfig) -> dict:
        seen["cfg"] = cfg
        return {}

    monkeypatch.setattr(rm, "quadra_vr_environment", fake)
    cfg = rm.QuadraVrConfig(mode="openxr-headset", scale=150, zink=True)
    _quadra_vr_env_block(cfg, "/usr/bin/rosemary")
    assert seen["cfg"].mode == "openxr-headset"
    assert seen["cfg"].scale == 150
    assert seen["cfg"].zink is True


def test_env_block_empty_when_quadra_unavailable(monkeypatch):
    # When quadra_vr_environment returns {} (dylib missing / binary lacks marker),
    # the block is {} so the launch silently falls back to non-VR.
    monkeypatch.setenv("ROSEBLOX_QUADRA_VR", "1")
    monkeypatch.setattr(rm, "quadra_vr_environment", lambda cfg: {})
    assert _quadra_vr_env_block(None, "/usr/bin/rosemary") == {}


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes", "on"])
def test_env_block_truthy_override_values(value, monkeypatch):
    monkeypatch.setenv("ROSEBLOX_QUADRA_VR", value)
    monkeypatch.setattr(rm, "quadra_vr_environment", lambda cfg: {"X": "1"})
    assert _quadra_vr_env_block(None, "/usr/bin/rosemary") == {"X": "1"}


def test_env_block_non_truthy_override_disabled(monkeypatch):
    monkeypatch.setenv("ROSEBLOX_QUADRA_VR", "0")
    monkeypatch.setattr(rm, "quadra_vr_environment", lambda cfg: {"X": "1"})
    assert _quadra_vr_env_block(None, "/usr/bin/rosemary") == {}


def test_env_block_explicit_config_ignores_env_var(monkeypatch):
    # An explicit VrConfig takes precedence; the env var is not consulted.
    monkeypatch.setenv("ROSEBLOX_QUADRA_VR", "0")
    monkeypatch.setattr(rm, "quadra_vr_environment", lambda cfg: {"X": "1"})
    block = _quadra_vr_env_block(rm.QuadraVrConfig(), "/usr/bin/rosemary")
    assert block == {"X": "1"}
