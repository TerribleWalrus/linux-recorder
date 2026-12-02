"""The main recorder window and application."""

import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk  # noqa: E402

from . import config as C
from .config import (
    AUDIO_CODECS, BADGE_CORNERS, BADGE_QML, BITRATE_MODES, CAELESTIA_CLI,
    CAPTURE_LABELS, CAPTURE_MODES, CONTAINERS, DEFAULT_KEYBINDS, ENTRY_SCRIPT,
    FRAMERATE_MODES, GSR, KEYBIND_ACTIONS, NARROW_BREAKPOINT, NARROW_PREVIEW_MAX,
    PREVIEW_FPS, QUALITIES, SHORT_BREAKPOINT, SHORT_PREVIEW_MAX, SIDEBAR_WIDTH,
    VIDEO_CODECS,
)
from .control import ControlServer
from .cropwidget import CropArea
from .hyprland import accel_to_hypr, build_command, hypr_bind, hypr_unbind
from .media import LevelMeter, LivePreview
from .system import (
    audio_arg, get_source_volume, is_input_device, list_audio_devices,
    list_monitors, monitor_scales, set_source_volume,
)


class RecorderWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Screen Recorder", default_width=660, default_height=880)

        self.settings = C.load_settings()

        self.proc = None
        self.paused = False
        self.elapsed = 0
        self.timer_id = None
        self.current_output = None
        self.last_output = None
        self.device_switches = {}
        self.syncing_crop = False
        self.badge = None
        self._syncing_gain = False
        self._save_source = None
        self._starting = False
        self._closing = False

        self.keybinds = dict(DEFAULT_KEYBINDS)
        self.keybinds.update(self.settings.get("keybinds", {}))
        self.shortcut_controller = None
        self.keybind_rows = {}

        self.global_hotkey = self.settings.get("global_hotkey", "<Super><Control>r")
        self.global_hotkey_enabled = self.settings.get("global_hotkey_enabled", True)
        self._registered_hypr_key = None
        self._hotkey_lock = threading.Lock()
        self.control = ControlServer(self.handle_remote_command)

        self.monitors = list_monitors() or [("unknown", 1920, 1080)]
        self.monitor_scales = monitor_scales()
        self.devices = list_audio_devices()
        self.crop = self.settings.get("crop")

        self.meter = LevelMeter(self.on_level)
        self.preview = LivePreview(self.on_frame)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()

        self.record_button = Gtk.Button()
        self.record_button.set_child(
            Adw.ButtonContent(icon_name="media-record-symbolic", label="Record")
        )
        self.record_button.add_css_class("suggested-action")
        self.record_button.add_css_class("pill")
        self.record_button.connect("clicked", self.on_record_clicked)
        header.pack_start(self.record_button)

        self.pause_button = Gtk.Button(icon_name="media-playback-pause-symbolic", sensitive=False)
        self.pause_button.add_css_class("circular")
        self.pause_button.connect("clicked", self.on_pause_clicked)
        header.pack_start(self.pause_button)

        self.window_title = Adw.WindowTitle(title="Screen Recorder", subtitle="Ready")
        header.set_title_widget(self.window_title)

        self.timer_label = Gtk.Label(label="00:00")
        self.timer_label.add_css_class("numeric")
        self.timer_label.add_css_class("heading")
        self.timer_label.set_visible(False)
        header.pack_end(self.timer_label)

        toolbar.add_top_bar(header)

        preview_pane = self.build_preview_card()

        self.stack = Adw.ViewStack(vexpand=True)
        self.stack.add_titled_with_icon(
            self.wrap_page(self.build_capture_page()), "capture", "Capture", "video-display-symbolic"
        )
        self.stack.add_titled_with_icon(
            self.wrap_page(self.build_audio_page()), "audio", "Audio", "audio-input-microphone-symbolic"
        )
        self.stack.add_titled_with_icon(
            self.wrap_page(self.build_output_page()), "output", "Output", "folder-videos-symbolic"
        )

        # Wide layout puts the tab switcher at the top of the settings column;
        # the narrow layout hides it and reveals the bottom bar instead.
        self.inline_switcher = Adw.ViewSwitcher(
            stack=self.stack, policy=Adw.ViewSwitcherPolicy.WIDE
        )
        self.switcher_holder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.switcher_holder.set_margin_top(10)
        self.switcher_holder.set_margin_bottom(2)
        self.switcher_holder.set_margin_start(12)
        self.switcher_holder.set_margin_end(12)
        self.switcher_holder.append(self.inline_switcher)

        self.sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.sidebar.append(self.switcher_holder)
        self.sidebar.append(self.stack)
        self.sidebar.set_size_request(SIDEBAR_WIDTH, -1)

        self.split = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)

        self.main_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.main_box.append(preview_pane)
        self.main_box.append(self.split)
        self.main_box.append(self.sidebar)

        self.switcher_bar = Adw.ViewSwitcherBar(stack=self.stack, reveal=False)

        toolbar.set_content(self.main_box)
        toolbar.add_bottom_bar(self.switcher_bar)

        self.toasts = Adw.ToastOverlay()
        self.toasts.set_child(toolbar)
        self.set_content(self.toasts)

        self.rebuild_shortcuts()

        # Below this width the preview and the settings stack instead of sitting
        # side by side, and the tab switcher moves to the bottom bar.
        def stacked_layout(condition, preview_max):
            bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse(condition))
            for obj, prop, value in (
                (self.main_box, "orientation", Gtk.Orientation.VERTICAL),
                (self.split, "orientation", Gtk.Orientation.HORIZONTAL),
                (self.preview_clamp, "maximum-size", preview_max),
                (self.preview_clamp, "vexpand", False),
                (self.preview_pane, "vexpand", False),
                (self.sidebar, "width-request", -1),
                (self.switcher_holder, "visible", False),
                (self.switcher_bar, "reveal", True),
            ):
                bp.add_setter(obj, prop, value)
            self.add_breakpoint(bp)

        # Only one breakpoint applies at a time — the last matching one wins —
        # so the short-window variant comes second and repeats every setter.
        stacked_layout(f"max-width: {NARROW_BREAKPOINT}px", NARROW_PREVIEW_MAX)
        stacked_layout(
            f"max-width: {NARROW_BREAKPOINT}px and max-height: {SHORT_BREAKPOINT}px",
            SHORT_PREVIEW_MAX,
        )

        self.lockable = [
            self.target_row, self.fps_row, self.cursor_row, self.capture_row,
            self.audio_expander, self.merge_row, self.container_row,
        ]

        self.connect("close-request", self.on_close)
        if self.crop is None:
            self.reset_crop()
        self.sync_crop_rows()
        self.update_crop_sensitivity()
        self.refresh_command()
        self.start_meter()
        self.refresh_preview(restart=True)

        self.control.start()
        self.apply_global_hotkey()

    def wrap_page(self, page):
        return Gtk.ScrolledWindow(child=page, vexpand=True)

    # ---------- settings persistence ----------

    def settings_snapshot(self):
        mon = self.current_monitor()
        return {
            "target": mon[0],
            "capture_mode": self.capture_mode(),
            "crop_enabled": self.crop_enabled(),
            "portal_restore": self.portal_restore_row.get_active(),
            "crop": self.crop,
            "fps": int(self.fps_row.get_value()),
            "audio_devices": self.selected_devices(),
            "merge_audio": self.merge_row.get_active(),
            "video_codec": self.combo_value(self.codec_row, VIDEO_CODECS),
            "quality": self.combo_value(self.quality_row, QUALITIES),
            "bitrate_mode": self.combo_value(self.bitrate_row, BITRATE_MODES),
            "framerate_mode": self.combo_value(self.framerate_row, FRAMERATE_MODES),
            "audio_codec": self.combo_value(self.acodec_row, AUDIO_CODECS),
            "audio_bitrate": int(self.abitrate_row.get_value()),
            "container": self.combo_value(self.container_row, CONTAINERS),
            "output_dir": self.dir_row.get_text(),
            "cursor": self.cursor_row.get_active(),
            "preview": self.preview_row.get_active(),
            "badge": self.badge_row.get_active(),
            "badge_corner": self.combo_value(self.badge_corner_row, BADGE_CORNERS),
            "gain_locked": self.gain_lock.get_active(),
            "keybinds": self.keybinds,
            "global_hotkey": self.global_hotkey,
            "global_hotkey_enabled": self.global_hotkey_enabled,
        }

    def save_settings(self):
        """Write settings now (atomic)."""
        self.settings.update(self.settings_snapshot())
        C.save_settings(self.settings)

    def schedule_save(self):
        """Coalesce bursts of changes into a single debounced disk write."""
        if self._save_source is not None:
            GLib.source_remove(self._save_source)
        self._save_source = GLib.timeout_add(C.SAVE_DEBOUNCE_MS, self._save_now)

    def _save_now(self):
        self._save_source = None
        self.save_settings()
        return False

    def flush_save(self):
        if self._save_source is not None:
            GLib.source_remove(self._save_source)
            self._save_source = None
        self.save_settings()

    # ---------- shortcuts ----------

    def accel_label(self, action):
        accel = self.keybinds.get(action)
        if not accel:
            return ""
        ok, keyval, mods = Gtk.accelerator_parse(accel)
        return Gtk.accelerator_get_label(keyval, mods) if ok else accel

    def keybind_callable(self, action):
        return {
            "record": lambda: self.on_record_clicked(None),
            "pause": lambda: self.on_pause_clicked(None),
            "toggle_preview": self.toggle_preview_shortcut,
            "fullscreen": self.toggle_fullscreen,
        }.get(action)

    def toggle_preview_shortcut(self):
        self.preview_row.set_active(not self.preview_row.get_active())
        return True

    def rebuild_shortcuts(self):
        """(Re)install the ShortcutController from self.keybinds."""
        if self.shortcut_controller is not None:
            self.remove_controller(self.shortcut_controller)
        sc = Gtk.ShortcutController()
        sc.set_scope(Gtk.ShortcutScope.MANAGED)
        for action, accel in self.keybinds.items():
            fn = self.keybind_callable(action)
            if not fn or not accel:
                continue
            trigger = Gtk.ShortcutTrigger.parse_string(accel)
            if trigger is None:
                continue
            sc.add_shortcut(
                Gtk.Shortcut(
                    trigger=trigger,
                    action=Gtk.CallbackAction.new(lambda *_a, fn=fn: (fn(), True)[1]),
                )
            )
        # Escape always leaves fullscreen; returns False otherwise so it stays
        # available to dialogs. Not user-rebindable on purpose.
        sc.add_shortcut(
            Gtk.Shortcut(
                trigger=Gtk.ShortcutTrigger.parse_string("Escape"),
                action=Gtk.CallbackAction.new(lambda *_: self.leave_fullscreen()),
            )
        )
        self.add_controller(sc)
        self.shortcut_controller = sc
        self.refresh_shortcut_tooltips()

    def refresh_shortcut_tooltips(self):
        rec = self.accel_label("record")
        verb = "Stop" if self.proc else "Start"
        self.record_button.set_tooltip_text(f"{verb} recording" + (f" ({rec})" if rec else ""))
        pause = self.accel_label("pause")
        self.pause_button.set_tooltip_text("Pause / resume" + (f" ({pause})" if pause else ""))

    # ---------- global hotkey (Hyprland bind -> control socket) ----------

    def handle_remote_command(self, cmd):
        if cmd == "toggle":
            self.on_record_clicked(None)
        elif cmd == "start" and not self.proc:
            self.start_recording()
        elif cmd == "stop" and self.proc:
            self.stop_recording()
        elif cmd == "pause":
            self.on_pause_clicked(None)
        return False

    def apply_global_hotkey(self):
        """Reconcile the Hyprland bind to the current setting, off the UI thread.

        Each `hyprctl eval` is a subprocess; running them inline stalled the UI.
        A lock serializes reconciles so overlapping toggles/rebinds can't race,
        and `_closing` forces the final state to unbound during shutdown.
        """
        desired = None
        if self.global_hotkey_enabled and self.global_hotkey:
            desired = accel_to_hypr(self.global_hotkey)
        threading.Thread(target=self._reconcile_hotkey, args=(desired,), daemon=True).start()

    def _reconcile_hotkey(self, desired):
        with self._hotkey_lock:
            if self._closing:
                desired = None
            current = self._registered_hypr_key
            if current == desired:
                return
            if current:
                hypr_unbind(current)
                self._registered_hypr_key = None
            if desired:
                cmd = build_command([sys.executable, ENTRY_SCRIPT, "--send", "toggle"])
                if hypr_bind(desired, cmd):
                    self._registered_hypr_key = desired

    def clear_global_hotkey_sync(self):
        """Synchronously drop the bind at shutdown (blocks briefly, which is fine
        when closing) and prevent any in-flight reconcile from re-adding it."""
        self._closing = True
        self._reconcile_hotkey(None)

    def toggle_fullscreen(self):
        self.unfullscreen() if self.is_fullscreen() else self.fullscreen()
        return True

    def leave_fullscreen(self):
        """Escape only acts when fullscreen, so it stays free for dialogs."""
        if not self.is_fullscreen():
            return False
        self.unfullscreen()
        return True

    def current_monitor(self):
        sel = self.target_row.get_selected() if hasattr(self, "target_row") else 0
        return self.monitors[min(sel, len(self.monitors) - 1)]

    def capture_mode(self):
        if not hasattr(self, "capture_row"):
            return "screen"
        return CAPTURE_MODES[self.capture_row.get_selected()]

    def crop_enabled(self):
        return self.capture_mode() == "region"

    def set_status(self, text):
        self.window_title.set_subtitle(text)

    def toast(self, text, action=None, callback=None):
        t = Adw.Toast(title=text, timeout=5)
        if action and callback:
            t.set_button_label(action)
            t.connect("button-clicked", lambda *_: callback())
        self.toasts.add_toast(t)

    # ---------- preview card ----------

    def build_preview_card(self):
        self.preview_picture = Gtk.Picture()
        self.preview_picture.set_content_fit(Gtk.ContentFit.FILL)

        self.preview_placeholder = Gtk.Label(label="Live preview is off")
        self.preview_placeholder.add_css_class("dim-label")

        self.preview_stack = Gtk.Stack()
        self.preview_stack.add_named(self.preview_picture, "video")
        self.preview_stack.add_named(self.preview_placeholder, "off")

        self.crop_area = CropArea(self)

        overlay = Gtk.Overlay()
        overlay.set_child(self.preview_stack)
        overlay.add_overlay(self.crop_area)

        mon = self.monitors[0]
        self.aspect = Gtk.AspectFrame(ratio=mon[1] / mon[2], obey_child=False)
        self.aspect.set_child(overlay)
        self.aspect.set_size_request(-1, 200)

        frame = Gtk.Frame()
        frame.set_child(self.aspect)
        frame.add_css_class("view")
        frame.add_css_class("card")
        frame.set_hexpand(True)
        frame.set_vexpand(True)

        # The AspectFrame derives its height from its width, so an unbounded
        # width makes the preview swallow the window. In the wide layout the
        # side column bounds it; when stacked vertically the breakpoint clamps
        # the width instead, which bounds the height through the ratio.
        self.preview_clamp = Adw.Clamp(maximum_size=100000, child=frame)
        self.preview_clamp.set_vexpand(True)

        self.chips = Gtk.Label(xalign=0)
        self.chips.add_css_class("dim-label")
        self.chips.add_css_class("caption")
        self.chips.set_wrap(True)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(12)
        box.set_margin_bottom(8)
        box.set_margin_start(12)
        box.set_margin_end(12)
        box.append(self.preview_clamp)
        box.append(self.chips)
        box.set_hexpand(True)
        box.set_vexpand(True)
        self.preview_pane = box
        return box

    def update_chips(self):
        mon = self.current_monitor()
        mode = self.capture_mode()

        devices = self.selected_devices()
        if not devices:
            audio = "no audio"
        elif len(devices) == 1:
            audio = "1 source"
        else:
            audio = f"{len(devices)} sources"

        fps = int(self.fps_row.get_value())

        if mode == "window":
            self.chips.set_label(f"window / application (portal)  ·  {fps} fps  ·  {audio}")
            return

        if mode == "region" and self.crop:
            w, h = self.crop[2], self.crop[3]
            area = f"region {w}×{h}"
        else:
            w, h = mon[1], mon[2]
            area = f"full screen {w}×{h}"

        scale = self.monitor_scales.get(mon[0], 1.0)
        out_w, out_h = round(w * scale), round(h * scale)
        self.chips.set_label(f"{area}  ·  output {out_w}×{out_h}  ·  {fps} fps  ·  {audio}")

    # ---------- capture page ----------

    def build_capture_page(self):
        page = Adw.PreferencesPage()

        source = Adw.PreferencesGroup(title="Source")

        self.capture_row = Adw.ComboRow(
            title="Capture",
            subtitle="What to record",
            model=Gtk.StringList.new([CAPTURE_LABELS[m] for m in CAPTURE_MODES]),
        )
        saved_mode = self.settings.get("capture_mode", "screen")
        self.capture_row.set_selected(CAPTURE_MODES.index(saved_mode) if saved_mode in CAPTURE_MODES else 0)
        self.capture_row.connect("notify::selected", self.on_capture_mode_changed)
        source.add(self.capture_row)

        names = [f"{n}  ({w}×{h})" for n, w, h in self.monitors]
        self.target_row = Adw.ComboRow(title="Display", model=Gtk.StringList.new(names))
        saved = self.settings.get("target")
        idx = next((i for i, m in enumerate(self.monitors) if m[0] == saved), 0)
        self.target_row.set_selected(idx)
        self.target_row.connect("notify::selected", self.on_target_changed)
        source.add(self.target_row)

        self.fps_row = Adw.SpinRow.new_with_range(10, 240, 10)
        self.fps_row.set_title("Frame rate")
        self.fps_row.set_subtitle("Frames per second")
        self.fps_row.set_value(self.settings.get("fps", 60))
        self.fps_row.connect("notify::value", lambda *_: self.refresh_command())
        source.add(self.fps_row)

        self.cursor_row = Adw.SwitchRow(title="Capture cursor")
        self.cursor_row.set_active(self.settings.get("cursor", True))
        self.cursor_row.connect("notify::active", lambda *_: self.refresh_command())
        source.add(self.cursor_row)
        page.add(source)

        # Window / application capture goes through the desktop portal.
        self.window_group = Adw.PreferencesGroup(
            title="Window / application",
            description="A system dialog asks which window or screen to capture "
            "when you start recording.",
        )
        self.portal_restore_row = Adw.SwitchRow(
            title="Remember the chosen window",
            subtitle="Skip the picker on the next recording (restores the portal session)",
        )
        self.portal_restore_row.set_active(self.settings.get("portal_restore", True))
        self.portal_restore_row.connect("notify::active", lambda *_: self.refresh_command())
        self.window_group.add(self.portal_restore_row)
        page.add(self.window_group)

        crop = Adw.PreferencesGroup(
            title="Region",
            description="Drag the rectangle or its handles on the preview.",
        )
        self.crop_expander = Adw.ExpanderRow(title="Region bounds")
        self.crop_rows = {}
        mon = self.monitors[0]
        limits = {"x": mon[1], "y": mon[2], "width": mon[1], "height": mon[2]}
        for key in ("x", "y", "width", "height"):
            row = Adw.SpinRow.new_with_range(0, limits[key], 2)
            row.set_title(key.capitalize())
            row.connect("notify::value", self.on_crop_row_changed)
            self.crop_rows[key] = row
            self.crop_expander.add_row(row)
        crop.add(self.crop_expander)

        actions = Adw.ActionRow(title="Quick set")
        pick = Gtk.Button(label="Select on screen", valign=Gtk.Align.CENTER)
        pick.connect("clicked", self.on_pick_region)
        reset = Gtk.Button(label="Full screen", valign=Gtk.Align.CENTER)
        reset.connect("clicked", self.on_reset_crop)
        actions.add_suffix(pick)
        actions.add_suffix(reset)
        self.crop_actions_row = actions
        crop.add(actions)
        page.add(crop)

        session = Adw.PreferencesGroup(title="While recording")
        self.preview_row = Adw.SwitchRow(
            title="Live preview",
            subtitle=f"{PREVIEW_FPS} fps feed · pauses while recording",
        )
        self.preview_row.set_active(self.settings.get("preview", True))
        self.preview_row.connect("notify::active", self.on_preview_toggled)
        session.add(self.preview_row)

        self.badge_row = Adw.SwitchRow(
            title="Show LIVE badge",
            subtitle="Floating pill pinned above all windows",
        )
        self.badge_row.set_active(self.settings.get("badge", True))
        self.badge_row.connect("notify::active", lambda *_: self.schedule_save())
        session.add(self.badge_row)

        self.badge_corner_row = self.combo("Badge position", BADGE_CORNERS, self.settings.get("badge_corner"))
        session.add(self.badge_corner_row)
        page.add(session)

        return page

    # ---------- audio page ----------

    def build_audio_page(self):
        page = Adw.PreferencesPage()

        group = Adw.PreferencesGroup(title="Sources")
        self.audio_expander = Adw.ExpanderRow(title="Audio sources")
        saved = set(self.settings.get("audio_devices", []))
        inputs = [d for d in self.devices if is_input_device(d[0])]
        outputs = [d for d in self.devices if not is_input_device(d[0])]

        for kind, devices in (("Microphone", inputs), ("Desktop audio", outputs)):
            for dev_id, label in devices:
                row = Adw.SwitchRow(title=label, subtitle=kind)
                row.set_active(dev_id in saved)
                row.connect("notify::active", self.on_device_toggled)
                self.device_switches[dev_id] = row
                self.audio_expander.add_row(row)
        group.add(self.audio_expander)

        self.merge_row = Adw.SwitchRow(
            title="Merge into one track",
            subtitle="Off writes a separate track per device, which some players ignore",
        )
        self.merge_row.set_active(self.settings.get("merge_audio", True))
        self.merge_row.connect("notify::active", lambda *_: self.refresh_command())
        group.add(self.merge_row)
        page.add(group)

        level = Adw.PreferencesGroup(title="Microphone level")

        self.level_bar = Gtk.LevelBar(min_value=0.0, max_value=1.0, hexpand=True)
        self.level_bar.add_offset_value("low", 0.55)
        self.level_bar.add_offset_value("high", 0.80)
        self.level_bar.add_offset_value("full", 1.0)
        self.level_bar.set_size_request(-1, 16)

        self.level_text = Gtk.Label(label="—")
        self.level_text.add_css_class("dim-label")
        self.level_text.add_css_class("numeric")
        self.level_text.set_width_chars(16)

        meter_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        meter_box.set_margin_top(8)
        meter_box.set_margin_bottom(8)
        meter_box.set_margin_start(12)
        meter_box.set_margin_end(12)
        meter_box.append(self.level_bar)
        meter_box.append(self.level_text)
        level.add(meter_box)

        self.gain_row = Adw.ActionRow(title="Gain")
        self.gain_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self.gain_scale.set_size_request(260, -1)
        self.gain_scale.set_draw_value(True)
        self.gain_scale.set_value_pos(Gtk.PositionType.RIGHT)
        self.gain_scale.add_mark(40, Gtk.PositionType.BOTTOM, "boost")
        self.gain_scale.connect("value-changed", self.on_gain_changed)
        self.gain_row.add_suffix(self.gain_scale)

        # Lock so the gain can't be nudged by accident (it was tuned to sit just
        # under the hardware-boost threshold — see NOTES.md).
        self.gain_lock = Gtk.ToggleButton(valign=Gtk.Align.CENTER)
        self.gain_lock.add_css_class("flat")
        locked = self.settings.get("gain_locked", False)
        self.gain_lock.set_active(locked)
        self.gain_lock.set_icon_name("changes-prevent-symbolic" if locked else "changes-allow-symbolic")
        self.gain_lock.set_tooltip_text("Lock gain to prevent accidental changes")
        self.gain_scale.set_sensitive(not locked)
        self.gain_lock.connect("toggled", self.on_gain_lock_toggled)
        self.gain_row.add_suffix(self.gain_lock)
        level.add(self.gain_row)

        self.gain_warning = Adw.ActionRow(
            title="Past the boost mark the codec adds hardware mic boost, which clips before software can fix it"
        )
        self.gain_warning.add_css_class("dim-label")
        level.add(self.gain_warning)
        page.add(level)

        return page

    # ---------- output page ----------

    def build_output_page(self):
        page = Adw.PreferencesPage()

        dest = Adw.PreferencesGroup(title="Destination")
        self.dir_row = Adw.EntryRow(title="Folder")
        self.dir_row.set_text(self.settings.get("output_dir", str(Path.home() / "Videos")))
        self.dir_row.connect("changed", lambda *_: self.schedule_save())

        browse = Gtk.Button(icon_name="folder-symbolic", valign=Gtk.Align.CENTER)
        browse.set_tooltip_text("Browse")
        browse.add_css_class("flat")
        browse.connect("clicked", self.on_choose_dir)
        self.dir_row.add_suffix(browse)

        open_dir = Gtk.Button(icon_name="folder-open-symbolic", valign=Gtk.Align.CENTER)
        open_dir.set_tooltip_text("Open folder")
        open_dir.add_css_class("flat")
        open_dir.connect("clicked", self.on_open_dir)
        self.dir_row.add_suffix(open_dir)
        dest.add(self.dir_row)

        self.container_row = self.combo("Format", CONTAINERS, self.settings.get("container"))
        dest.add(self.container_row)

        self.last_row = Adw.ActionRow(title="Last recording", subtitle="Nothing recorded yet")
        self.play_button = Gtk.Button(icon_name="media-playback-start-symbolic", valign=Gtk.Align.CENTER, sensitive=False)
        self.play_button.set_tooltip_text("Play")
        self.play_button.add_css_class("flat")
        self.play_button.connect("clicked", self.on_play_last)
        self.reveal_button = Gtk.Button(icon_name="folder-open-symbolic", valign=Gtk.Align.CENTER, sensitive=False)
        self.reveal_button.set_tooltip_text("Show in folder")
        self.reveal_button.add_css_class("flat")
        self.reveal_button.connect("clicked", self.on_reveal_last)
        self.last_row.add_suffix(self.play_button)
        self.last_row.add_suffix(self.reveal_button)
        dest.add(self.last_row)
        page.add(dest)

        quality = Adw.PreferencesGroup(title="Quality")
        self.quality_row = self.combo("Preset", QUALITIES, self.settings.get("quality"))
        quality.add(self.quality_row)

        advanced = Adw.ExpanderRow(title="Advanced encoding")
        self.codec_row = self.combo("Video codec", VIDEO_CODECS, self.settings.get("video_codec"))
        self.bitrate_row = self.combo("Bitrate mode", BITRATE_MODES, self.settings.get("bitrate_mode"))
        self.framerate_row = self.combo("Frame rate mode", FRAMERATE_MODES, self.settings.get("framerate_mode"))
        self.acodec_row = self.combo("Audio codec", AUDIO_CODECS, self.settings.get("audio_codec"))
        for row in (self.codec_row, self.bitrate_row, self.framerate_row, self.acodec_row):
            advanced.add_row(row)

        self.abitrate_row = Adw.SpinRow.new_with_range(0, 512, 16)
        self.abitrate_row.set_title("Audio bitrate")
        self.abitrate_row.set_subtitle("kbps · 0 = automatic")
        self.abitrate_row.set_value(self.settings.get("audio_bitrate", 0))
        self.abitrate_row.connect("notify::value", lambda *_: self.refresh_command())
        advanced.add_row(self.abitrate_row)
        quality.add(advanced)
        page.add(quality)

        integration = Adw.PreferencesGroup(title="Integration")
        apply_row = Adw.ActionRow(
            title="Apply audio setup to caelestia",
            subtitle="Writes these sources into cli.json so the shell keybind matches",
        )
        apply_btn = Gtk.Button(label="Apply", valign=Gtk.Align.CENTER)
        apply_btn.connect("clicked", self.on_apply_caelestia)
        apply_row.add_suffix(apply_btn)
        integration.add(apply_row)

        cmd_expander = Adw.ExpanderRow(title="Command preview")
        self.command_label = Gtk.Label(wrap=True, xalign=0, selectable=True)
        self.command_label.add_css_class("monospace")
        self.command_label.add_css_class("caption")
        self.command_label.add_css_class("dim-label")
        for side in ("top", "bottom"):
            getattr(self.command_label, f"set_margin_{side}")(8)
        for side in ("start", "end"):
            getattr(self.command_label, f"set_margin_{side}")(12)
        cmd_row = Adw.ActionRow()
        cmd_row.set_child(self.command_label)
        cmd_expander.add_row(cmd_row)
        integration.add(cmd_expander)
        page.add(integration)

        page.add(self.build_global_hotkey_group())
        page.add(self.build_keybinds_group())
        return page

    def build_global_hotkey_group(self):
        group = Adw.PreferencesGroup(
            title="System-wide hotkey",
            description="Starts / stops recording from any window. Registered with "
            "Hyprland only while this app is running.",
        )
        self.global_enable_row = Adw.SwitchRow(title="Enable global record / stop hotkey")
        self.global_enable_row.set_active(self.global_hotkey_enabled)
        self.global_enable_row.connect("notify::active", self.on_global_enable_toggled)
        group.add(self.global_enable_row)

        self.global_hotkey_row = Adw.ActionRow(title="Shortcut", subtitle=self.global_hotkey_label())
        btn = Gtk.Button(icon_name="document-edit-symbolic", valign=Gtk.Align.CENTER)
        btn.add_css_class("flat")
        btn.set_tooltip_text("Change global shortcut")
        btn.connect("clicked", self.on_rebind_global)
        self.global_hotkey_row.add_suffix(btn)
        self.global_hotkey_row.set_activatable_widget(btn)
        self.global_hotkey_row.set_sensitive(self.global_hotkey_enabled)
        group.add(self.global_hotkey_row)
        if not shutil.which("hyprctl"):
            self.global_enable_row.set_sensitive(False)
            self.global_hotkey_row.set_sensitive(False)
            cmd = build_command([sys.executable, ENTRY_SCRIPT, "--send", "toggle"])
            group.set_description(
                "Automatic registration needs Hyprland. On other compositors bind a key "
                "to this command yourself (MangoWM: bind=SUPER+CTRL,r,spawn_shell," + cmd + ")."
            )
        return group

    def global_hotkey_label(self):
        if not self.global_hotkey:
            return "Unassigned"
        ok, keyval, mods = Gtk.accelerator_parse(self.global_hotkey)
        return Gtk.accelerator_get_label(keyval, mods) if ok else self.global_hotkey

    def on_global_enable_toggled(self, *_):
        self.global_hotkey_enabled = self.global_enable_row.get_active()
        self.global_hotkey_row.set_sensitive(self.global_hotkey_enabled)
        self.apply_global_hotkey()
        self.schedule_save()

    def on_rebind_global(self, _button):
        self.capture_shortcut(self.set_global_hotkey)

    def set_global_hotkey(self, accel):
        self.global_hotkey = accel
        self.global_hotkey_row.set_subtitle(self.global_hotkey_label())
        self.apply_global_hotkey()
        self.schedule_save()
        if accel and accel in self.keybinds.values():
            self.toast("Heads up: that combo is also an in-window shortcut")

    def build_keybinds_group(self):
        group = Adw.PreferencesGroup(
            title="Keyboard shortcuts",
            description="In-window shortcuts (only when this window is focused). "
            "Click a row to rebind; modifier combos recommended.",
        )
        reset = Gtk.Button(label="Reset", valign=Gtk.Align.CENTER)
        reset.add_css_class("flat")
        reset.set_tooltip_text("Restore default shortcuts")
        reset.connect("clicked", self.on_reset_keybinds)
        group.set_header_suffix(reset)

        for action, label, _default in KEYBIND_ACTIONS:
            row = Adw.ActionRow(title=label, subtitle=self.accel_label(action) or "Unassigned")
            row.add_css_class("property")
            btn = Gtk.Button(icon_name="document-edit-symbolic", valign=Gtk.Align.CENTER)
            btn.add_css_class("flat")
            btn.set_tooltip_text("Change shortcut")
            btn.connect("clicked", lambda _b, a=action: self.on_rebind(a))
            row.add_suffix(btn)
            row.set_activatable_widget(btn)
            self.keybind_rows[action] = row
            group.add(row)
        return group

    def update_keybind_row(self, action):
        row = self.keybind_rows.get(action)
        if row:
            row.set_subtitle(self.accel_label(action) or "Unassigned")

    def capture_shortcut(self, on_accel):
        """Modal that captures one key combo. Calls on_accel(accel) with the GTK
        accelerator, "" to clear, or does nothing on Escape."""
        dialog = Adw.AlertDialog(
            heading="Press a shortcut",
            body="Press the key combination.\nEsc to cancel · Backspace to clear.",
        )
        dialog.add_response("cancel", "Cancel")

        mod_keys = {
            Gdk.KEY_Control_L, Gdk.KEY_Control_R, Gdk.KEY_Shift_L, Gdk.KEY_Shift_R,
            Gdk.KEY_Alt_L, Gdk.KEY_Alt_R, Gdk.KEY_Super_L, Gdk.KEY_Super_R,
            Gdk.KEY_Meta_L, Gdk.KEY_Meta_R, Gdk.KEY_ISO_Level3_Shift,
        }

        def on_key(_c, keyval, _keycode, state):
            mods = state & Gtk.accelerator_get_default_mod_mask()
            if keyval == Gdk.KEY_Escape and not mods:
                dialog.close()
                return True
            if keyval == Gdk.KEY_BackSpace and not mods:
                on_accel("")
                dialog.close()
                return True
            if keyval in mod_keys:
                return True  # wait for the non-modifier key
            if not Gtk.accelerator_valid(keyval, mods):
                return True
            on_accel(Gtk.accelerator_name(keyval, mods))
            dialog.close()
            return True

        key = Gtk.EventControllerKey()
        key.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        key.connect("key-pressed", on_key)
        dialog.add_controller(key)
        dialog.present(self)

    def on_rebind(self, action):
        self.capture_shortcut(lambda accel: self.set_keybind(action, accel))

    def set_keybind(self, action, accel):
        # A shortcut can only drive one action: if this combo is taken, free it.
        if accel:
            for other, other_accel in list(self.keybinds.items()):
                if other != action and other_accel == accel:
                    self.keybinds[other] = ""
                    self.update_keybind_row(other)
        self.keybinds[action] = accel
        self.update_keybind_row(action)
        self.rebuild_shortcuts()
        self.schedule_save()

    def on_reset_keybinds(self, _button):
        self.keybinds = dict(DEFAULT_KEYBINDS)
        for action in self.keybinds:
            self.update_keybind_row(action)
        self.rebuild_shortcuts()
        self.schedule_save()

    # ---------- badge ----------

    def show_badge(self):
        """Quickshell layer-shell overlay: always on top, click-through, no window rules."""
        if not self.badge_row.get_active() or not shutil.which("qs"):
            return
        self.hide_badge()
        env = dict(os.environ, BADGE_CORNER=self.combo_value(self.badge_corner_row, BADGE_CORNERS))
        try:
            self.badge = subprocess.Popen(
                ["qs", "-p", str(BADGE_QML)], env=env,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
            )
        except Exception:
            self.badge = None

    def hide_badge(self):
        if self.badge:
            try:
                self.badge.terminate()
                self.badge.wait(timeout=3)
            except Exception:
                try:
                    self.badge.kill()
                    self.badge.wait(timeout=2)
                except Exception:
                    pass
            self.badge = None

    # ---------- audio helpers ----------

    def update_audio_summary(self):
        selected = self.selected_devices()
        labels = {d: l for d, l in self.devices}
        if not selected:
            self.audio_expander.set_subtitle("No audio — recording will be silent")
        elif len(selected) == 1:
            self.audio_expander.set_subtitle(labels.get(selected[0], selected[0]))
        else:
            self.audio_expander.set_subtitle(
                f"{len(selected)} sources · " + ", ".join(labels.get(d, d) for d in selected)
            )

    # ---------- capture-mode / crop ----------

    def update_crop_sensitivity(self):
        mode = self.capture_mode()
        region = mode == "region"
        self.crop_expander.set_sensitive(region)
        self.crop_actions_row.set_sensitive(region)
        # The portal picks the target itself, so the monitor selector is moot.
        self.target_row.set_sensitive(mode != "window")
        self.window_group.set_visible(mode == "window")

    def on_capture_mode_changed(self, *_):
        self.update_crop_sensitivity()
        self.crop_area.queue_draw()
        self.refresh_preview()
        self.refresh_command()

    def on_reset_crop(self, _button=None):
        self.reset_crop()
        self.sync_crop_rows()
        self.crop_area.queue_draw()
        self.refresh_command()

    def set_locked(self, locked):
        for widget in self.lockable:
            widget.set_sensitive(not locked)
        if not locked:
            self.update_crop_sensitivity()
        else:
            self.crop_expander.set_sensitive(False)
            self.crop_actions_row.set_sensitive(False)

    def combo(self, title, options, current):
        row = Adw.ComboRow(title=title, model=Gtk.StringList.new(options))
        if current in options:
            row.set_selected(options.index(current))
        row.connect("notify::selected", lambda *_: self.refresh_command())
        return row

    def combo_value(self, row, options):
        return options[row.get_selected()]

    def selected_devices(self):
        return [d for d, row in self.device_switches.items() if row.get_active()]

    def primary_input(self):
        return next((d for d in self.selected_devices() if is_input_device(d)), None)

    def reset_crop(self):
        _, w, h = self.current_monitor()
        self.crop = [0, 0, w, h]

    def set_crop(self, rect, from_drag=False):
        self.crop = rect
        self.crop_area.queue_draw()
        if not from_drag:
            return
        self.sync_crop_rows()
        self.refresh_command()

    def sync_crop_rows(self):
        if not hasattr(self, "crop_rows") or not self.crop:
            return
        self.syncing_crop = True
        for key, value in zip(("x", "y", "width", "height"), self.crop):
            self.crop_rows[key].set_value(value)
        self.syncing_crop = False

    def on_crop_row_changed(self, *_):
        if self.syncing_crop:
            return
        self.crop = [int(self.crop_rows[k].get_value()) for k in ("x", "y", "width", "height")]
        self.crop_area.queue_draw()
        self.refresh_command()

    def set_capture_mode(self, mode):
        self.capture_row.set_selected(CAPTURE_MODES.index(mode))

    def on_pick_region(self, _button):
        if not shutil.which("slurp"):
            self.set_status("slurp not installed")
            return
        try:
            region = subprocess.check_output(["slurp", "-f", "%wx%h+%x+%y"], text=True).strip()
        except subprocess.CalledProcessError:
            return
        m = re.match(r"(\d+)x(\d+)\+(-?\d+)\+(-?\d+)", region)
        if not m:
            return
        w, h, x, y = map(int, m.groups())
        self.crop = [x, y, w, h]
        self.set_capture_mode("region")
        self.sync_crop_rows()
        self.crop_area.queue_draw()
        self.refresh_command()

    def on_target_changed(self, *_):
        mon = self.current_monitor()
        self.aspect.set_ratio(mon[1] / mon[2])
        self.reset_crop()
        self.sync_crop_rows()
        self.refresh_command()
        self.refresh_preview(restart=True)

    def on_device_toggled(self, *_):
        self.update_audio_summary()
        self.refresh_command()
        self.start_meter()

    def start_meter(self):
        device = self.primary_input()
        if device:
            self.meter.start(device)
            vol = get_source_volume(device)
            if vol is not None:
                # Programmatic set fires value-changed; guard so it doesn't write
                # the volume straight back to pactl.
                self._syncing_gain = True
                self.gain_scale.set_value(vol)
                self._syncing_gain = False
            self.gain_row.set_subtitle(device)
        else:
            self.meter.stop()
            self.level_bar.set_value(0)
            self.level_text.set_label("no input selected")
            self.gain_row.set_subtitle("no input selected")

    def on_level(self, peak):
        self.level_bar.set_value(min(peak, 1.0))
        db = 20 * math.log10(peak) if peak > 0 else -100.0
        self.level_text.set_label(f"peak {db:6.1f} dBFS")
        return False

    def on_gain_changed(self, scale):
        if self._syncing_gain:
            return
        device = self.primary_input()
        if not device:
            return
        pct = int(scale.get_value())
        set_source_volume(device, pct)
        if pct > 40:
            self.gain_warning.add_css_class("error")
        else:
            self.gain_warning.remove_css_class("error")

    def on_gain_lock_toggled(self, button):
        locked = button.get_active()
        button.set_icon_name("changes-prevent-symbolic" if locked else "changes-allow-symbolic")
        self.gain_scale.set_sensitive(not locked)
        self.schedule_save()

    # ---------- preview control ----------

    def _preview_allowed(self):
        """Preview runs off the monitor feed, so never in window mode, and never
        while a recording owns the encoder."""
        return self.preview_row.get_active() and self.capture_mode() != "window" and not self.proc

    def refresh_preview(self, restart=False):
        if self._preview_allowed():
            if restart or self.preview.gsr is None:
                self.start_preview()
        else:
            self.stop_preview()

    def on_preview_toggled(self, *_):
        self.refresh_preview(restart=True)
        self.schedule_save()

    def start_preview(self):
        mon = self.current_monitor()
        self.preview.start(mon[0], mon[1], mon[2])

    def stop_preview(self):
        self.preview.stop()
        self.preview_picture.set_paintable(None)
        self.preview_stack.set_visible_child_name("off")

    def on_frame(self, data, width, height):
        try:
            texture = Gdk.MemoryTexture.new(
                width, height, Gdk.MemoryFormat.R8G8B8, GLib.Bytes.new(data), width * 3
            )
            self.preview_picture.set_paintable(texture)
            if self.preview_stack.get_visible_child_name() != "video":
                self.preview_stack.set_visible_child_name("video")
        except Exception:
            pass

    # ---------- recording ----------

    def build_args(self):
        args = [GSR]
        mon = self.current_monitor()

        mode = self.capture_mode()
        if mode == "region" and self.crop:
            x, y, w, h = self.crop
            args += ["-w", "region", "-region", f"{w}x{h}+{x}+{y}"]
        elif mode == "window":
            args += ["-w", "portal"]
            if self.portal_restore_row.get_active():
                args += ["-restore-portal-session", "yes"]
        else:
            args += ["-w", mon[0]]

        args += ["-f", str(int(self.fps_row.get_value()))]
        args += ["-cursor", "yes" if self.cursor_row.get_active() else "no"]

        devices = self.selected_devices()
        if devices:
            if self.merge_row.get_active():
                args += ["-a", "|".join(audio_arg(d) for d in devices)]
            else:
                for d in devices:
                    args += ["-a", audio_arg(d)]

        codec = self.combo_value(self.codec_row, VIDEO_CODECS)
        if codec != "auto":
            args += ["-k", codec]
        args += ["-q", self.combo_value(self.quality_row, QUALITIES)]
        bm = self.combo_value(self.bitrate_row, BITRATE_MODES)
        if bm != "auto":
            args += ["-bm", bm]
        args += ["-fm", self.combo_value(self.framerate_row, FRAMERATE_MODES)]
        args += ["-ac", self.combo_value(self.acodec_row, AUDIO_CODECS)]
        ab = int(self.abitrate_row.get_value())
        if ab:
            args += ["-ab", str(ab)]
        return args

    def refresh_command(self):
        self.command_label.set_label(" ".join(self.build_args()) + " -o <output>")
        self.update_chips()
        self.schedule_save()

    def output_path(self):
        ext = self.combo_value(self.container_row, CONTAINERS)
        directory = Path(self.dir_row.get_text()).expanduser()
        directory.mkdir(parents=True, exist_ok=True)
        return directory / f"recording_{datetime.now().strftime('%Y%m%d_%H-%M-%S')}.{ext}"

    def on_record_clicked(self, _button):
        if self._starting:
            return
        self.stop_recording() if self.proc else self.start_recording()

    def start_recording(self):
        if self.proc or self._starting:
            return
        # The preview encoder must be fully released before the recording one
        # starts (two GPU encoders must never overlap), and tearing it down
        # takes ~300ms. Do that on a worker thread so the click feels instant,
        # then start the recording back on the main thread.
        self._starting = True
        self.set_status("Starting…")
        self.record_button.set_sensitive(False)
        self.preview_stack.set_visible_child_name("off")

        def worker():
            self.preview.stop()
            GLib.idle_add(self._begin_recording)

        threading.Thread(target=worker, daemon=True).start()

    def _begin_recording(self):
        self._starting = False
        self.record_button.set_sensitive(True)
        self.preview_picture.set_paintable(None)

        args = self.build_args()
        self.current_output = self.output_path()
        args += ["-o", str(self.current_output)]

        try:
            self.proc = subprocess.Popen(
                args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, start_new_session=True
            )
        except Exception as exc:
            self.set_status(f"failed: {exc}")
            self.refresh_preview(restart=True)
            return False

        GLib.timeout_add(700, self.check_early_exit)
        self.elapsed = 0
        self.paused = False
        self.timer_id = GLib.timeout_add_seconds(1, self.tick)
        self.record_button.set_child(
            Adw.ButtonContent(icon_name="media-playback-stop-symbolic", label="Stop")
        )
        self.record_button.remove_css_class("suggested-action")
        self.record_button.add_css_class("destructive-action")
        self.refresh_shortcut_tooltips()
        self.pause_button.set_sensitive(True)
        self.timer_label.set_label("00:00")
        self.timer_label.set_visible(True)
        self.set_status("Recording")
        self.set_locked(True)
        self.show_badge()
        return False

    def check_early_exit(self):
        if self.proc and self.proc.poll() is not None:
            err = ""
            if self.proc.stderr:
                lines = self.proc.stderr.read().decode(errors="replace").strip().splitlines()
                err = lines[-1] if lines else ""
            self.proc = None
            self.reset_ui()
            self.set_status(f"failed: {err[:60]}" if err else "recorder exited")
            self.refresh_preview(restart=True)
        return False

    def stop_recording(self):
        if not self.proc:
            return
        self.set_status("Saving…")
        proc, output = self.proc, self.current_output
        self.proc = None

        def finish():
            try:
                proc.send_signal(signal.SIGINT)
                proc.wait(timeout=20)
            except Exception:
                proc.kill()
                try:
                    proc.wait(timeout=5)
                except Exception:
                    pass
            GLib.idle_add(self.on_saved, output)

        threading.Thread(target=finish, daemon=True).start()
        self.reset_ui()

    def on_saved(self, output):
        if output and Path(output).exists():
            name, size = Path(output).name, self.format_size(output)
            self.set_status("Ready")
            self.last_output = output
            self.last_row.set_subtitle(f"{name} · {size}")
            self.play_button.set_sensitive(True)
            self.reveal_button.set_sensitive(True)
            self.toast(f"Saved {name} ({size})", "Play", self.on_play_last)
        else:
            self.set_status("Stopped")
        self.refresh_preview(restart=True)
        return False

    @staticmethod
    def format_size(path):
        b = Path(path).stat().st_size
        return f"{b / 1e6:.1f} MB" if b >= 1e6 else f"{max(1, round(b / 1e3))} KB"

    def reset_ui(self):
        if self.timer_id:
            GLib.source_remove(self.timer_id)
            self.timer_id = None
        self.record_button.set_child(
            Adw.ButtonContent(icon_name="media-record-symbolic", label="Record")
        )
        self.record_button.remove_css_class("destructive-action")
        self.record_button.add_css_class("suggested-action")
        self.refresh_shortcut_tooltips()
        self.pause_button.set_sensitive(False)
        self.pause_button.set_icon_name("media-playback-pause-symbolic")
        self.timer_label.set_visible(False)
        self.paused = False
        self.set_locked(False)
        self.hide_badge()

    def on_pause_clicked(self, _button):
        if not self.proc:
            return
        self.proc.send_signal(signal.SIGUSR2)
        self.paused = not self.paused
        self.pause_button.set_icon_name(
            "media-playback-start-symbolic" if self.paused else "media-playback-pause-symbolic"
        )

    def tick(self):
        if not self.proc:
            return False
        if not self.paused:
            self.elapsed += 1
        mins, secs = divmod(self.elapsed, 60)
        self.timer_label.set_label(f"{mins:02d}:{secs:02d}")
        self.set_status("Paused" if self.paused else "Recording")
        return True

    # ---------- output actions ----------

    def on_choose_dir(self, _button):
        dialog = Gtk.FileDialog(title="Choose output folder")

        def done(dlg, result):
            try:
                folder = dlg.select_folder_finish(result)
                if folder:
                    self.dir_row.set_text(folder.get_path())
                    self.schedule_save()
            except Exception:
                pass

        dialog.select_folder(self, None, done)

    def on_open_dir(self, _button):
        directory = Path(self.dir_row.get_text()).expanduser()
        directory.mkdir(parents=True, exist_ok=True)
        subprocess.Popen(["xdg-open", str(directory)], start_new_session=True)

    def on_play_last(self, _button=None):  # also called with no args by the save toast
        if self.last_output and Path(self.last_output).exists():
            subprocess.Popen(["xdg-open", str(self.last_output)], start_new_session=True)

    def on_reveal_last(self, _button):
        if not self.last_output:
            return
        target = Path(self.last_output)
        result = subprocess.run(
            [
                "dbus-send", "--session", "--dest=org.freedesktop.FileManager1",
                "--type=method_call", "/org/freedesktop/FileManager1",
                "org.freedesktop.FileManager1.ShowItems",
                f"array:string:file://{target}", "string:",
            ],
            capture_output=True,
        )
        if result.returncode != 0:
            subprocess.Popen(["xdg-open", str(target.parent)], start_new_session=True)

    def on_apply_caelestia(self, _button):
        devices = self.selected_devices()
        if not devices:
            self.toast("Select at least one audio source first")
            return
        if self.merge_row.get_active():
            extra = ["-a", "|".join(audio_arg(d) for d in devices)]
        else:
            extra = []
            for d in devices:
                extra += ["-a", audio_arg(d)]
        try:
            cfg = json.loads(CAELESTIA_CLI.read_text()) if CAELESTIA_CLI.exists() else {}
        except Exception:
            cfg = {}
        cfg.setdefault("record", {})["extraArgs"] = extra
        CAELESTIA_CLI.parent.mkdir(parents=True, exist_ok=True)
        CAELESTIA_CLI.write_text(json.dumps(cfg, indent=2) + "\n")
        self.toast("Audio setup applied to caelestia")

    # ---------- lifecycle ----------

    def on_close(self, *_):
        self.meter.stop()
        self.preview.stop()
        self.clear_global_hotkey_sync()
        self.control.stop()
        if self.proc:
            self.stop_recording()
        self.flush_save()
        return False
