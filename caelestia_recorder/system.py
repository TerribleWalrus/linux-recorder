"""System integration: gpu-screen-recorder / pactl / hyprctl queries.

No gi import — this is all subprocess plumbing.
"""

import json
import re
import subprocess

from .config import GSR


def run_out(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return ""


def list_audio_devices():
    devices = []
    for line in run_out([GSR, "--list-audio-devices"]).splitlines():
        if "|" in line:
            dev_id, label = line.split("|", 1)
            devices.append((dev_id.strip(), label.strip()))
    return devices


def _gdk_monitors():
    """(name, logical_w, logical_h, scale) from GTK: works on any Wayland compositor
    (MangoWM, sway, ...). Lazy import keeps this module gi-free on the Hyprland path.
    Needs a display, so only call after GTK is up (the window's __init__ is)."""
    try:
        import gi

        gi.require_version("Gdk", "4.0")
        from gi.repository import Gdk

        mons = Gdk.Display.get_default().get_monitors()
        out = []
        for i in range(mons.get_n_items()):
            m = mons.get_item(i)
            g = m.get_geometry()  # logical pixels, which is what -region expects
            out.append((m.get_connector(), g.width, g.height, m.get_scale()))
        return out
    except Exception:
        return []


def list_monitors():
    """Monitors in logical (scaled) coordinates, which is what -region expects."""
    try:
        monitors = []
        for m in json.loads(run_out(["hyprctl", "-j", "monitors"])):
            scale = m.get("scale") or 1.0
            monitors.append((m["name"], round(m["width"] / scale), round(m["height"] / scale)))
        if monitors:
            return monitors
    except Exception:
        pass

    # Non-Hyprland: ask GTK for logical geometry.
    monitors = [(n, w, h) for n, w, h, _ in _gdk_monitors() if n]
    if monitors:
        return monitors

    # Last resort: gsr reports PHYSICAL pixels, so -region math would be wrong
    # under fractional scaling.
    monitors = []
    for line in run_out([GSR, "--list-monitors"]).splitlines():
        if "|" not in line:
            continue
        name, res = line.split("|", 1)
        m = re.match(r"(\d+)x(\d+)", res.strip())
        if m:
            monitors.append((name.strip(), int(m.group(1)), int(m.group(2))))
    return monitors


def monitor_scales():
    """Map of monitor name -> scale factor, fetched once and cached by callers
    so the hot UI path never shells out to hyprctl per keystroke."""
    scales = {}
    try:
        for m in json.loads(run_out(["hyprctl", "-j", "monitors"])):
            scales[m["name"]] = m.get("scale") or 1.0
    except Exception:
        pass
    if not scales:
        scales = {n: sc for n, _, _, sc in _gdk_monitors() if n}
    return scales


def is_input_device(dev_id):
    return dev_id == "default_input" or dev_id.startswith("alsa_input")


def audio_arg(dev_id):
    return dev_id if dev_id in ("default_output", "default_input") else f"device:{dev_id}"


def pactl_source(dev_id):
    return "@DEFAULT_SOURCE@" if dev_id == "default_input" else dev_id


def get_source_volume(dev_id):
    m = re.search(r"(\d+)%", run_out(["pactl", "get-source-volume", pactl_source(dev_id)]))
    return int(m.group(1)) if m else None


def set_source_volume(dev_id, pct):
    subprocess.run(
        ["pactl", "set-source-volume", pactl_source(dev_id), f"{pct}%"], capture_output=True
    )
