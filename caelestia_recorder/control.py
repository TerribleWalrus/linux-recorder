"""Server side of the control socket: lets an external command (the Hyprland
hotkey) drive the running app. The socket exists only while the app runs, so the
hotkey is a no-op when the app is closed."""

import socket
import threading

from gi.repository import GLib

from .config import CONTROL_SOCK


class ControlServer:
    def __init__(self, on_command):
        # on_command(str) is invoked on the GLib main loop.
        self.on_command = on_command
        self._sock = None
        self._stop = threading.Event()

    def start(self):
        try:
            if CONTROL_SOCK.exists():
                CONTROL_SOCK.unlink()
        except OSError:
            pass
        try:
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(str(CONTROL_SOCK))
            srv.listen(4)
            srv.settimeout(0.5)
        except OSError:
            self._sock = None
            return
        self._sock = srv
        self._stop.clear()
        threading.Thread(target=self._loop, args=(srv,), daemon=True).start()

    def _loop(self, srv):
        # Hold a local reference: stop() may set self._sock to None concurrently.
        while not self._stop.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                data = conn.recv(64).decode(errors="replace").strip()
            except OSError:
                data = ""
            finally:
                conn.close()
            if data:
                GLib.idle_add(self.on_command, data)

    def stop(self):
        self._stop.set()
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        try:
            if CONTROL_SOCK.exists():
                CONTROL_SOCK.unlink()
        except OSError:
            pass
