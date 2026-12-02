#!/usr/bin/env python3
"""Battery popup for the swaybar.

Charge, time left, health against design capacity, live rate/charge/voltage
graphs, and controls for the charge mode and custom charge limits.
Close with Esc, the ✕ button, or by clicking the bar block again.
"""
if __name__ == "__main__":
    import popupctl
    popupctl.fast_path("battery-popup")  # "toggle": hand the click to popupd before loading GTK

from pathlib import Path

from popup_common import GLib, Gtk, GtkLayerShell, Popup, hex_rgb, read, run

BAT = Path("/sys/class/power_supply/BAT0")
PSU = Path("/sys/class/power_supply")
CHARGE, ROOM, WORN = "#22c55e", "#86efac", "#94a3b8"
SETUP_HINT = "Charge controls are read-only. Install the udev rule to enable them."

MODES = [  # (sysfs name, button label, description)
    ("Trickle", "Trickle", "Charges slowly and stops lower; for always-plugged-in use"),
    ("Standard", "Standard", "Normal charging to 100%"),
    ("Adaptive", "Adaptive", "Firmware picks limits from how you use the laptop"),
    ("Fast", "Express", "Charges as fast as possible; more wear"),
    ("Custom", "Custom", "Charges between your own start and stop limits"),
]


def num(name, default=0):
    raw = read(BAT / name)
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def current_mode():
    raw = read(BAT / "charge_types", "")
    for word in raw.split():
        if word.startswith("["):
            return word.strip("[]")
    return None


def write(name, value):
    """Write a sysfs value; returns an error message or None."""
    try:
        (BAT / name).write_text(str(value))
        return None
    except PermissionError:
        return SETUP_HINT
    except OSError as e:
        return f"Battery refused {name.replace('_', ' ')} = {value} ({e.strerror})"


def can_write():
    return all(os_access(BAT / f) for f in
               ("charge_types", "charge_control_start_threshold", "charge_control_end_threshold"))


def os_access(path):
    import os
    return os.access(path, os.W_OK)


def charger():
    for d in PSU.glob("ucsi-source-psy-*"):
        if read(d / "online") == "1":
            v = int(read(d / "voltage_max", "0")) / 1e6
            a = int(read(d / "current_max", "0")) / 1e6
            if v and a:
                return f"USB-C {v * a:.0f} W"
    return "AC" if read(PSU / "AC" / "online") == "1" else None


def hm(hours):
    h, m = divmod(int(hours * 60), 60)
    return f"{h}h {m:02d}m" if h else f"{m}m"


class CapacityBar(Gtk.DrawingArea):
    """Design capacity as the full width: charge | room left | lost to wear."""

    def __init__(self):
        super().__init__()
        self.parts = []
        self.markers = []
        self.set_size_request(-1, 14)
        self.set_margin_top(10)
        self.connect("draw", self.on_draw)

    def set(self, parts, markers):
        self.parts, self.markers = parts, markers
        self.queue_draw()

    def on_draw(self, widget, cr):
        w, h = self.get_allocated_width(), self.get_allocated_height()
        r = h / 2
        cr.save()
        cr.new_sub_path()
        cr.arc(r, r, r, 1.5708, 4.7124)
        cr.arc(w - r, r, r, 4.7124, 1.5708)
        cr.close_path()
        cr.clip()
        x = 0.0
        for frac, colour, alpha in self.parts:
            cr.rectangle(x, 0, frac * w, h)
            cr.set_source_rgba(*hex_rgb(colour), alpha)
            cr.fill()
            x += frac * w
        cr.restore()
        # Charge limit markers (custom mode): thin ticks.
        fg = widget.get_style_context().get_color(widget.get_state_flags())
        for frac in self.markers:
            cr.rectangle(frac * w - 1, 0, 2, h)
            cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.8)
            cr.fill()


class BatteryPopup(Popup):
    def __init__(self):
        super().__init__("BATTERY", "%", "battery-popup", click_to_close=False)

        close = Gtk.Button(label="✕", tooltip_text="Close (Esc)")
        close.get_style_context().add_class("icon")
        close.connect("clicked", lambda *_: self.close_popup())
        self.header.pack_start(close, False, False, 0)

        # Capacity bar against design capacity.
        self.bar = CapacityBar()
        self.card.pack_start(self.bar, False, False, 0)
        legend = Gtk.Box(spacing=14)
        legend.set_margin_top(6)
        self.legend = []
        for colour, alpha in ((CHARGE, 1), (ROOM, 0.6), (WORN, 0.35)):
            item = Gtk.Box(spacing=5)
            dot = Gtk.DrawingArea()
            dot.set_size_request(8, 8)
            dot.set_valign(Gtk.Align.CENTER)
            dot.connect("draw", lambda _w, cr, c=colour, a=alpha: (
                cr.arc(4, 4, 4, 0, 6.283), cr.set_source_rgba(*hex_rgb(c), a), cr.fill()))
            label = Gtk.Label()
            label.get_style_context().add_class("row-desc")
            item.pack_start(dot, False, False, 0)
            item.pack_start(label, False, False, 0)
            legend.pack_start(item, False, False, 0)
            self.legend.append(label)
        self.card.pack_start(legend, False, False, 0)

        self.section("Live")
        self.rate = self.row("Rate", "Into (+) or out of (−) the battery", "#3b82f6")
        self.level = self.row("Charge", "While this popup is open", CHARGE, lo=0, hi=100)
        vmin = num("voltage_min_design", 7_600_000) / 1e6
        self.volt = self.row("Voltage", f"Design minimum {vmin:.2f} V", "#a855f7",
                             lo=vmin - 0.4, hi=vmin + 1.3)

        self.section("Health")
        self.health = Gtk.Label(xalign=0)
        self.health.get_style_context().add_class("row-name")
        self.health.set_margin_top(6)
        self.card.pack_start(self.health, False, False, 0)
        details = " · ".join(filter(None, (read(BAT / "model_name"), read(BAT / "manufacturer"),
                                           read(BAT / "technology"))))
        info = Gtk.Label(label=details, xalign=0)
        info.get_style_context().add_class("row-desc")
        self.card.pack_start(info, False, False, 0)

        self.build_controls()

        self.finish("Esc to close")
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.ON_DEMAND)
        self.connect("key-press-event", self.on_key)
        self.update()

    # ----- charge controls --------------------------------------------------

    def build_controls(self):
        self.section("Charging")
        self.writable = can_write()

        seg = Gtk.Box()
        seg.set_margin_top(8)
        seg.set_homogeneous(True)
        self.mode_buttons = {}
        for i, (mode, label, desc) in enumerate(MODES):
            b = Gtk.Button(label=label, tooltip_text=desc)
            ctx = b.get_style_context()
            ctx.add_class("seg")
            if i == 0:
                ctx.add_class("first")
            if i == len(MODES) - 1:
                ctx.add_class("last")
            b.connect("clicked", lambda _b, m=mode: self.set_mode(m))
            b.set_sensitive(self.writable)
            seg.pack_start(b, True, True, 0)
            self.mode_buttons[mode] = b
        self.card.pack_start(seg, False, False, 0)

        self.mode_desc = Gtk.Label(xalign=0, wrap=True)
        self.mode_desc.get_style_context().add_class("row-desc")
        self.mode_desc.set_margin_top(4)
        self.card.pack_start(self.mode_desc, False, False, 0)

        # Custom limits.
        self.limits = Gtk.Grid(column_spacing=8, row_spacing=2)
        self.limits.set_margin_top(6)
        self.sliders = {}
        self.slider_values = {}
        for r, (key, label, lo, hi) in enumerate((
                ("charge_control_start_threshold", "Start at", 50, 95),
                ("charge_control_end_threshold", "Stop at", 55, 100))):
            name = Gtk.Label(label=label, xalign=0)
            name.get_style_context().add_class("row-name")
            name.set_size_request(60, -1)
            scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, lo, hi, 1)
            scale.set_hexpand(True)
            scale.set_draw_value(False)
            value = Gtk.Label(xalign=1)
            value.get_style_context().add_class("row-value")
            value.set_size_request(44, -1)
            scale.connect("value-changed", lambda s, v=value: v.set_text(f"{s.get_value():.0f}%"))
            scale.connect("button-release-event", lambda *_: self.apply_limits() and False)
            scale.connect("key-release-event", lambda *_: self.apply_limits() and False)
            self.limits.attach(name, 0, r, 1, 1)
            self.limits.attach(scale, 1, r, 1, 1)
            self.limits.attach(value, 2, r, 1, 1)
            self.sliders[key] = scale
            self.slider_values[key] = value
        self.card.pack_start(self.limits, False, False, 0)
        tip = Gtk.Label(label="Tip: stopping at ~80% slows wear if you're mostly plugged in.",
                        xalign=0, wrap=True)
        tip.get_style_context().add_class("note")
        self.limits_tip = tip
        self.card.pack_start(tip, False, False, 0)

        self.error = Gtk.Label(xalign=0, wrap=True)
        self.error.get_style_context().add_class("error")
        self.error.set_margin_top(4)
        self.card.pack_start(self.error, False, False, 0)

        self.load_controls()

    def load_controls(self):
        mode = current_mode()
        for m, b in self.mode_buttons.items():
            ctx = b.get_style_context()
            (ctx.add_class if m == mode else ctx.remove_class)("primary")
        self.mode_desc.set_text(next((d for m, _l, d in MODES if m == mode), ""))
        for key, scale in self.sliders.items():
            scale.set_value(num(key, 50 if "start" in key else 100))
            self.slider_values[key].set_text(f"{scale.get_value():.0f}%")
        custom = mode == "Custom"
        self.limits.set_sensitive(self.writable and custom)
        self.limits.set_opacity(1 if custom else 0.45)
        if not self.writable:
            self.error.set_text(SETUP_HINT)

    def set_mode(self, mode):
        err = write("charge_types", mode)
        self.error.set_text(err or "")
        self.load_controls()

    def apply_limits(self):
        start = int(self.sliders["charge_control_start_threshold"].get_value())
        end = int(self.sliders["charge_control_end_threshold"].get_value())
        if end - start < 5:
            self.error.set_text("Stop must be at least 5% above start.")
            return
        # Write in an order that never leaves start >= end in between.
        order = (("charge_control_end_threshold", end), ("charge_control_start_threshold", start))
        if start < num("charge_control_start_threshold"):
            order = order[::-1]
        err = None
        for key, val in order:
            if num(key) != val:
                err = write(key, val) or err
        self.error.set_text(err or "")
        self.load_controls()

    def on_key(self, _w, event):
        from gi.repository import Gdk
        if event.keyval == Gdk.KEY_Escape:
            self.close_popup()
        return False

    # ----- live readings ----------------------------------------------------

    def update(self):
        pct = num("capacity")
        status = read(BAT / "status", "Unknown")
        now, full, design = num("charge_now"), num("charge_full"), num("charge_full_design")
        cur, volt = num("current_now"), num("voltage_now")
        watts = cur * volt / 1e12
        if status == "Discharging":
            watts = -watts
        elif status != "Charging":
            watts = 0.0

        self.total.set_text(str(pct))
        parts = [status]
        if status == "Discharging" and cur > 0:
            parts.append(f"{hm(now / cur)} left")
        elif status == "Charging" and cur > 0:
            target = full * (num("charge_control_end_threshold", 100) / 100
                             if current_mode() == "Custom" else 1)
            parts.append(f"full in {hm(max(target - now, 0) / cur)}")
        src = charger()
        if src:
            parts.append(f"on {src}")
        self.source.set_text(" · ".join(parts))

        if design:
            self.bar.set([(now / design, CHARGE, 1), (max(full - now, 0) / design, ROOM, 0.6),
                          (max(design - full, 0) / design, WORN, 0.35)],
                         [num("charge_control_end_threshold") / 100 * full / design]
                         if current_mode() == "Custom" else [])
            ah = lambda v: f"{v / 1e6:.1f} Ah"  # noqa: E731
            self.legend[0].set_text(f"Charge {ah(now)}")
            self.legend[1].set_text(f"Room {ah(max(full - now, 0))}")
            self.legend[2].set_text(f"Worn {ah(max(design - full, 0))}")
            health = 100 * full / design
            self.health.set_text(f"{health:.0f}% of original capacity · "
                                 f"{full / 1e6:.2f} of {design / 1e6:.2f} Ah")

        sign = "+" if watts > 0.05 else "−" if watts < -0.05 else ""
        self.rate.set(abs(watts), f"{sign}{abs(watts):.1f} W" if sign else "idle")
        self.level.set(pct, f"{pct}%")
        self.volt.set(volt / 1e6, f"{volt / 1e6:.2f} V")

        # Pick up mode changes made elsewhere (e.g. firmware or another tool).
        if not self.error.get_text() or self.error.get_text() == SETUP_HINT:
            pressed = any(s.has_grab() for s in self.sliders.values())
            if not pressed:
                self.load_controls()
        return True


if __name__ == "__main__":
    run(BatteryPopup, "battery-popup")
