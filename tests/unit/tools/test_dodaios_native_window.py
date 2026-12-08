"""Focused unit tests for tools/dodaios_native_window.py."""

from __future__ import annotations

import importlib
import os
import signal
import subprocess
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, call, patch

import pytest


def _load_native_window_module():
    """Import tools.dodaios_native_window, stubbing gi if GTK3/WebKit2 is absent."""
    try:
        return importlib.import_module("tools.dodaios_native_window")
    except (ImportError, ValueError):
        gi_mod = types.ModuleType("gi")
        gi_mod.require_version = lambda *_args, **_kwargs: None  # type: ignore[attr-defined]
        repo_mod = types.ModuleType("gi.repository")
        repo_mod.GLib = MagicMock()  # type: ignore[attr-defined]
        repo_mod.Gtk = MagicMock()  # type: ignore[attr-defined]
        webkit_mod = MagicMock()
        webkit_mod.PolicyDecisionType.NAVIGATION_ACTION = "NAVIGATION_ACTION"
        webkit_mod.PolicyDecisionType.RESPONSE = "RESPONSE"
        webkit_mod.HardwareAccelerationPolicy.ALWAYS = "ALWAYS"
        repo_mod.WebKit2 = webkit_mod  # type: ignore[attr-defined]
        gi_mod.repository = repo_mod  # type: ignore[attr-defined]
        with patch.dict(sys.modules, {"gi": gi_mod, "gi.repository": repo_mod}):
            return importlib.import_module("tools.dodaios_native_window")


native_win = _load_native_window_module()
NativeWindow = native_win.NativeWindow


def _make_navigation_decision(uri: str | None) -> MagicMock:
    request = MagicMock()
    request.get_uri.return_value = uri
    nav_action = MagicMock()
    nav_action.get_request.return_value = request
    decision = MagicMock()
    decision.get_navigation_action.return_value = nav_action
    return decision


class TestIsLocalAppUri:
    """Tests for the _is_local_app_uri helper."""

    @pytest.mark.parametrize(
        "uri",
        [
            "http://127.0.0.1:8080",
            "http://127.0.0.1:18789/chat?tab=main",
            "http://localhost:8080/",
            "http://localhost:3000/settings",
        ],
    )
    def test_accepts_local_http_uris_with_port(self, uri: str) -> None:
        assert native_win._is_local_app_uri(uri) is True

    @pytest.mark.parametrize(
        "uri",
        [
            "https://example.com",
            "http://example.com:8080/",
            "https://127.0.0.1:8080/",
            "http://127.0.0.1/no-port",
            "about:blank",
            "",
        ],
    )
    def test_rejects_external_or_non_local_uris(self, uri: str) -> None:
        assert native_win._is_local_app_uri(uri) is False


class TestNativeWindowInit:
    """Tests for NativeWindow initialization."""

    def test_defaults(self) -> None:
        win = NativeWindow("http://127.0.0.1:8080")
        assert win.url == "http://127.0.0.1:8080"
        assert win.pid_file is None
        assert win.window is None
        assert win.webview is None

    def test_stores_pid_file(self, tmp_path: Path) -> None:
        pid_file = tmp_path / "run" / "native.pid"
        win = NativeWindow("http://localhost:8080", pid_file=pid_file)
        assert win.url == "http://localhost:8080"
        assert win.pid_file == pid_file


class TestPidFileHandling:
    """Tests for PID file creation and cleanup."""

    def test_write_pid_file_noop_when_none(self) -> None:
        win = NativeWindow("http://127.0.0.1:8080")
        win._write_pid_file()

    def test_write_pid_file_creates_parent_dirs_and_writes_pid(self, tmp_path: Path) -> None:
        pid_file = tmp_path / "nested" / "dir" / "native.pid"
        win = NativeWindow("http://127.0.0.1:8080", pid_file=pid_file)

        win._write_pid_file()

        assert pid_file.is_file()
        assert pid_file.read_text(encoding="utf-8") == f"{os.getpid()}\n"

    def test_write_pid_file_swallows_oserror(self, tmp_path: Path) -> None:
        # Point pid_file at an existing directory so write_text raises OSError.
        win = NativeWindow("http://127.0.0.1:8080", pid_file=tmp_path)
        win._write_pid_file()

    def test_remove_pid_file_noop_when_none_or_missing(self, tmp_path: Path) -> None:
        NativeWindow("http://127.0.0.1:8080")._remove_pid_file()
        missing = tmp_path / "missing.pid"
        NativeWindow("http://127.0.0.1:8080", pid_file=missing)._remove_pid_file()
        assert not missing.exists()

    def test_remove_pid_file_unlinks_matching_pid(self, tmp_path: Path) -> None:
        pid_file = tmp_path / "native.pid"
        pid_file.write_text(f"{os.getpid()}\n", encoding="utf-8")
        win = NativeWindow("http://127.0.0.1:8080", pid_file=pid_file)

        win._remove_pid_file()

        assert not pid_file.exists()

    def test_remove_pid_file_keeps_other_process_pid(self, tmp_path: Path) -> None:
        pid_file = tmp_path / "native.pid"
        other_pid = os.getpid() + 1000
        pid_file.write_text(f"{other_pid}\n", encoding="utf-8")
        win = NativeWindow("http://127.0.0.1:8080", pid_file=pid_file)

        win._remove_pid_file()

        assert pid_file.is_file()
        assert pid_file.read_text(encoding="utf-8").strip() == str(other_pid)

    def test_remove_pid_file_swallows_oserror(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pid_file = tmp_path / "native.pid"
        pid_file.write_text(f"{os.getpid()}\n", encoding="utf-8")
        win = NativeWindow("http://127.0.0.1:8080", pid_file=pid_file)
        monkeypatch.setattr(
            Path, "unlink", MagicMock(side_effect=OSError("permission denied"))
        )

        win._remove_pid_file()


class TestSignalHandlersAndLifecycle:
    """Tests for SIGUSR1 reload, SIGTERM/SIGINT quit, and window callbacks."""

    def test_reload_signal_reloads_webview_presents_window_and_returns_true(self) -> None:
        win = NativeWindow("http://127.0.0.1:8080")
        win.webview = MagicMock()
        win.window = MagicMock()

        result = win._on_reload_signal()

        assert result is True
        win.webview.load_uri.assert_called_once_with("http://127.0.0.1:8080")
        win.window.present.assert_called_once_with()

    def test_reload_signal_handles_uninitialized_widgets(self) -> None:
        win = NativeWindow("http://127.0.0.1:8080")
        assert win._on_reload_signal() is True

    def test_quit_signal_removes_pid_file_quits_gtk_and_returns_false(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pid_file = tmp_path / "native.pid"
        pid_file.write_text(f"{os.getpid()}\n", encoding="utf-8")
        mock_gtk = MagicMock()
        monkeypatch.setattr(native_win, "Gtk", mock_gtk)
        win = NativeWindow("http://127.0.0.1:8080", pid_file=pid_file)

        result = win._on_quit_signal()

        assert result is False
        assert not pid_file.exists()
        mock_gtk.main_quit.assert_called_once_with()

    def test_on_destroy_removes_pid_file_and_quits_gtk(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pid_file = tmp_path / "native.pid"
        pid_file.write_text(f"{os.getpid()}\n", encoding="utf-8")
        mock_gtk = MagicMock()
        monkeypatch.setattr(native_win, "Gtk", mock_gtk)
        win = NativeWindow("http://127.0.0.1:8080", pid_file=pid_file)

        win._on_destroy(MagicMock())

        assert not pid_file.exists()
        mock_gtk.main_quit.assert_called_once_with()

    def test_on_delete_event_returns_false(self) -> None:
        win = NativeWindow("http://127.0.0.1:8080")
        assert win._on_delete_event(MagicMock(), MagicMock()) is False


class TestNavigationPolicy:
    """Tests for WebKit2 decide-policy navigation handling."""

    @pytest.mark.parametrize(
        "local_uri",
        [
            "http://127.0.0.1:8080/chat",
            "http://localhost:8080/settings",
        ],
    )
    def test_local_navigation_is_used_in_webview(
        self, local_uri: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mock_popen = MagicMock()
        monkeypatch.setattr(native_win.subprocess, "Popen", mock_popen)
        win = NativeWindow("http://127.0.0.1:8080")
        decision = _make_navigation_decision(local_uri)

        handled = win._on_decide_policy(
            MagicMock(),
            decision,
            native_win.WebKit2.PolicyDecisionType.NAVIGATION_ACTION,
        )

        assert handled is True
        decision.use.assert_called_once_with()
        decision.ignore.assert_not_called()
        mock_popen.assert_not_called()

    @pytest.mark.parametrize(
        "external_uri",
        [
            "https://example.com/docs",
            "http://example.com/login",
        ],
    )
    def test_external_http_navigation_opens_xdg_open_and_ignores(
        self, external_uri: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mock_popen = MagicMock()
        monkeypatch.setattr(native_win.subprocess, "Popen", mock_popen)
        win = NativeWindow("http://127.0.0.1:8080")
        decision = _make_navigation_decision(external_uri)

        handled = win._on_decide_policy(
            MagicMock(),
            decision,
            native_win.WebKit2.PolicyDecisionType.NAVIGATION_ACTION,
        )

        assert handled is True
        mock_popen.assert_called_once_with(
            ["xdg-open", external_uri],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        decision.ignore.assert_called_once_with()
        decision.use.assert_not_called()

    def test_external_navigation_xdg_open_oserror_logs_and_ignores(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        mock_popen = MagicMock(side_effect=OSError("xdg-open not found"))
        monkeypatch.setattr(native_win.subprocess, "Popen", mock_popen)
        win = NativeWindow("http://127.0.0.1:8080")
        decision = _make_navigation_decision("https://example.com")

        handled = win._on_decide_policy(
            MagicMock(),
            decision,
            native_win.WebKit2.PolicyDecisionType.NAVIGATION_ACTION,
        )

        assert handled is True
        decision.ignore.assert_called_once_with()
        decision.use.assert_not_called()
        captured = capsys.readouterr()
        assert "Could not open external URL https://example.com" in captured.err

    @pytest.mark.parametrize("uri", ["about:blank", "data:text/html,hi", None])
    def test_non_http_navigation_falls_through_to_use(
        self, uri: str | None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mock_popen = MagicMock()
        monkeypatch.setattr(native_win.subprocess, "Popen", mock_popen)
        win = NativeWindow("http://127.0.0.1:8080")
        decision = _make_navigation_decision(uri)

        handled = win._on_decide_policy(
            MagicMock(),
            decision,
            native_win.WebKit2.PolicyDecisionType.NAVIGATION_ACTION,
        )

        assert handled is True
        decision.use.assert_called_once_with()
        decision.ignore.assert_not_called()
        mock_popen.assert_not_called()

    def test_non_navigation_policy_decision_calls_use(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mock_popen = MagicMock()
        monkeypatch.setattr(native_win.subprocess, "Popen", mock_popen)
        win = NativeWindow("http://127.0.0.1:8080")
        decision = MagicMock()

        handled = win._on_decide_policy(
            MagicMock(),
            decision,
            native_win.WebKit2.PolicyDecisionType.RESPONSE,
        )

        assert handled is True
        decision.use.assert_called_once_with()
        decision.get_navigation_action.assert_not_called()
        mock_popen.assert_not_called()


class TestRunAndMain:
    """Tests for NativeWindow.run() wiring and CLI entrypoint."""

    def test_run_configures_window_webview_and_signal_handlers(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mock_gtk = MagicMock()
        mock_window = MagicMock()
        mock_gtk.Window.return_value = mock_window
        mock_gtk.WindowPosition.CENTER = "CENTER"

        mock_webkit = MagicMock()
        mock_webview = MagicMock()
        mock_settings = MagicMock()
        mock_webview.get_settings.return_value = mock_settings
        mock_webkit.WebView.return_value = mock_webview
        mock_webkit.HardwareAccelerationPolicy.ALWAYS = "ALWAYS"

        mock_glib = MagicMock()
        mock_glib.PRIORITY_DEFAULT = 0

        monkeypatch.setattr(native_win, "Gtk", mock_gtk)
        monkeypatch.setattr(native_win, "WebKit2", mock_webkit)
        monkeypatch.setattr(native_win, "GLib", mock_glib)

        pid_file = tmp_path / "native.pid"
        win = NativeWindow("http://127.0.0.1:8080", pid_file=pid_file)
        win.run()

        mock_gtk.init.assert_called_once_with([])
        assert pid_file.read_text(encoding="utf-8").strip() == str(os.getpid())
        mock_gtk.Window.assert_called_once_with(title=native_win.WINDOW_TITLE)
        mock_window.set_default_size.assert_called_once_with(1200, 800)
        mock_window.set_position.assert_called_once_with("CENTER")
        mock_window.set_wmclass.assert_called_once_with("dodaios", "Dodaios")
        mock_window.connect.assert_any_call("destroy", win._on_destroy)
        mock_window.connect.assert_any_call("delete-event", win._on_delete_event)

        mock_settings.set_enable_javascript.assert_called_once_with(True)
        mock_settings.set_enable_webgl.assert_called_once_with(True)
        mock_settings.set_enable_webaudio.assert_called_once_with(True)
        mock_settings.set_hardware_acceleration_policy.assert_called_once_with("ALWAYS")
        mock_webview.connect.assert_called_once_with(
            "decide-policy", win._on_decide_policy
        )
        mock_webview.load_uri.assert_called_once_with("http://127.0.0.1:8080")
        mock_window.add.assert_called_once_with(mock_webview)
        mock_window.show_all.assert_called_once_with()

        mock_glib.unix_signal_add.assert_has_calls(
            [
                call(0, signal.SIGUSR1, win._on_reload_signal),
                call(0, signal.SIGTERM, win._on_quit_signal),
                call(0, signal.SIGINT, win._on_quit_signal),
            ]
        )
        mock_gtk.main.assert_called_once_with()

    def test_main_parses_args_and_runs_native_window(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pid_file = tmp_path / "cli.pid"
        created: list[object] = []

        class _StubNativeWindow:
            def __init__(self, url: str, pid_file: Path | None = None) -> None:
                self.url = url
                self.pid_file = pid_file
                self.ran = False
                created.append(self)

            def run(self) -> None:
                self.ran = True

        monkeypatch.setattr(native_win, "NativeWindow", _StubNativeWindow)

        rc = native_win.main(["http://127.0.0.1:9000", "--pid-file", str(pid_file)])

        assert rc == 0
        assert len(created) == 1
        instance = created[0]
        assert instance.url == "http://127.0.0.1:9000"  # type: ignore[attr-defined]
        assert instance.pid_file == pid_file  # type: ignore[attr-defined]
        assert instance.ran is True  # type: ignore[attr-defined]
