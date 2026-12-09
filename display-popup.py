#!/usr/bin/env python3
"""Display popup for the swaybar.

Backlight brightness (hardware, via brightnessctl), plus picture settings the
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
import json
import os
import signal
import subprocess
from pathlib import Path

from popup_common import GLib, Gtk, GtkLayerShell, Popup, add_css, read, run
from popupctl import runtime_dir

HERE = Path(__file__).resolve().parent
GAMMAD = HERE / "gammad" / "gammad"
STATE = HERE / "display-state"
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
    """State without the night-light switch, which presets leave alone."""
    return {k: v for k, v in state.items() if k != "auto"}


def read_gammastep():
    ini = configparser.ConfigParser()
    ini.read(GAMMASTEP_INI)
    return ini


def write_gammastep(key, value):
    ini = read_gammastep()
    if not ini.has_section("general"):
        ini.add_section("general")
    ini.set("general", key, str(int(value)))
    with open(GAMMASTEP_INI, "w") as f:
        ini.write(f, space_around_delimiters=False)  # gammastep's own format


def load_state():
    state = defaults()
    for line in (read(STATE) or "").splitlines():
        key, _, val = line.partition("=")
        if key.strip() in state:
            try:
                state[key.strip()] = float(val)
            except ValueError:
                pass
    return state


def backlight():
    """(percent, device) from brightnessctl, or (None, None) without a backlight."""
    try:
        out = subprocess.run(["brightnessctl", "-m", "-c", "backlight"], capture_output=True,
                             text=True, timeout=2).stdout.strip().splitlines()
        dev, _cls, _cur, pct, _max = out[0].split(",")
        return int(pct.rstrip("%")), dev
    except (subprocess.TimeoutExpired, OSError, IndexError, ValueError):
        return None, None


def gammad_pid():
    try:
        out = subprocess.run(["pgrep", "-u", str(os.getuid()), "-x", "gammad"],
                             capture_output=True, text=True, timeout=2).stdout.split()
        return int(out[0]) if out else None
    except (subprocess.TimeoutExpired, ValueError):
        return None


class SliderRow:
    """Name, description, slider and value label. Sends on_change at most every 40 ms."""

    def __init__(self, box, name, desc, lo, hi, step, fmt, on_change, mark=None):
        self.fmt, self.on_change = fmt, on_change
        self.pending = None
        grid = Gtk.Grid(column_spacing=8, row_spacing=1)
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
            self.on_change(self.pending)
            self.pending = None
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
    def __init__(self):
        super().__init__("DISPLAY", "%", "display-popup", click_to_close=False)
        add_css(EXTRA_CSS)
        self.card.set_size_request(340, -1)

        reset = css_classes(Gtk.Button(label="Reset", tooltip_text="Default picture settings"),
                            "icon", "small")
        reset.connect("clicked", lambda *_: self.apply_preset({}))
        close = css_classes(Gtk.Button(label="✕", tooltip_text="Close (Esc)"), "icon")
        close.connect("clicked", lambda *_: self.close_popup())
        self.header.pack_start(reset, False, False, 0)
        self.header.pack_start(close, False, False, 0)

        # Backlight.
        self.section("Backlight")
        self.bright = SliderRow(self.card, "Brightness", "", 1, 100, 1, lambda v: f"{v:.0f}%",
                                self.set_backlight)

        # Picture (gamma ramp).
        self.section("Picture")
        self.state = load_state()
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
        inv.pack_start(self.invert, False, False, 0)
        self.card.pack_start(inv, False, False, 0)

        self.build_night_light()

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

        self.show_state()
        if self.state != defaults():
            self.ensure_gammad()
        self.refresh()
        self.timeout_add(1000, self.refresh)

    def on_key(self, _w, event):
        from gi.repository import Gdk
        if event.keyval == Gdk.KEY_Escape:
            self.close_popup()
        return False

    # ----- backlight ------------------------------------------------------------------

    def set_backlight(self, pct):
        fire("brightnessctl", "-q", "-c", "backlight", "set", f"{pct:.0f}%")
        self.total.set_text(f"{pct:.0f}")

    def refresh(self):
        pct, dev = backlight()
        outputs = self.outputs()
        if pct is None:
            self.total.set_text("—")
        else:
            self.total.set_text(str(pct))
            self.bright.set(pct)
        self.bright.desc.set_text(dev or "No backlight found")
        self.source.set_text(" · ".join(filter(None, (*outputs, self.picture_summary()))))
        self.show_status()
        return True

    def outputs(self):
        try:
            out = subprocess.run(["swaymsg", "-t", "get_outputs", "-r"], capture_output=True,
                                 text=True, timeout=2).stdout
            items = []
            for o in json.loads(out or "[]"):
                if not o.get("active"):
                    continue
                mode = o.get("current_mode") or {}
                res = f"{mode.get('width')}×{mode.get('height')}" if mode else ""
                hz = f"{mode.get('refresh', 0) / 1000:.0f} Hz" if mode else ""
                items.append(" ".join(filter(None, (o["name"], res, hz))))
            return items
        except (subprocess.TimeoutExpired, json.JSONDecodeError):
            return []

    # ----- picture settings ---------------------------------------------------------

    def picture_summary(self):
        if self.state["invert"]:
            return "inverted"
        if picture_only(self.state) != picture_only(defaults()):
            return "adjusted"
        return ""

    def set_picture(self, key, value):
        self.state[key] = value
        self.save()

    def on_invert(self, switch, _param):
        self.state["invert"] = int(switch.get_active())
        self.save()

    def apply_preset(self, values):
        self.state = defaults() | values | {"auto": self.state["auto"]}
        self.show_state()
        self.save()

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

    def save(self):
        STATE.write_text("".join(f"{k}={v:g}\n" for k, v in self.state.items()))
        pid = gammad_pid()
        if pid:
            os.kill(pid, signal.SIGUSR1)
        else:
            self.ensure_gammad()
        self.show_state()
        self.refresh()

    def ensure_gammad(self):
        if gammad_pid():
            return
        if not GAMMAD.exists():
            self.error.set_text(f"gammad not built — run: make -C {GAMMAD.parent}")
            self.error.show()
            return
        subprocess.Popen([str(GAMMAD)], start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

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
        if status.get("failed", "0") != "0":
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
        row.attach(self.auto, 1, 0, 1, 2)
        self.card.pack_start(row, False, False, 0)

        general = read_gammastep()["general"] if read_gammastep().has_section("general") else {}
        fmt = lambda v: f"{v:.0f}K"  # noqa: E731
        self.day = SliderRow(self.card, "Day", "", 2500, 6500, 50, fmt,
                             lambda v: self.set_gammastep("temp-day", v), 6500)
        self.night = SliderRow(self.card, "Night", "", 2500, 6500, 50, fmt,
                               lambda v: self.set_gammastep("temp-night", v), 6500)
        self.day.set(float(general.get("temp-day", 6500)))
        self.night.set(float(general.get("temp-night", 4500)))
        ini = read_gammastep()
        lat, lon = ini.get("manual", "lat", fallback=None), ini.get("manual", "lon", fallback=None)
        place = f"{float(lat):.2f}, {float(lon):.2f}" if lat and lon else "location from geoclue"
        self.day.desc.set_text(f"Sunset/sunrise at {place}")
        self.night.desc.set_text("Warmth after dusk")

    def on_auto(self, switch, _param):
        self.state["auto"] = int(switch.get_active())
        self.save()

    def set_gammastep(self, key, value):
        write_gammastep(key, value)
        pid = gammad_pid()
        if pid and self.state["auto"]:
            os.kill(pid, signal.SIGUSR1)
            self.timeout_add(300, lambda: self.refresh() and False)

    def show_night_status(self, status):
        if not self.state["auto"]:
            self.night_desc.set_text("Off — Warmth slider sets colour temperature")
        elif status.get("schedule") == "ok":
            self.night_desc.set_text(f"{status.get('period', '')} · {status.get('temp')}K now")
            self.rows["temperature"].value.set_text(f"{status.get('temp')}K")
        elif status.get("schedule") == "error":
            self.night_desc.set_text("Couldn't read gammastep schedule")
        else:
            self.night_desc.set_text("Starting…")

    def stop_gammastep(self):
        fire("sh", "-c", "systemctl --user stop gammastep; pkill -x gammastep")
        # Let gammad grab the screen colours again once gammastep has gone.
        self.timeout_add(800, lambda: self.save() and False)


if __name__ == "__main__":
    run(DisplayPopup, "display-popup")
