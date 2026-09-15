"""The crop rectangle overlay drawn on top of the live preview."""

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gtk  # noqa: E402

from .config import HANDLE, MIN_CROP


class CropArea(Gtk.DrawingArea):
    """Draws and edits the crop rectangle over the live preview."""

    def __init__(self, window):
        super().__init__()
        self.win = window
        self.set_draw_func(self.on_draw)
        self.drag_mode = None
        self.start_rect = None

        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self.on_drag_begin)
        drag.connect("drag-update", self.on_drag_update)
        self.add_controller(drag)

        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self.on_motion)
        self.add_controller(motion)

    def scale(self):
        mon = self.win.current_monitor()
        w = self.get_width() or 1
        return mon[1] / w if mon else 1.0

    def rect_widget(self):
        """Crop rect converted from screen pixels into widget coordinates."""
        crop = self.win.crop
        if not crop:
            return None
        s = self.scale()
        if s <= 0:
            return None
        return (crop[0] / s, crop[1] / s, crop[2] / s, crop[3] / s)

    def on_draw(self, _area, cr, width, height):
        if not self.win.crop_enabled():
            return
        r = self.rect_widget()
        if not r:
            return
        x, y, w, h = r

        cr.set_source_rgba(0, 0, 0, 0.55)
        for rx, ry, rw, rh in (
            (0, 0, width, y),
            (0, y + h, width, height - y - h),
            (0, y, x, h),
            (x + w, y, width - x - w, h),
        ):
            if rw > 0 and rh > 0:
                cr.rectangle(rx, ry, rw, rh)
                cr.fill()

        cr.set_source_rgb(1, 1, 1)
        cr.set_line_width(2)
        cr.rectangle(x, y, w, h)
        cr.stroke()

        for hx, hy in self.handle_points(x, y, w, h):
            cr.rectangle(hx - HANDLE / 2, hy - HANDLE / 2, HANDLE, HANDLE)
        cr.fill()

    def handle_points(self, x, y, w, h):
        return [
            (x, y), (x + w / 2, y), (x + w, y),
            (x, y + h / 2), (x + w, y + h / 2),
            (x, y + h), (x + w / 2, y + h), (x + w, y + h),
        ]

    def hit_test(self, px, py):
        r = self.rect_widget()
        if not r:
            return None
        x, y, w, h = r
        names = ["nw", "n", "ne", "w", "e", "sw", "s", "se"]
        for name, (hx, hy) in zip(names, self.handle_points(x, y, w, h)):
            if abs(px - hx) <= HANDLE and abs(py - hy) <= HANDLE:
                return name
        if x <= px <= x + w and y <= py <= y + h:
            return "move"
        return None

    def on_motion(self, _c, px, py):
        if not self.win.crop_enabled():
            self.set_cursor(None)
            return
        mode = self.hit_test(px, py)
        cursors = {
            "move": "move", "nw": "nw-resize", "ne": "ne-resize", "sw": "sw-resize",
            "se": "se-resize", "n": "n-resize", "s": "s-resize", "w": "w-resize", "e": "e-resize",
        }
        self.set_cursor(Gdk.Cursor.new_from_name(cursors.get(mode, "default"), None))

    def on_drag_begin(self, _g, px, py):
        if not self.win.crop_enabled():
            return
        self.drag_mode = self.hit_test(px, py)
        self.start_rect = tuple(self.win.crop) if self.win.crop else None

    def on_drag_update(self, _g, dx, dy):
        if not self.drag_mode or not self.start_rect:
            return
        s = self.scale()
        mon = self.win.current_monitor()
        if not mon:
            return
        _, mw, mh = mon
        sx, sy, sw, sh = self.start_rect
        ddx, ddy = dx * s, dy * s
        mode = self.drag_mode

        if mode == "move":
            sx = min(max(0, sx + ddx), mw - sw)
            sy = min(max(0, sy + ddy), mh - sh)
        else:
            if "w" in mode:
                nx = min(max(0, sx + ddx), sx + sw - MIN_CROP)
                sw += sx - nx
                sx = nx
            if "e" in mode:
                sw = min(max(MIN_CROP, sw + ddx), mw - sx)
            if "n" in mode:
                ny = min(max(0, sy + ddy), sy + sh - MIN_CROP)
                sh += sy - ny
                sy = ny
            if "s" in mode:
                sh = min(max(MIN_CROP, sh + ddy), mh - sy)

        # Round the edges, not the origin and size independently: truncating
        # both lets the anchored corner drift a pixel per drag, which is visible
        # once the preview is small enough for the scale factor to be large.
        x0, y0 = int(round(sx)), int(round(sy))
        self.win.set_crop(
            [x0, y0, int(round(sx + sw)) - x0, int(round(sy + sh)) - y0], from_drag=True
        )
