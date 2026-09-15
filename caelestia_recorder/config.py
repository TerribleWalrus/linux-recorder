"""Constants, paths, defaults, and settings persistence.

Deliberately free of any GTK/gi import so the lightweight ``--send`` client
path (and unit tests) can load it without pulling in libadwaita.
"""

import json
import os
import shutil
import tempfile
from pathlib import Path

APP_ID = "org.caelestia.RecorderGui"

GSR = shutil.which("gpu-screen-recorder") or str(Path.home() / ".local/bin/gpu-screen-recorder")

# The package lives inside the app directory; the entry script and the badge QML
# sit next to it. Derive both from here so a move of the whole folder still works.
PACKAGE_DIR = Path(__file__).resolve().parent
APP_DIR = PACKAGE_DIR.parent
ENTRY_SCRIPT = APP_DIR / "recorder_gui.py"
BADGE_QML = APP_DIR / "live_badge.qml"

SETTINGS_PATH = Path.home() / ".config" / "caelestia-recorder-gui.json"
CAELESTIA_CLI = Path.home() / ".config" / "caelestia" / "cli.json"

RUNTIME_DIR = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))
CONTROL_SOCK = RUNTIME_DIR / "caelestia-recorder.sock"
PREVIEW_LOG = RUNTIME_DIR / "recorder-preview.log"

VIDEO_CODECS = ["auto", "h264", "hevc", "av1", "vp8", "vp9", "hevc_10bit", "av1_10bit"]
QUALITIES = ["medium", "high", "very_high", "ultra"]
BITRATE_MODES = ["auto", "qp", "vbr", "cbr"]
FRAMERATE_MODES = ["vfr", "cfr", "content"]
AUDIO_CODECS = ["opus", "aac"]
CONTAINERS = ["mp4", "mkv"]

PREVIEW_WIDTH = 480
PREVIEW_FPS = 30
PREVIEW_KEYINT = 0.5  # seconds; frequent keyframes keep pipe latency low

SIDEBAR_WIDTH = 400
NARROW_BREAKPOINT = 1000
NARROW_PREVIEW_MAX = 520
SHORT_BREAKPOINT = 620
SHORT_PREVIEW_MAX = 340
HANDLE = 14
MIN_CROP = 64

BADGE_W = 110
BADGE_H = 40
BADGE_MARGIN = 24
BADGE_CORNERS = ["top-right", "top-left", "bottom-right", "bottom-left"]

# Coalesce rapid settings changes into one disk write this many ms after the
# last change, instead of writing on every keystroke.
SAVE_DEBOUNCE_MS = 400

# Capture targets that actually work on Wayland/Hyprland with gpu-screen-recorder.
# 'window'/'focused' are X11-only, so a specific application is captured through
# the xdg-desktop-portal picker instead. 'region' reuses the crop rectangle.
CAPTURE_MODES = ["screen", "window", "region"]
CAPTURE_LABELS = {
    "screen": "Entire screen (monitor)",
    "window": "Window / application",
    "region": "Region",
}

# (action id, label, default accelerator). Rebuilt into a ShortcutController;
# rebindable in the Output page. Modifier combos are recommended so a binding
# can't swallow ordinary typing in the entry fields.
KEYBIND_ACTIONS = [
    ("record", "Start / stop recording", "<Control>r"),
    ("pause", "Pause / resume", "<Control>p"),
    ("toggle_preview", "Toggle live preview", "<Control>l"),
    ("fullscreen", "Toggle fullscreen", "F11"),
]
DEFAULT_KEYBINDS = {action: accel for action, _label, accel in KEYBIND_ACTIONS}

DEFAULTS = {
    "target": "",
    "crop_enabled": False,
    "crop": None,
    "fps": 60,
    "audio_devices": [],
    "merge_audio": True,
    "video_codec": "auto",
    "quality": "very_high",
    "bitrate_mode": "auto",
    "framerate_mode": "vfr",
    "audio_codec": "opus",
    "audio_bitrate": 0,
    "container": "mp4",
    "output_dir": str(Path.home() / "Videos"),
    "cursor": True,
    "preview": True,
    "badge": True,
    "badge_corner": "top-right",
    "gain_locked": False,
    "keybinds": {},
    "capture_mode": "screen",
    "portal_restore": True,
    "global_hotkey": "<Super><Control>r",
    "global_hotkey_enabled": True,
}


def load_settings():
    """Return DEFAULTS merged with the on-disk settings (defaults on any error)."""
    data = dict(DEFAULTS)
    loaded = {}
    try:
        parsed = json.loads(SETTINGS_PATH.read_text())
        if isinstance(parsed, dict):
            loaded = parsed
            data.update(parsed)
    except Exception:
        pass
    # Migrate the old boolean crop toggle into the three-way capture mode.
    if "capture_mode" not in loaded and data.get("crop_enabled"):
        data["capture_mode"] = "region"
    return data


def save_settings(data):
    """Atomically persist settings: write a temp file, then rename over the target.

    A crash mid-write can't truncate the real file, so a bad write never silently
    resets every setting to defaults.
    """
    tmp = None
    try:
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(SETTINGS_PATH.parent), prefix=".rec-", suffix=".tmp")
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(data, indent=2) + "\n")
        os.chmod(tmp, 0o644)  # mkstemp is 0600; keep the usual config-file mode
        os.replace(tmp, SETTINGS_PATH)
        tmp = None
    except Exception:
        pass
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
