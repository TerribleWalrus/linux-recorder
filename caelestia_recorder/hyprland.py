"""Hyprland keybind registration for the system-wide hotkey.

This config's non-legacy parser rejects ``hyprctl keyword``, so binds go through
``hyprctl eval`` + the ``hl`` Lua API. ``accel_to_hypr`` needs GTK for accelerator
parsing, so this module does import gi (it is only used app-side, never on the
lightweight ``--send`` path).
"""

import shlex
import shutil
import subprocess

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gtk  # noqa: E402


def _lua_escape(s):
    """Escape a Python string for embedding inside a Lua double-quoted literal."""
    return s.replace("\\", "\\\\").replace('"', '\\"')


def hypr_eval(lua):
    if not shutil.which("hyprctl"):
        return False
    try:
        r = subprocess.run(["hyprctl", "eval", lua], capture_output=True, text=True, timeout=5)
        return r.returncode == 0
    except Exception:
        return False


def build_command(parts):
    """Shell-quote each argument so a path with spaces/quotes survives the shell
    that Hyprland's exec_cmd runs the command through."""
    return " ".join(shlex.quote(str(p)) for p in parts)


def hypr_bind(key, cmd):
    # Unbind first: re-binding the same key stacks a second handler.
    hypr_eval(f'hl.unbind("{_lua_escape(key)}")')
    return hypr_eval(
        f'hl.bind("{_lua_escape(key)}", hl.dsp.exec_cmd("{_lua_escape(cmd)}"))'
    )


def hypr_unbind(key):
    return hypr_eval(f'hl.unbind("{_lua_escape(key)}")')


def accel_to_hypr(accel):
    """GTK accelerator (e.g. '<Super><Control>r') -> Hyprland 'SUPER + CTRL + R'."""
    if not accel:
        return None
    ok, keyval, mods = Gtk.accelerator_parse(accel)
    if not ok or keyval == 0:
        return None
    parts = []
    if mods & Gdk.ModifierType.SUPER_MASK:
        parts.append("SUPER")
    if mods & Gdk.ModifierType.CONTROL_MASK:
        parts.append("CTRL")
    if mods & Gdk.ModifierType.ALT_MASK:
        parts.append("ALT")
    if mods & Gdk.ModifierType.SHIFT_MASK:
        parts.append("SHIFT")
    name = Gdk.keyval_name(keyval)
    if not name:
        return None
    if len(name) == 1:
        name = name.upper()
    parts.append(name)
    return " + ".join(parts)
