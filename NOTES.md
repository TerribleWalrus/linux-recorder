# Screen Recorder — handoff notes

GTK4/libadwaita front-end for `gpu-screen-recorder`, built to replace OBS on this
machine. Written 2026-09-13.

## Files

Since the 2.0 refactor (2026-09-14) the code is a package, not one script. Entry
point stays `recorder_gui.py` so the launcher, desktop entry, and global hotkey
command don't change.

| Path | Purpose |
|---|---|
| `…/caelestia-recorder/recorder_gui.py` | Thin entry point (arg parse + GTK-free `--send` fast path) |
| `…/caelestia-recorder/caelestia_recorder/` | The application package (see module map below) |
| `…/caelestia-recorder/live_badge.qml` | Quickshell LIVE badge overlay |
| `~/.local/bin/caelestia-recorder` | Launcher (`python3 …/recorder_gui.py "$@"`) |
| `~/.local/share/applications/caelestia-recorder.desktop` | Desktop entry |
| `~/.config/caelestia-recorder-gui.json` | Saved settings |
| `~/.config/caelestia/cli.json` | caelestia CLI config (audio args for the shell keybind) |

Package modules (`caelestia_recorder/`):

| Module | Responsibility | Needs gi? |
|---|---|---|
| `config.py` | Constants, paths, `DEFAULTS`, atomic `load_settings`/`save_settings` | no |
| `ipc.py` | `send_control` — the socket client the `--send` hotkey path uses | no |
| `system.py` | subprocess queries: monitors, scales, audio devices, pactl volume | no |
| `hyprland.py` | `hypr_bind`/`unbind` (Lua-escaped, shell-quoted) + `accel_to_hypr` | yes |
| `control.py` | `ControlServer` — the Unix socket listener | yes (GLib) |
| `media.py` | `LevelMeter`, `LivePreview` | yes (GLib) |
| `cropwidget.py` | `CropArea` overlay widget | yes |
| `window.py` | `RecorderWindow` (the UI + recording control) | yes |
| `app.py` | `RecorderApp` + `main()` | yes |

`config`, `ipc`, `system` are deliberately gi-free so the `--send` hotkey path
resolves without loading GTK (verified: `gi` not in `sys.modules` on that path).

Run with `caelestia-recorder`, or launch "Screen Recorder".

## Why this exists

OBS recordings had badly broken audio: measured **160 dropouts totalling 22.8% of a
21s clip**, gaps up to 152ms, cutting mid-word. Root cause was **not** the mic.

OBS renders on the AMD 890M iGPU but was configured `RecEncoder=nvenc` (NVIDIA RTX
5060 dGPU). Different GPUs for render and encode means OBS can't use its
GPU-resident path — every log line shows `Not running on NVIDIA GPU, falling back
to non-texture encoder`, forcing a per-frame readback across GPUs. That stalls the
pipeline and OBS zero-fills the audio mix.

Proof: simultaneous direct captures (`pw-record` and `parecord`) from the same mic
at the same moment were **100% clean, zero dropouts**. gpu-screen-recorder using
VAAPI on the same GPU it renders on: **1 gap at t=0** (stream priming), 0.5%.

**OBS is still misconfigured.** If it's ever needed: Settings → Output → Recording →
Video Encoder → `FFmpeg VAAPI H.264`, and set Settings → Audio → Mic/Auxiliary
Audio → Disabled (two OBS sources were opening the same mic device).

## Hard-won system facts (verified, not guessed)

### Mic gain — do NOT use `amixer` directly

The internal mic (Realtek ALC285, card 3) had +20dB hardware boost stacked on maxed
capture gain, clipping in hardware before software could touch it.

PipeWire's alsa-card-profile layer presents **boost + capture as one combined
volume**, and recomputes the split whenever the device route reactivates. Direct
`amixer` writes are invisible to it and get silently overwritten — this reverted
three times before it was understood.

Set the level through PipeWire instead (`pactl set-source-volume`), which it
remembers. Measured mapping for this mic:

| PipeWire volume | Hardware boost | Capture |
|---|---|---|
| 100% | +30dB | max |
| 80% | +20dB | max |
| 60/50% | +10dB | max |
| **40%** | **off** | max |
| 30% | off | ~0dB |
| 20% | off | ~-12dB |

Currently set to **25%** → boost off, capture 23dB, peaks ~24% FS, no clipping.
Anything above 40% re-engages hardware boost and clips. The gain slider in the app
marks this threshold.

### Fractional scaling — logical vs physical coordinates

Display is 2880x1800 physical at scale 1.6667 → **1728x1080 logical**.

- `gpu-screen-recorder --list-monitors` reports **physical** (2880x1800)
- `-region WxH+X+Y` expects **logical** coordinates

The app reads logical geometry from `hyprctl` for this reason. Verified: an 864x540
logical region produces exactly 1440x900 physical output.

### Hyprland quirks

- **`no_screen_share` does not hide anything from this recorder.** It is a real,
  valid rule field (the Lua validator rejects invalid fields like `no_border`, so
  acceptance is meaningful), but gpu-screen-recorder captures the KMS scanout —
  the actual display output — which the compositor cannot filter. Tested with a
  magenta probe window: **1.26M magenta pixels still in the recording**. It also
  did not hide from `grim`. It presumably still applies to the portal screenshare
  path (Discord/Meet/Zoom) — *untested*, since that needs a portal dialog.
- **The dotfiles centre every floating window** (`~/.config/hypr/hyprland/rules.lua:46`,
  `match = { float = true, xwayland = false }, center = true`). A runtime
  `center = false` or `move` rule does **not** override it, and
  `hl.dsp.window.move` only acts on the focused window and only accepts
  direction/x+y without a window selector.
- Workarounds that do work: an **XWayland** window escapes that rule (it matches
  `xwayland = false`) and `move` then positions it exactly; or use layer-shell,
  which ignores window rules entirely. The badge uses layer-shell via Quickshell.
- `hyprctl keyword` does not work with this Lua config — use `hyprctl eval '<lua>'`.
  Probe valid rule fields by passing a bogus one; the error lists what's accepted.

### Dead ends — don't repeat these

- **rtkit was NOT the cause** of the dropouts. It genuinely wasn't installed and is
  fine to have, but installing it didn't fix anything. Restarting PipeWire to apply
  it broke the screen-capture portal and reset the mic gain, costing several rounds.
  If PipeWire is ever restarted, `xdg-desktop-portal` + `xdg-desktop-portal-hyprland`
  must be restarted too or OBS/portal capture goes black.
- **A full-screen transparent GTK4 overlay for the badge blanked the whole screen
  black.** GTK4 would not render it transparent; measured every pixel at (0,0,0).
  Scoped CSS worked in isolation but not in the app. Abandoned — do not retry.
- Naive dropout detection by relative RMS thresholds produces false positives on
  normal speech gaps. The reliable signal is **runs of bit-exact zero samples**,
  cross-checked against the surrounding level: a real dropout cuts into loud audio
  (~8-12% FS), whereas codec gating only ever zeroes the noise floor. 108 of 112
  gaps cut into loud speech, which is what made it conclusive.

## Architecture

- `LevelMeter` — `parec` at 16kHz mono, peak per 50ms chunk → level bar
- `LivePreview` — `gpu-screen-recorder -o /dev/stdout | ffmpeg → rawvideo rgb24`,
  read as fixed-size frames in a thread, pushed as `Gdk.MemoryTexture`. 30fps,
  480px wide, **FLV** container + `-keyint 0.5`, ffmpeg decoded with
  `-fflags nobuffer -flags low_delay -probesize 32 -analyzeduration 0`. Uses the
  *same capture path as recording*, so it's WYSIWYG. Pauses during recording so
  two GPU encoders never compete. See the 2026-09-14 low-latency section below.
- `CropArea` — `Gtk.DrawingArea` over the preview; drag to move, 8 handles to
  resize, dims outside the region. Rect stored in logical screen coords.
- `RecorderWindow` — header (record/pause/timer) + fixed preview card + info chips
  + `Adw.ViewStack` of Capture / Audio / Output pages.
- Badge — separate `qs -p live_badge.qml` process, `BADGE_CORNER` env var.
  Layer-shell overlay, `mask: Region {}` for click-through, QML blink animation.
  Stop = SIGTERM.

Recording stops with **SIGINT** (gsr finalises the file); SIGUSR2 pauses.

## State — tab rewrite VERIFIED end-to-end (2026-09-14)

Everything listed as unverified at the 2026-09-13 handoff has now been exercised
by driving the real widget callbacks on the live Wayland session (harness drove
`on_record_clicked` / `CropArea.on_drag_*` directly, not synthetic input events).

Verified working after the tab restructure:

- **Record → stop → save cycle.** Two real recordings. gsr starts, SIGINT stops it,
  `on_saved` fires, file lands on disk.
- **`set_locked()`** — all 7 lockable widgets go insensitive during recording and
  come back after. Crop expander correctly forced off while locked.
- **Save toast with "Play" action** — fires with the right label and a live callback.
- **Timer** — counts up, hides on reset; `pause_button` sensitivity flips correctly.
- **Badge** — spawns on record, dies on stop.
- **Crop drag** — move, edge clamping, `se`/`nw` resize (opposite corner stays
  anchored), `MIN_CROP` floor, `hit_test` corner/move zones, and `-region` args
  generation all produce exactly the expected values.
- Output validated with ffprobe: h264 2880x1800 + opus 48kHz stereo, duration
  matching wall clock. The 1728x1080 logical → 2880x1800 physical scaling
  documented above is confirmed correct in a real file.
- Audio checked with the zero-run method: **1 gap at t=0 only (stream priming)**,
  no dropouts. Matches the known-good gsr baseline.

### Bug found and fixed: zombie processes

Every cleanup path called `proc.kill()` **without a following `wait()`**, so any
child that didn't exit on the graceful signal within the timeout was killed but
never reaped. Found a real `[gpu-screen-reco] <defunct>` child on a running
instance. Fixed at all four sites — `LevelMeter.stop`, `LivePreview.stop`,
`hide_badge`, and the `finish()` thread in `stop_recording`. Re-ran the full cycle
after the fix: no zombies. Backup of the pre-fix file is
`recorder_gui.pre-reap-fix.bak.py`.

### Adaptive layout (2026-09-14)

The window used to have one layout: preview card on top, settings stack below.
That broke badly when the window got large. `Gtk.AspectFrame` derives its height
from its width, so at full-screen width the preview demanded ~500px+ of height and
squeezed the settings to nothing — measured 58px of stack height in a tiled
837x513 window, with the "Frame rate" row clipped off.

Now there are two layouts, driven by `Adw.Breakpoint` (libadwaita 1.9.3 here):

- **Wide (> 1000px):** preview left, fixed `SIDEBAR_WIDTH` (400px) settings column
  right, tab switcher inline at the top of that column, bottom switcher bar hidden.
  At 1728x1080 the preview gets 1298x978 and the stack gets the full 978.
- **Narrow (<= 1000px):** stacked as before, tab switcher back in the bottom bar,
  and the preview's *width* clamped via `Adw.Clamp` — which bounds its height
  through the aspect ratio. This is the trick that stops it swallowing the window;
  there is no max-height in GTK4.
- **Narrow and short (<= 620px tall):** same but a tighter preview clamp (340px),
  because the bottom bar plus header leave very little room. Stack height in that
  837x513 window went from 58px to 153px.

Gotcha: **only one breakpoint applies at a time** — the last matching one wins — so
the short-window breakpoint repeats every setter from the narrow one. `stacked_layout()`
exists to avoid that duplication drifting apart.

`F11` toggles fullscreen; `Escape` leaves it (and returns False otherwise, so it
stays available to dialogs).

Verified by screenshot in both layouts, and the crop and record tests were re-run
against the new geometry.

### Bug found and fixed: crop anchor drift

`CropArea.on_drag_update` truncated origin and size independently
(`int(sx), int(sy), int(sw), int(sh)`), so resizing from a corner moved the
*anchored* corner by up to a pixel per drag. Invisible at the old preview size,
obvious once the adaptive layout made the preview small (scale factor 5.1: a
`nw` drag that should have pinned the bottom-right at 900,800 landed at 899,799).
Now the edges are rounded and width/height derived from them, so the opposite
corner stays pinned exactly.

### Preview low-latency rewrite (2026-09-14)

The preview was `gpu-screen-recorder → mkv pipe → ffmpeg → rawvideo` at 15fps.
Measured on this machine (480x300 preview, `bench_preview.py`), the container was
the culprit: **Matroska batches frames into clusters and flushes them in bursts**,
so the pipe stalled 400–800ms at a time even though average throughput looked fine.

Three changes, each measured:

1. **`-c flv` instead of mkv.** FLV emits each frame's tag immediately. This alone
   collapsed frame jitter from ~800ms spikes to <65ms. Biggest single win.
2. **ffmpeg decode flags** `-fflags nobuffer -flags low_delay -probesize 32
   -analyzeduration 0` — skips the multi-second stream probe/analyze and stops
   input buffering.
3. **`-keyint 0.5`** (gsr default is 2.0s) — frequent keyframes so the decoder
   never waits on a distant reference. **`-fps` 15 → 30** for smoothness.

Measured result (warm gsr): first frame ~1.3s → **~0.8s**; steady interval bursty
→ **33ms avg, 62ms max, a clean 30fps**. Verified through the app's own
`LivePreview.start`/`on_frame` path, not just the raw pipe.

**Compromises (told to user):**
- **First preview after launching the app still takes ~3s.** That is gsr's KMS +
  GPU context cold-start, *not* the pipeline — a warm restart (after a recording,
  or switching monitors) is ~0.8s. The old code paid the same cold-start; these
  flags don't touch it and can't. The real recording pays it too.
- **30fps ≈ 2× the decode work of 15fps**, but ffmpeg decode+scale of a 480px
  feed measured ~1% CPU, and the gsr GPU encode of a feed this small is dominated
  by fixed overhead — no measurable increase. Not overbearing.
- **FLV is H264-only.** The preview already hardcoded `-k h264`, so no loss. The
  preview codec was never tied to the recording codec.
- `-keyint 0.5` raises preview bitrate (more keyframes), but the stream is piped
  locally and discarded, never written — zero real cost.

### QoL: gain lock + configurable keybindings (2026-09-14)

- **Gain lock.** A lock toggle sits next to the mic gain slider (Audio page). When
  on, the slider goes insensitive so the carefully-tuned level (just under the
  hardware-boost threshold — see the mic-gain section) can't be nudged by accident.
  Persists as `gain_locked`. Verified: toggle flips `gain_scale` sensitivity and
  the lock/unlock icon.
- **Configurable keybindings.** Shortcuts were hardcoded (Ctrl+R / F11 / Escape).
  Now `KEYBIND_ACTIONS` drives a rebuildable `ShortcutController` (MANAGED scope)
  for record, pause, toggle-preview, and fullscreen. A "Keyboard shortcuts" group
  on the Output page lets you rebind each (click → press combo; Esc cancels,
  Backspace clears) or reset to defaults; binds persist as `keybinds`. Binding a
  combo already in use frees its previous owner. Record/pause button tooltips show
  the live accelerator. **Escape-leaves-fullscreen is intentionally fixed** (not
  rebindable) so it stays free for dialogs. Verified end-to-end (15 driven checks:
  rebind, dedup, clear, reset, controller reinstall).
  - Note: MANAGED-scope shortcuts fire regardless of focus, so a *plain-letter*
    bind could swallow typing in the entry fields. The UI recommends modifier
    combos; defaults all use Ctrl or F11.

### Global hotkey + capture modes (2026-09-14)

**System-wide record/stop hotkey.** Wayland forbids an app from grabbing a global
key, so the app can't do it directly. Instead:

- The app listens on a Unix control socket (`$XDG_RUNTIME_DIR/caelestia-recorder.sock`).
  A background thread accepts one-line commands (`toggle`/`start`/`stop`/`pause`)
  and dispatches them on the GLib main loop.
- `recorder_gui.py --send <cmd>` is a tiny client (no GTK) that pokes the socket
  and exits; it's a no-op (exit 1) when the app is down.
- On launch the app registers a Hyprland bind → `python … --send toggle`; on exit
  it unbinds. So the hotkey is **live only while the app runs**, per the requirement.
- Registration must use `hyprctl eval` + the `hl` Lua API — `hyprctl keyword bind`
  is rejected by this config's non-legacy parser (same root cause as the window-rule
  note above). API: `hl.bind("SUPER + CTRL + R", hl.dsp.exec_cmd("…"))` and
  `hl.unbind("…")`. **Re-binding the same key stacks**, so `hypr_bind` unbinds first.
- Default combo **SUPER+CTRL+R** (the R-with-modifier combos `CTRL+ALT+R`,
  `SUPER+ALT+R`, `SUPER+SHIFT+ALT+R` are already taken by caelestia's own recorder —
  don't reuse them or the bind fires both). Rebindable in-app (Output → System-wide
  hotkey); GTK accelerators are converted to Hyprland syntax by `accel_to_hypr`.

The in-window `ShortcutController` binds still exist and only fire when the window
is focused — the global hotkey is the unfocused path.

**Capture modes** (Capture page → "Capture" selector), replacing the old crop
switch:

- **Entire screen (monitor)** — `-w <monitor>`; the Display selector picks which.
- **Window / application** — `-w portal` (+ `-restore-portal-session yes` when
  "Remember the chosen window" is on). This is the **only** way to capture a single
  window on Wayland; gsr's `window`/`focused` modes are X11-only here (confirmed via
  `--list-capture-options`: only `eDP-2`, `region`, `/dev/video0`, `portal`).
- **Region** — `-w region -region WxH+X+Y`; the existing crop rectangle/drag UI.

"Per desktop" has no gsr primitive — a Hyprland workspace can't be captured apart
from its monitor, so it maps to per-monitor (= entire screen on this single-display
laptop). Live preview runs off the monitor for screen/region; **window mode turns
the monitor preview off** (a portal feed would need its own picker) and shows the
placeholder. Old `crop_enabled` settings migrate to `capture_mode="region"`.

Verified in one driven run (17 checks): all three modes emit correct `-w` args;
the Hyprland bind registers on init, rebinds cleanly, clears on disable and on
`on_close`; and a real record→stop cycle driven entirely through `--send toggle`
saved a file. No leaked binds, socket, or processes afterward.

**Compromises / caveats (told to user):**
- The **portal picker dialog itself is still untested interactively** — the arg
  path and session-restore flag are wired and the process starts, but nobody has
  clicked through the real xdg-desktop-portal window-picker yet (matches the
  pre-existing "portal path untested" note).
- Window mode has **no live preview** (portal can't be previewed without invoking
  the picker). WYSIWYG holds for screen and region only.
- The global hotkey depends on `hyprctl`; the UI disables that section and says so
  if `hyprctl` isn't found. A hard crash (no `on_close`) would leave a stale bind
  (harmless — it just calls `--send toggle`, a no-op while the app is down) and a
  stale socket file (cleared on next launch).

### 2.0 refactor + audit bug fixes (2026-09-14)

Split the 1891-line monolith into the package above and fixed every bug from the
full audit. Behavior is otherwise unchanged; verified by a 26-check harness that
drives the real widgets (capture modes, hotkey lifecycle, keybinds, gain lock,
control-socket record cycle) plus a live end-to-end record via the entry point.

Bugs fixed:

- **C1 — window-mode preview leak.** `resume_preview` and `on_preview_toggled`
  used to call `start_preview()` without the window-mode guard, so a monitor
  preview appeared after a window-mode recording or when toggling preview on in
  window mode. Now a single `_preview_allowed()` / `refresh_preview()` pair gates
  every start site.
- **R1 — settings could be wiped by a bad write.** `save_settings` now writes a
  temp file and `os.replace`s it (atomic), so a crash mid-write can't truncate the
  file and silently reset everything to defaults. Writes are also **debounced**
  (`schedule_save`, 400ms) so dragging a spinner no longer rewrites the file every
  step; `on_close` flushes.
- **P1 — subprocess per keystroke.** `update_chips` shelled `hyprctl -j monitors`
  on every settings change. Monitor scales are now fetched once at startup
  (`system.monitor_scales`) and cached.
- **P2 — spurious volume write.** `start_meter` set the gain slider
  programmatically, firing `on_gain_changed` → a redundant `pactl` write. Guarded
  with `_syncing_gain`.
- **X1 — control-socket teardown race.** `_control_loop` now holds a local socket
  reference instead of dereferencing `self._sock`, which `stop()` may null concurrently.
- **M1 — hotkey command escaping.** The `--send` command is `shlex.quote`d per
  argument and Lua-escaped, so a space/quote in the install path can't break the
  Hyprland bind.
- **M3 — deprecated dialog.** `Adw.MessageDialog` → `Adw.AlertDialog`.
- **0-MB display.** `format_size` now shows KB under 1 MB instead of "0 MB".

Perf wins beyond the fixes: the `--send` hotkey path never imports GTK (measurably
faster keypress round-trip); the settings hot path no longer shells out or writes
on every change.

Backup of the pre-refactor monolith: `recorder_gui.pre-refactor.bak.py`.

### Second audit pass — polish fixes (2026-09-14)

A follow-up audit of the package found no functional bugs; these five minor items
were fixed anyway:

- **A1** — removed a dead `size` variable in `on_saved` (and its extra `stat()`s).
- **A2** — `config.save_settings` `chmod`s the temp file to 0644 before the
  atomic replace (mkstemp defaults to 0600), keeping the usual config-file mode.
- **A3** — `apply_global_hotkey` now reconciles the Hyprland bind on a **worker
  thread** (each `hyprctl eval` is a subprocess that was stalling the UI). A lock
  serializes reconciles; `_closing` forces the final state to unbound so a
  shutdown can't race an in-flight rebind into leaving a stale bind.
- **A4** — hitting **Record no longer freezes the UI** (~300ms measured). The
  preview teardown runs on a worker thread (`start_recording` → worker →
  `_begin_recording` on the main loop); a `_starting` guard blocks re-entrancy,
  and the record button is disabled during the ~300ms handoff. The invariant is
  preserved: the recording encoder still starts only after the preview encoder
  has fully released (no two GPU encoders at once).
- **A5** — SIGINT/SIGTERM handlers are now registered **once** in
  `RecorderApp.do_startup` (calling the active window's `on_close` then quitting),
  instead of per-window in `RecorderWindow.__init__`.

The other preview-stop paths (switching to window mode, toggling preview off)
still tear down synchronously — that's ~300ms on a deliberate, non-time-critical
action, not worth the added async complexity.

### Still unverified

- **Badge click-through.** It uses an empty input region (`mask: Region {}`) but
  nobody has confirmed interactively that clicks actually pass through to the
  window underneath. Needs a human clicking on it.
- **Pause/resume (SIGUSR2)** was never exercised in a real recording — the timer's
  paused branch is untested against gsr's actual behaviour.

### Minor, not fixed

- ~~`on_saved` shows "0 MB" under 500KB~~ — fixed in 2.0 (`format_size` shows KB).
- Mic is currently at **30%** PipeWire volume, not the 25% documented above. Still
  below the 40% hardware-boost threshold, so no clipping — a 6s test peaked at
  72.7% FS, clean.

### Backups

- `recorder_gui.pre-tabs.bak.py` — before the tab restructure (durable copy; the
  old note pointed at a `/tmp` path that does not survive).
- `recorder_gui.pre-reap-fix.bak.py` — before the zombie-reaping fix.
- `recorder_gui.pre-preview-qol.bak.py` — before the preview low-latency rewrite
  and the gain-lock / keybindings QoL work.
- `recorder_gui.pre-refactor.bak.py` — the last single-file version, before the
  2.0 package split and audit fixes.
