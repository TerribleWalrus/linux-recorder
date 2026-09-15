"""Application entry point (GTK side)."""

import signal

import gi

gi.require_version("Adw", "1")
from gi.repository import Adw, GLib  # noqa: E402

try:  # non-deprecated home of unix_signal_add in newer PyGObject
    gi.require_version("GLibUnix", "2.0")
    from gi.repository import GLibUnix

    _unix_signal_add = GLibUnix.signal_add
except (ValueError, ImportError):
    _unix_signal_add = GLib.unix_signal_add

from . import config as C
from .window import RecorderWindow


class RecorderApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id=C.APP_ID)

    def do_startup(self):
        Adw.Application.do_startup(self)
        # Registered once for the process (not per window): clean up the global
        # bind + socket even when killed from a terminal, not just on window close.
        for sig in (signal.SIGINT, signal.SIGTERM):
            _unix_signal_add(GLib.PRIORITY_DEFAULT, sig, self._on_signal)

    def _on_signal(self):
        win = self.props.active_window
        if win is not None:
            win.on_close()
        self.quit()
        return GLib.SOURCE_REMOVE

    def do_activate(self):
        win = self.props.active_window or RecorderWindow(self)
        win.present()


def main():
    RecorderApp().run(None)
