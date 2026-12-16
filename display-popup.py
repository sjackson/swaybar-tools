#!/usr/bin/env python3
"""Display popup for the swaybar.

Per-screen brightness (laptop backlight or external gamma ramp), plus settings the
panel can't do in hardware: contrast, gamma, colour temperature, extra dimming
below the lowest backlight level, and invert. Those are applied as a gamma ramp
by the small gammad daemon (gammad/), which keeps running after the popup
closes. Settings live in ~/.config/swaybar/display-state.

Night light: gammad can follow gammastep's day/night schedule (it asks
`gammastep -p`, using ~/.config/gammastep/config.ini). gammastep itself must not
run at the same time — only one program can own the screen colours.
Close with Esc, ✕, or the bar block. `pkill -x gammad` restores normal colours.
"""
if __name__ == "__main__":
    import popupctl
    popupctl.fast_path("display-popup")  # "toggle": hand the click to popupd before loading GTK

import configparser
import subprocess
from pathlib import Path

import brightness
from brightness import GAMMAD
from popup_common import Gdk, GLib, Gtk, GtkLayerShell, Popup, add_css, read, run
from popupctl import runtime_dir

GAMMASTEP_INI = Path.home() / ".config" / "gammastep" / "config.ini"

# key: (label, description, min, max, step, default, mark, format)
PICTURE = {
    "contrast": ("Contrast", "Stretch or flatten mid-tones", 0.5, 1.5, 0.01, 1.0, 1.0,
                 lambda v: f"{v * 100:.0f}%"),
    "gamma": ("Gamma", "Higher lifts shadows", 0.5, 2.0, 0.01, 1.0, 1.0, lambda v: f"{v:.2f}"),
    "temperature": ("Warmth", "Colour temperature · 6500 K is neutral", 2500, 6500, 50, 6500,
                    6500, lambda v: f"{v:.0f}K"),
    "dim": ("Extra dim", "Darkens below the lowest backlight", 0.3, 1.0, 0.01, 1.0, 1.0,
            lambda v: f"{v * 100:.0f}%"),
}
PRESETS = [  # (label, settings) — anything not listed goes back to default
    ("Normal", {}),
    ("Evening", {"temperature": 4500}),
    ("Night", {"temperature": 3200, "dim": 0.85}),
    ("Vivid", {"contrast": 1.15, "gamma": 0.95}),
]
EXTRA_CSS = """
.card button.small { font-size: 11px; padding: 2px 8px; }
"""


def css_classes(widget, *names):
    ctx = widget.get_style_context()
    for n in names:
        ctx.add_class(n)
    return widget


def fire(*cmd):
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def defaults():
    return {k: spec[5] for k, spec in PICTURE.items()} | {"invert": 0, "auto": 0}


def picture_only(state):
    """Presets change only the picture controls."""
    return {k: state[k] for k in (*PICTURE, "invert")}


def read_gammastep():
    ini = configparser.ConfigParser()
    ini.read(GAMMASTEP_INI)
    return ini


def write_gammastep(key, value):
    ini = read_gammastep()
    if not ini.has_section("general"):
        ini.add_section("general")
    ini.set("general", key, str(int(value)))
    GAMMASTEP_INI.parent.mkdir(parents=True, exist_ok=True)
    with open(GAMMASTEP_INI, "w") as f:
        ini.write(f, space_around_delimiters=False)  # gammastep's own format


def load_state(name, saved):
    ini = read_gammastep()
    base = defaults() | {
        "temp-day": ini.getfloat("general", "temp-day", fallback=6500),
        "temp-night": ini.getfloat("general", "temp-night", fallback=4500),
    }
    return brightness.settings(saved, name, base)


def monitor_for(display, rect):
    for i in range(display.get_n_monitors()):
        monitor = display.get_monitor(i)
        geometry = monitor.get_geometry()
        if all(getattr(geometry, key) == rect[key] for key in ("x", "y", "width", "height")):
            return monitor
    return None


class SliderRow:
    """Name, description, slider and value label. Sends on_change at most every 40 ms."""

    def __init__(self, box, name, desc, lo, hi, step, fmt, on_change, mark=None):
        self.fmt, self.on_change = fmt, on_change
        self.pending = None
        self.grid = grid = Gtk.Grid(column_spacing=8, row_spacing=1)
        grid.set_margin_top(8)
        name_l = css_classes(Gtk.Label(label=name, xalign=0, hexpand=True), "row-name")
        self.desc = css_classes(Gtk.Label(label=desc, xalign=0, ellipsize=3), "row-desc")
        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, lo, hi, step)
        self.scale.set_draw_value(False)
        self.scale.set_hexpand(True)
        if mark is not None:
            self.scale.add_mark(mark, Gtk.PositionType.BOTTOM, None)
        self.handler = self.scale.connect("value-changed", self.changed)
        self.value = css_classes(Gtk.Label(xalign=1), "row-value")
        self.value.set_size_request(56, -1)
        grid.attach(name_l, 0, 0, 1, 1)
        grid.attach(self.desc, 0, 1, 1, 1)
        grid.attach(self.scale, 0, 2, 1, 1)
        grid.attach(self.value, 1, 2, 1, 1)
        box.pack_start(grid, False, False, 0)

    def changed(self, scale):
        self.value.set_text(self.fmt(scale.get_value()))
        first = self.pending is None
        self.pending = scale.get_value()
        if first:
            GLib.timeout_add(40, self.flush)

    def flush(self):
        if self.pending is not None:
            value, self.pending = self.pending, None
            self.on_change(value)
        return False

    def set(self, value):
        """Move the slider without sending a change (skipped while dragging)."""
        if self.scale.has_grab() or self.pending is not None:
            return
        self.scale.handler_block(self.handler)
        self.scale.set_value(value)
        self.scale.handler_unblock(self.handler)
        self.value.set_text(self.fmt(value))


class DisplayPopup(Popup):
    def __init__(self, output_name=None):
        output = brightness.active_output(output_name)
        if output is None:
            raise RuntimeError("No active display for brightness control")
        self.output_name = output["name"]
        self.main = output["main_output"]
        self.is_main = self.output_name == self.main
        self.follow_buttons = {}
        self.laptop = brightness.internal(self.output_name)
        super().__init__("DISPLAY", "%", "display-popup", click_to_close=False)
        monitor = monitor_for(self.get_display(), output["rect"])
        if monitor is None:
            raise RuntimeError(f"Cannot locate {self.output_name} in GTK")
        GtkLayerShell.set_monitor(self, monitor)
        self.workspace = output.get("current_workspace")
        add_css(EXTRA_CSS)
        self.card.set_size_request(340, -1)

        if self.is_main:
            reset = css_classes(Gtk.Button(label="Reset", tooltip_text="Default picture settings"),
                                "icon", "small")
            reset.connect("clicked", lambda *_: self.apply_preset({}))
        else:
            reset = css_classes(Gtk.Button(label="Use main",
                                tooltip_text=f"Restore all settings from {self.main}, including brightness"),
                                "icon", "small")
            reset.connect("clicked", lambda *_: self.follow(self.follow_buttons))
            self.reset_all = reset
        close = css_classes(Gtk.Button(label="✕", tooltip_text="Close (Esc)"), "icon")
        close.connect("clicked", lambda *_: self.close_popup())
        self.header.pack_start(reset, False, False, 0)
        self.header.pack_start(close, False, False, 0)

        # Backlight.
        self.section("Main screen" if self.is_main else f"Defaults from {self.main}")
        self.bright = SliderRow(self.card, "Brightness",
                                "Laptop backlight" if self.laptop else "Software dimming",
                                1 if self.laptop else brightness.MIN_EXTERNAL, 100, 1,
                                lambda v: f"{v:.0f}%", self.set_backlight)
        self.sliders = {"brightness": self.bright}

        # Picture (gamma ramp).
        self.section("Picture")
        self.rows = {}
        for key, (name, desc, lo, hi, step, _default, mark, fmt) in PICTURE.items():
            self.rows[key] = SliderRow(self.card, name, desc, lo, hi, step, fmt,
                                       lambda v, k=key: self.set_picture(k, v), mark)

        inv = Gtk.Box(spacing=8)
        inv.set_margin_top(10)
        inv.pack_start(css_classes(Gtk.Label(label="Invert colours", xalign=0, hexpand=True),
                                   "row-name"), True, True, 0)
        self.invert = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.invert_handler = self.invert.connect("notify::active", self.on_invert)
        if not self.is_main:
            inv.pack_start(self.follow_button("invert"), False, False, 0)
        inv.pack_start(self.invert, False, False, 0)
        self.card.pack_start(inv, False, False, 0)

        self.build_night_light()
        self.sliders.update(self.rows)
        for key, row in self.sliders.items():
            self.on_close(row.flush)
            if not self.is_main:
                row.grid.attach(self.follow_button(key), 1, 0, 1, 2)

        # Presets.
        self.section("Presets")
        self.presets = Gtk.Box(homogeneous=True)
        self.presets.set_margin_top(8)
        self.preset_buttons = []
        for i, (label, values) in enumerate(PRESETS):
            b = css_classes(Gtk.Button(label=label), "seg")
            if i == 0:
                css_classes(b, "first")
            if i == len(PRESETS) - 1:
                css_classes(b, "last")
            b.connect("clicked", lambda *_, v=values: self.apply_preset(v))
            self.presets.pack_start(b, True, True, 0)
            self.preset_buttons.append((b, values))
        self.card.pack_start(self.presets, False, False, 0)

        self.error = css_classes(Gtk.Label(xalign=0, wrap=True, max_width_chars=44), "error")
        self.error.set_margin_top(8)
        self.error.set_no_show_all(True)
        self.card.pack_start(self.error, False, False, 0)
        self.stop_gs = css_classes(Gtk.Button(label="Stop gammastep", halign=Gtk.Align.START),
                                   "primary")
        self.stop_gs.set_margin_top(6)
        self.stop_gs.connect("clicked", lambda *_: self.stop_gammastep())
        self.stop_gs.set_no_show_all(True)
        self.card.pack_start(self.stop_gs, False, False, 0)

        self.finish("Esc to close", refresh=False)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.ON_DEMAND)
        self.connect("key-press-event", self.on_key)

        self.refresh(output)
        if not self.laptop or self.state["auto"] or self.picture_summary():
            try:
                brightness.ensure_gammad()
            except OSError as e:
                self.error.set_text(str(e))
                self.error.show()
        self.timeout_add(1000, self.refresh)

    def on_key(self, _w, event):
        if event.keyval == Gdk.KEY_Escape:
            self.close_popup()
        return False

    # ----- backlight ------------------------------------------------------------------

    def set_backlight(self, pct):
        try:
            brightness.adjust(self.output_name, value=pct, main=self.main)
        except (OSError, subprocess.SubprocessError) as e:
            self.bright.desc.set_text(str(e))
            return
        self.refresh()

    def refresh(self, output=None):
        if self.closed:
            return False
        output = output or brightness.active_output(self.output_name)
        if not output or output["main_output"] != self.main:
            self.close_popup()
            return False
        saved = brightness.state_values()
        self.state = load_state(self.output_name, saved)
        self.show_state()
        if not self.is_main:
            for key, button in self.follow_buttons.items():
                button.set_visible(f"{key}.{self.output_name}" in saved)
            self.reset_all.set_sensitive(any(b.get_visible() for b in self.follow_buttons.values()))
        pct = (brightness.backlight_percent() if self.laptop
               else brightness.external_percent(saved, self.output_name))
        self.bright.scale.set_sensitive(pct is not None)
        if pct is None:
            self.total.set_text("—")
            self.bright.desc.set_text("No backlight found")
        else:
            self.total.set_text(str(pct))
            self.bright.set(pct)
        mode = output.get("current_mode") or {}
        details = [self.output_name, output.get("model")]
        if mode:
            details.append(f"{mode['width']}×{mode['height']} {mode['refresh'] / 1000:.0f} Hz")
        details.append(self.picture_summary())
        self.source.set_text(" · ".join(filter(None, details)))
        self.show_status()
        return True

    # ----- picture settings ---------------------------------------------------------

    def picture_summary(self):
        if self.state["invert"]:
            return "inverted"
        if picture_only(self.state) != picture_only(defaults()):
            return "adjusted"
        return ""

    def follow_button(self, key):
        button = css_classes(Gtk.Button(label="↶ Main", tooltip_text=f"Use {self.main} for this setting"),
                             "small", "icon")
        button.set_no_show_all(True)
        button.connect("clicked", lambda *_: self.follow([key]))
        self.follow_buttons[key] = button
        return button

    def follow(self, keys):
        for key in keys:
            if key in self.sliders:
                self.sliders[key].pending = None
        self.save(dict.fromkeys(keys))

    def set_picture(self, key, value):
        self.save({key: value})

    def on_invert(self, switch, _param):
        self.save({"invert": int(switch.get_active())})

    def apply_preset(self, values):
        for key in PICTURE:
            self.rows[key].pending = None
        self.save(picture_only(defaults()) | values)

    def show_state(self):
        for key, row in self.rows.items():
            row.set(self.state[key])
        self.invert.handler_block(self.invert_handler)
        self.invert.set_active(bool(self.state["invert"]))
        self.invert.handler_unblock(self.invert_handler)
        self.auto.handler_block(self.auto_handler)
        self.auto.set_active(bool(self.state["auto"]))
        self.auto.handler_unblock(self.auto_handler)
        self.rows["temperature"].scale.set_sensitive(not self.state["auto"])
        for b, values in self.preset_buttons:
            ctx = b.get_style_context()
            if picture_only(self.state) == picture_only(defaults() | values):
                ctx.add_class("primary")
            else:
                ctx.remove_class("primary")

    def save(self, changes):
        try:
            brightness.save_settings(self.output_name, self.main, changes)
        except OSError as e:
            self.error.set_text(str(e))
            self.error.show()
            return
        self.refresh()

    def show_status(self):
        try:
            text = read(runtime_dir() / "swaybar-gammad.status", "")
        except OSError as e:
            self.error.set_text(str(e))
            self.error.show()
            return
        status = dict(line.split("=", 1) for line in text.splitlines()
                      if "=" in line)
        self.show_night_status(status)
        if not GAMMAD.exists():
            return  # error already shown by ensure_gammad
        if status.get(f"failed.{self.output_name}", status.get("failed", "0")) != "0":
            self.error.set_text("Another app (gammastep, wlsunset…) controls the screen colours; "
                                "close it to use the picture settings.")
            self.error.show()
            self.stop_gs.show()
        else:
            self.error.hide()
            self.stop_gs.hide()

    # ----- night light (gammastep schedule) --------------------------------------------

    def build_night_light(self):
        self.section("Night light")
        row = Gtk.Grid(column_spacing=8, row_spacing=1)
        row.set_margin_top(8)
        row.attach(css_classes(Gtk.Label(label="Follow gammastep schedule", xalign=0,
                                         hexpand=True), "row-name"), 0, 0, 1, 1)
        self.night_desc = css_classes(Gtk.Label(xalign=0, ellipsize=3), "row-desc")
        row.attach(self.night_desc, 0, 1, 1, 1)
        self.auto = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.auto_handler = self.auto.connect("notify::active", self.on_auto)
        if not self.is_main:
            row.attach(self.follow_button("auto"), 1, 0, 1, 2)
        row.attach(self.auto, 2, 0, 1, 2)
        self.card.pack_start(row, False, False, 0)

        for key, label in (("temp-day", "Day"), ("temp-night", "Night")):
            self.rows[key] = SliderRow(self.card, label, "", 2500, 6500, 50, lambda v: f"{v:.0f}K",
                                       lambda v, k=key: self.set_gammastep(k, v), 6500)
        ini = read_gammastep()
        lat, lon = ini.get("manual", "lat", fallback=None), ini.get("manual", "lon", fallback=None)
        place = f"{float(lat):.2f}, {float(lon):.2f}" if lat and lon else "location from geoclue"
        self.rows["temp-day"].desc.set_text(f"Sunset/sunrise at {place}")
        self.rows["temp-night"].desc.set_text("Warmth after dusk")

    def on_auto(self, switch, _param):
        self.save({"auto": int(switch.get_active())})

    def set_gammastep(self, key, value):
        if not self.is_main:
            self.save({key: int(value)})
            return
        try:
            write_gammastep(key, value)
            brightness.ensure_gammad(reload=True)
        except OSError as e:
            self.error.set_text(str(e))
            self.error.show()

    def show_night_status(self, status):
        schedule = status.get(f"schedule.{self.output_name}")
        temp = status.get(f"temp.{self.output_name}")
        period = status.get(f"period.{self.output_name}", "")
        if not self.state["auto"]:
            self.night_desc.set_text("Off — Warmth slider sets colour temperature")
        elif schedule == "ok":
            self.night_desc.set_text(f"{period} · {temp}K now")
            self.rows["temperature"].value.set_text(f"{temp}K")
        elif schedule == "error":
            self.night_desc.set_text("Couldn't read gammastep schedule")
        else:
            self.night_desc.set_text("Starting…")

    def stop_gammastep(self):
        fire("sh", "-c", "systemctl --user stop gammastep; pkill -x gammastep")
        # Let gammad grab the screen colours again once gammastep has gone.
        self.timeout_add(800, lambda: brightness.ensure_gammad(reload=True))


if __name__ == "__main__":
    run(DisplayPopup, "display-popup")
