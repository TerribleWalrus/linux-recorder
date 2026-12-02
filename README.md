# linux-recorder

A GTK4 / libadwaita front-end for [gpu-screen-recorder](https://git.dec05eba.com/gpu-screen-recorder/about/)
on Wayland. Built as a lightweight replacement for OBS for straightforward screen
recording: pick a target, check your mic level, hit record.

![tabs: Capture / Audio / Output](#)

## Features

- **Three capture modes** — entire monitor, a specific window/application (via the
  desktop portal), or a dragged region.
- **Live preview** that uses the *same capture path as the recording*, so it's
  WYSIWYG. Low-latency pipeline (~30 fps, sub-50 ms jitter).
- **Crop editor** — drag the rectangle and its handles directly on the preview.
- **Microphone level meter** with a gain slider and a lock to prevent accidental changes.
- **System-wide record/stop hotkey** (Hyprland), registered only while the app runs.
- **Rebindable in-window shortcuts**, a floating LIVE badge, and a command preview
  showing the exact `gpu-screen-recorder` invocation.

## Requirements

**Compositor: Hyprland.** This is the real constraint — see [Limitations](#limitations).

| Dependency | Purpose |
|---|---|
| `gpu-screen-recorder` | the actual encoder (required) |
| `ffmpeg` | decodes the preview stream (required) |
| Python 3 + PyGObject, GTK4, libadwaita | the UI (required) |
| `pactl` / `parec` (pipewire-pulse or pulseaudio-utils) | audio devices + level meter |
| `slurp` | optional — "Select on screen" region picker |
| `quickshell` (`qs`) | optional — the floating LIVE badge |

### Arch

```bash
sudo pacman -S python-gobject gtk4 libadwaita ffmpeg slurp libpulse
# gpu-screen-recorder and quickshell are on the AUR:
# yay -S gpu-screen-recorder quickshell
```

### Fedora

```bash
sudo dnf install python3-gobject gtk4 libadwaita slurp pipewire-pulseaudio
# ffmpeg needs RPM Fusion:
sudo dnf install ffmpeg
# gpu-screen-recorder is not in Fedora repos — use the COPR build.
```

> **Note:** prefer a *native* gpu-screen-recorder build over the Flatpak. The preview
> pipes `-o /dev/stdout` into ffmpeg, which the Flatpak sandbox makes awkward, and the
> app locates the binary with `which`.

## Install

```bash
git clone https://github.com/TerribleWalrus/linux-recorder.git ~/.local/share/linux-recorder
```

Run it directly:

```bash
python3 ~/.local/share/linux-recorder/recorder_gui.py
```

Optionally add a launcher on your `PATH`:

```bash
printf '#!/bin/sh\nexec python3 "$HOME/.local/share/linux-recorder/recorder_gui.py" "$@"\n' \
  > ~/.local/bin/linux-recorder && chmod +x ~/.local/bin/linux-recorder
```

## Usage

Pick a capture mode on the **Capture** tab, choose your audio sources and set your
level on **Audio**, then set the destination and format on **Output**. Hit **Record**.

The **Output** tab also holds the shortcut settings:

- **System-wide hotkey** (default `Super+Ctrl+R`) — starts/stops from any window. It is
  registered with Hyprland when the app launches and removed when it exits, so it
  never lingers.
- **In-window shortcuts** — record, pause, toggle preview, fullscreen. All rebindable.

Settings are stored in `~/.config/caelestia-recorder-gui.json`.

## Limitations

- **Hyprland gets the full feature set.** `hyprctl` provides monitor geometry and the
  automatic global hotkey. On other compositors (e.g. MangoWM) monitor geometry comes
  from GTK instead, and the hotkey is not registered automatically: the Output tab
  shows the command to bind yourself, e.g. in `~/.config/mango/config.conf`:
  `bind=SUPER+CTRL,r,spawn_shell,python3 /path/to/recorder_gui.py --send toggle`.
  **MangoWM support is untested** — written from its docs without a mango session
  to run it in. Check crop/region coordinates under fractional scaling, and the
  bind syntax against `mmsg`/the mango docs for your version.
- **The "boost" mark at 40% on the gain slider is hardware-specific.** It was
  calibrated for a Realtek ALC285 where anything above ~40% re-engages a hardware
  mic boost that clips. On other hardware that threshold will differ — treat the
  mark as a hint, not a rule, and trust the level meter.
- **Window capture goes through the xdg-desktop-portal picker**, because
  gpu-screen-recorder's direct window capture is X11-only.
- The preview is disabled in window-capture mode (a portal feed can't be previewed
  without invoking the picker again).
- The **"Apply audio setup to caelestia"** button on the Output tab writes to
  `~/.config/caelestia/cli.json`; it's only useful if you run the caelestia shell.

## Development notes

`NOTES.md` is a detailed engineering log — why the architecture is the way it is,
measured results, and a list of dead ends worth not repeating. Worth reading before
changing the capture or audio paths.

## License

[MIT](LICENSE) — do what you like with it, no warranty.
