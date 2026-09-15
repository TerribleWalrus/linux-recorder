"""Client side of the control socket. Kept free of any gi import so the global
hotkey's ``--send`` command starts and exits without loading GTK."""

import socket

from .config import CONTROL_SOCK


def send_control(cmd):
    """Send one command to a running app. Returns False if the app isn't up."""
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(1.0)
        s.connect(str(CONTROL_SOCK))
        s.sendall(cmd.encode())
        s.close()
        return True
    except OSError:
        return False
