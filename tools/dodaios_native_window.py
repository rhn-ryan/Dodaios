#!/usr/bin/env python3
"""Dodaios Native Window — standalone WebKit2 4.1 (Gtk 3.0) subprocess.

Runs in its own process to avoid Gtk 4.0 / Gtk 3.0 in-process conflicts
with the GTK4 launcher. Hosts a single native window for the Dodaios web UI
and supports SIGUSR1 to reload and raise the existing window on server restart.
"""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("WebKit2", "4.1")

from gi.repository import GLib, Gtk, WebKit2  # noqa: E402

WINDOW_TITLE = "Dodaios"


def _is_local_app_uri(uri: str) -> bool:
    return uri.startswith(("http://127.0.0.1:", "http://localhost:"))


class NativeWindow:
    """Single WebKit2 4.1 window hosting the local Dodaios web UI."""

    def __init__(self, url: str, pid_file: Path | None = None) -> None:
        self.url = url
        self.pid_file = pid_file
        self.window: Gtk.Window | None = None
        self.webview: WebKit2.WebView | None = None

    def run(self) -> None:
        Gtk.init([])
        self._write_pid_file()

        self.window = Gtk.Window(title=WINDOW_TITLE)
        self.window.set_default_size(1200, 800)
        self.window.set_position(Gtk.WindowPosition.CENTER)
        self.window.set_wmclass("dodaios", "Dodaios")
        self.window.connect("destroy", self._on_destroy)
        self.window.connect("delete-event", self._on_delete_event)

        self.webview = WebKit2.WebView()
        settings = self.webview.get_settings()
        settings.set_enable_javascript(True)
        settings.set_enable_webgl(True)
        settings.set_enable_webaudio(True)
        settings.set_hardware_acceleration_policy(
            WebKit2.HardwareAccelerationPolicy.ALWAYS
        )

        self.webview.connect("decide-policy", self._on_decide_policy)
        self.webview.load_uri(self.url)

        self.window.add(self.webview)
        self.window.show_all()

        GLib.unix_signal_add(
            GLib.PRIORITY_DEFAULT, signal.SIGUSR1, self._on_reload_signal
        )
        GLib.unix_signal_add(
            GLib.PRIORITY_DEFAULT, signal.SIGTERM, self._on_quit_signal
        )
        GLib.unix_signal_add(
            GLib.PRIORITY_DEFAULT, signal.SIGINT, self._on_quit_signal
        )

        Gtk.main()

    def _write_pid_file(self) -> None:
        if self.pid_file is None:
            return
        try:
            self.pid_file.parent.mkdir(parents=True, exist_ok=True)
            self.pid_file.write_text(f"{os.getpid()}\n", encoding="utf-8")
        except OSError:
            pass

    def _remove_pid_file(self) -> None:
        if self.pid_file is None:
            return
        try:
            if self.pid_file.is_file():
                content = self.pid_file.read_text(encoding="utf-8").strip()
                if content == str(os.getpid()):
                    self.pid_file.unlink()
        except OSError:
            pass

    def _on_reload_signal(self) -> bool:
        if self.webview is not None:
            self.webview.load_uri(self.url)
        if self.window is not None:
            self.window.present()
        return True  # keep signal handler registered

    def _on_quit_signal(self) -> bool:
        self._remove_pid_file()
        Gtk.main_quit()
        return False

    def _on_decide_policy(self, _webview, decision, decision_type) -> bool:
        if decision_type == WebKit2.PolicyDecisionType.NAVIGATION_ACTION:
            request = decision.get_navigation_action().get_request()
            uri = request.get_uri() or ""
            if _is_local_app_uri(uri):
                decision.use()
                return True
            if uri.startswith(("http://", "https://")):
                try:
                    subprocess.Popen(
                        ["xdg-open", uri],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                except OSError as exc:
                    print(
                        f"Could not open external URL {uri}: {exc}",
                        file=sys.stderr,
                    )
                decision.ignore()
                return True
        decision.use()
        return True

    def _on_destroy(self, _widget) -> None:
        self._remove_pid_file()
        Gtk.main_quit()

    def _on_delete_event(self, _widget, _event) -> bool:
        return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="dodaios_native_window",
        description="Standalone WebKit2 4.1 native window for Dodaios.",
    )
    parser.add_argument("url", help="Local Dodaios web UI URL to load.")
    parser.add_argument(
        "--pid-file",
        type=Path,
        default=None,
        help="Optional PID file path for single-instance tracking.",
    )
    args = parser.parse_args(argv)

    window = NativeWindow(args.url, pid_file=args.pid_file)
    window.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
