import json

from roseblox_dive import focus


def test_niri_focused_window_pid(monkeypatch):
    monkeypatch.setenv("NIRI_SOCKET", "/tmp/niri-test")
    monkeypatch.setattr(
        focus,
        "_run",
        lambda command, timeout=0.25: json.dumps(
            {"id": 1, "pid": 1234, "title": "Roblox"}
        ),
    )

    assert focus.focused_window_pid() == 1234


def test_kde_focused_window_pid(monkeypatch):
    monkeypatch.delenv("NIRI_SOCKET", raising=False)
    monkeypatch.setenv("KDE_SESSION_VERSION", "6")
    monkeypatch.setattr(
        focus,
        "_run",
        lambda command, timeout=0.25: "240172\n",
    )

    assert focus.focused_window_pid() == 240172


def test_unknown_compositor_returns_none(monkeypatch):
    monkeypatch.delenv("NIRI_SOCKET", raising=False)
    monkeypatch.delenv("KDE_SESSION_VERSION", raising=False)
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "unknown")

    assert focus.focused_window_pid() is None


def test_focus_matches_only_expected_pid(monkeypatch):
    monkeypatch.setattr(focus, "focused_window_pid", lambda: 240172)

    assert focus.is_expected_window_focused({240172})
    assert not focus.is_expected_window_focused({1234})
    assert not focus.is_expected_window_focused(set())


def test_focus_check_fails_closed_when_pid_is_unavailable(monkeypatch):
    monkeypatch.setattr(focus, "focused_window_pid", lambda: None)

    assert not focus.is_expected_window_focused({240172})
