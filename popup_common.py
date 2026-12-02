"""Shared look and plumbing for the swaybar popups.

Each popup is a GTK3 layer-shell card anchored under the bar, top-right.
All popups live in one resident process (popupd.py), so opening one costs no
Python or GTK start-up. "<name>-popup.py toggle" asks the daemon to open or
close it (see popupctl.py); running a popup script with no argument shows it
in its own process, which is handy for debugging.

Popups are built on open and destroyed on close. Anything a popup starts must
stop with it: use self.timeout_add() for timers, self.background() for
threads, and self.on_close() for other cleanup (child processes, D-Bus).
"""
import signal
import sys
import threading
from collections import deque
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GtkLayerShell", "0.1")
from gi.repository import Gdk, GLib, Gtk, GtkLayerShell  # noqa: E402

HISTORY = 60  # samples (one per second)

# Open popups sit side by side under the bar instead of overlapping.
# Order is right to left, matching where their blocks sit on the bar.
STACK_ORDER = ["display-popup", "clock-popup", "cpu-popup", "temps-popup", "memory-popup", "sound-popup", "power-popup",
               "battery-popup", "bluetooth-popup", "wifi-popup",
               "network-popup"]
STACK_GAP = 8  # px between popups and from the screen edge

OPEN = {}   # namespace -> Popup, for every popup that exists (shown or hidden)
SLOTS = {}  # namespace -> width, for every popup currently on screen

CSS = """
window { background: transparent; }
.card {
    background: @bg;
    color: @fg;
    border: 1px solid @border;
    border-radius: 14px;
    padding: 16px 18px 12px 18px;
    font-family: "Inter", "Cantarell", "DejaVu Sans", sans-serif;
}
.eyebrow { font-size: 10px; font-weight: 700; letter-spacing: 1.5px; color: @dim; }
.section { font-size: 10px; font-weight: 700; letter-spacing: 1.5px; color: @dim; margin-top: 10px; }
.total { font-size: 30px; font-weight: 700; font-family: "DejaVu Sans Mono", monospace; }
.total-unit { font-size: 15px; color: @dim; font-weight: 600; }
.source { font-size: 11px; color: @dim; }
.sep { background: @border; min-height: 1px; margin: 12px 0 0 0; }
.row-name { font-size: 12px; font-weight: 600; }
.row-desc { font-size: 10px; color: @dim; }
.row-value { font-size: 13px; font-weight: 700; font-family: "DejaVu Sans Mono", monospace; }
.row-value.na { color: @dim; font-weight: 400; font-size: 11px; }
.row-value.warm { color: @warm; }
.row-value.hot { color: @hot; }
.hint { font-size: 10px; color: @dim; margin-top: 8px; }
.headline { font-size: 20px; font-weight: 700; }

/* Interactive widgets (WiFi popup) */
.card button {
    background: transparent; background-image: none; border: none; box-shadow: none;
    color: @fg; border-radius: 10px; padding: 6px 8px; text-shadow: none;
}
.card button:hover { background: @hover; }
.card button.icon { padding: 2px 8px; color: @dim; font-size: 14px; }
.card button.primary { background: @accent; color: #ffffff; font-weight: 700; padding: 4px 12px; }
.card button.primary:hover { background: shade(@accent, 1.1); }
.card button.current { background: @hover; }
.card entry {
    background: @field; background-image: none; color: @fg; caret-color: @fg;
    border: 1px solid @border; border-radius: 8px; padding: 4px 8px; box-shadow: none;
}
.card entry:focus { border-color: @accent; }
.tag { font-size: 9px; font-weight: 700; color: #ffffff; background: @accent;
       border-radius: 6px; padding: 1px 6px; }
.error { font-size: 11px; color: @hot; }
.card button.seg { border: 1px solid @border; border-radius: 0; padding: 4px 6px; font-size: 11px; }
.card button.seg.first { border-radius: 8px 0 0 8px; }
.card button.seg.last { border-radius: 0 8px 8px 0; }
.card button.seg.primary { border-color: @accent; }
.card scale trough { background: @hover; background-image: none; border: none; min-height: 4px; border-radius: 2px; }
.card scale highlight { background: @fill; background-image: none; border: none; border-radius: 2px; }
.card scale slider { background: @fg; background-image: none; border: none; box-shadow: none;
                     min-width: 14px; min-height: 14px; border-radius: 7px; margin: -6px; }
.card scale value { color: @fg; font-size: 11px; }
.note { font-size: 10px; color: @dim; }
"""
# Light card matches the bar (theme-toggle.sh); the dark card is a lighter,
# raised surface so it stands out from the bar and dark windows.
LIGHT = {"bg": "#e8e8e8", "fg": "#161616", "dim": "#424242", "border": "#a6a6a6",
         "warm": "#9a3412", "hot": "#b91c1c",
         "hover": "#d6d6d6", "field": "#f7f7f7", "accent": "#1d4ed8",
         "fill": "#1d4ed8"}  # slider fill
DARK = {"bg": "#444444", "fg": "#ffffff", "dim": "#dadada", "border": "#767676",
        "warm": "#fde68a", "hot": "#fecaca",
        "hover": "#525252", "field": "#363636", "accent": "#2563eb",
        "fill": "#60a5fa"}  # slider fill: brighter than accent, which sits behind white text


def read(path, default=None):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return default


def hex_rgb(colour):
    colour = colour.lstrip("#")
    return tuple(int(colour[i:i + 2], 16) / 255 for i in (0, 2, 4))


_palette = {"provider": None, "dark": None, "settings": None, "watching": False}


def interface_settings():
    """org.gnome.desktop.interface (what theme-toggle.sh flips), or None."""
    if _palette["settings"] is None:
        from gi.repository import Gio
        schema = "org.gnome.desktop.interface"
        if Gio.SettingsSchemaSource.get_default().lookup(schema, True) is None:
            return None
        _palette["settings"] = Gio.Settings.new(schema)
    return _palette["settings"]


def graph_rgb(colour):
    """A graph colour as RGB. Dark mode lifts it toward white: the saturated
    mid-tones vanish against the grey card otherwise."""
    rgb = hex_rgb(colour)
    if _palette["dark"]:
        rgb = tuple(c + (1 - c) * 0.4 for c in rgb)
    return rgb


def dark_mode():
    settings = interface_settings()
    return settings is not None and "dark" in settings.get_string("color-scheme")


def apply_theme():
    """Match the current light/dark mode: our palette and GTK's own theme
    (switches, sliders, scrollbars). GTK does not follow the setting live."""
    settings = interface_settings()
    dark = dark_mode()
    use_palette(dark)
    gtk = Gtk.Settings.get_default()
    if settings is not None and settings.get_string("gtk-theme"):
        gtk.props.gtk_theme_name = settings.get_string("gtk-theme")
    gtk.props.gtk_application_prefer_dark_theme = dark
    for popup in list(OPEN.values()):
        popup.dark = dark
        popup.queue_draw()


def watch_theme():
    """Restyle open popups when the theme is toggled (the daemon outlives toggles)."""
    if _palette["watching"]:
        return
    _palette["watching"] = True
    settings = interface_settings()
    if settings is not None:
        for key in ("color-scheme", "gtk-theme"):
            settings.connect(f"changed::{key}", lambda *_: apply_theme())
_extra_css = set()


def use_palette(dark):
    """Load the base CSS for light or dark mode (shared by all open popups)."""
    if _palette["dark"] == dark:
        return
    if _palette["provider"] is None:
        _palette["provider"] = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), _palette["provider"], Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    palette = DARK if dark else LIGHT
    css = "".join(f"@define-color {k} {v};\n" for k, v in palette.items()) + CSS
    _palette["provider"].load_from_data(css.encode())
    _palette["dark"] = dark


def add_css(css):
    """Add a popup's extra CSS. Loaded once per process and shared by all popups."""
    if css in _extra_css:
        return
    provider = Gtk.CssProvider()
    provider.load_from_data(css.encode())
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
    _extra_css.add(css)


def widget_timeout(widget, ms, fn):
    """GLib.timeout_add that stops for good once widget is destroyed."""
    alive = [True]
    widget.connect("destroy", lambda *_: alive.__setitem__(0, False))
    return GLib.timeout_add(ms, lambda: alive[0] and fn())


class Sparkline(Gtk.DrawingArea):
    """One-minute history graph. Fixed scale if lo/hi given, else autoscale from 0."""

    def __init__(self, colour, dark, lo=None, hi=None):
        super().__init__()
        self.colour = colour
        self.lo, self.hi = lo, hi
        self.values = deque(maxlen=HISTORY)
        self.set_size_request(-1, 26)
        self.connect("draw", self.on_draw)

    def push(self, value):
        self.values.append(value)
        self.queue_draw()

    def on_draw(self, _widget, cr):
        w, h = self.get_allocated_width(), self.get_allocated_height()
        # Follows the current mode, so it flips live with the theme.
        cr.set_source_rgba(*((1, 1, 1, 0.10) if _palette["dark"] else (0, 0, 0, 0.08)))
        cr.rectangle(0, 0, w, h)
        cr.fill()
        vals = list(self.values)
        if len(vals) < 2:
            return
        if self.hi is None:
            lo, hi = 0.0, max(max(vals) * 1.15, 1.0)
        else:
            lo, hi = self.lo, self.hi
        step = w / (HISTORY - 1)
        x0 = w - step * (len(vals) - 1)

        def y(v):
            frac = min(max((v - lo) / (hi - lo), 0.0), 1.0)
            return h - 2 - frac * (h - 4)
        pts = [(x0 + i * step, y(v)) for i, v in enumerate(vals)]
        cr.move_to(pts[0][0], h)
        for px, py in pts:
            cr.line_to(px, py)
        cr.line_to(pts[-1][0], h)
        cr.close_path()
        rgb, dark = graph_rgb(self.colour), _palette["dark"]
        cr.set_source_rgba(*rgb, 0.35 if dark else 0.18)
        cr.fill()
        cr.move_to(*pts[0])
        for px, py in pts[1:]:
            cr.line_to(px, py)
        cr.set_source_rgba(*rgb, 1)
        cr.set_line_width(2 if dark else 1.5)
        cr.stroke()


class Row:
    """Coloured dot, name, description, value on the right, history graph below."""

    def __init__(self, box, name, desc, colour, dark, lo=None, hi=None):
        grid = Gtk.Grid(column_spacing=8, row_spacing=1)
        grid.set_margin_top(8)

        dot = Gtk.DrawingArea()
        dot.set_size_request(8, 8)
        dot.set_valign(Gtk.Align.CENTER)

        def draw_dot(_w, cr):  # same colour as the graph line
            cr.arc(4, 4, 4, 0, 6.283)
            cr.set_source_rgb(*graph_rgb(colour))
            cr.fill()
        dot.connect("draw", draw_dot)

        name_l = Gtk.Label(label=name, xalign=0, hexpand=True)
        name_l.get_style_context().add_class("row-name")
        self.desc = Gtk.Label(label=desc, xalign=0)
        self.desc.get_style_context().add_class("row-desc")
        self.value = Gtk.Label(label="…", xalign=1)
        self.value.get_style_context().add_class("row-value")
        self.spark = Sparkline(colour, dark, lo, hi)
        self.spark.set_margin_top(4)

        grid.attach(dot, 0, 0, 1, 1)
        grid.attach(name_l, 1, 0, 1, 1)
        grid.attach(self.value, 2, 0, 1, 2)
        grid.attach(self.desc, 1, 1, 1, 1)
        grid.attach(self.spark, 0, 2, 3, 1)
        box.pack_start(grid, False, False, 0)

    def set(self, value, text, level=None):
        """value None = unavailable. level: None, "warm" or "hot" (colours the text)."""
        ctx = self.value.get_style_context()
        for cls in ("na", "warm", "hot"):
            ctx.remove_class(cls)
        self.value.set_text(text)
        if value is None:
            ctx.add_class("na")
            return
        if level:
            ctx.add_class(level)
        self.spark.push(value)


class Popup(Gtk.Window):
    """Card under the bar with a big headline figure; subclasses add rows."""

    def __init__(self, eyebrow, unit, namespace, click_to_close=True):
        super().__init__()
        self.closed = False
        self.close_hooks = []
        self.namespace = namespace
        old = OPEN.get(namespace)
        if old is not None:
            old.destroy_popup()
        OPEN[namespace] = self
        watch_theme()
        apply_theme()
        self.dark = _palette["dark"]

        # Transparent window so the card's rounded corners show.
        visual = self.get_screen().get_rgba_visual()
        if visual is not None:
            self.set_visual(visual)
        self.set_app_paintable(True)

        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.OVERLAY)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.TOP, True)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.RIGHT, True)
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.TOP, 6)
        GtkLayerShell.set_namespace(self, namespace)
        self.namespace = namespace
        self.right_margin = None
        self.width = 0
        self.reflow()
        self.connect("size-allocate", self.on_size)

        self.card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.card.get_style_context().add_class("card")
        self.card.set_size_request(320, -1)

        self.header = Gtk.Box(spacing=6)
        label = Gtk.Label(label=eyebrow, xalign=0, hexpand=True)
        label.get_style_context().add_class("eyebrow")
        self.header.pack_start(label, True, True, 0)
        self.card.pack_start(self.header, False, False, 0)

        total_box = Gtk.Box(spacing=4)
        self.total = Gtk.Label(label="—", xalign=0)
        self.total.get_style_context().add_class("total")
        unit_l = Gtk.Label(label=unit, valign=Gtk.Align.BASELINE)
        unit_l.get_style_context().add_class("total-unit")
        total_box.pack_start(self.total, False, False, 0)
        total_box.pack_start(unit_l, False, False, 0)
        self.card.pack_start(total_box, False, False, 0)
        self.total_box = total_box

        self.source = Gtk.Label(xalign=0)
        self.source.get_style_context().add_class("source")
        self.card.pack_start(self.source, False, False, 0)

        sep = Gtk.Box()
        sep.get_style_context().add_class("sep")
        self.card.pack_start(sep, False, False, 0)

        events = Gtk.EventBox()
        events.add(self.card)
        if click_to_close:
            events.connect("button-press-event", lambda *_: self.close_popup())
        self.add(events)

    # ----- side-by-side stacking ---------------------------------------------

    def on_size(self, _w, alloc):
        if alloc.width != self.width:
            self.width = alloc.width
            if not self.hidden:
                self.claim_slot()

    def claim_slot(self):
        SLOTS[self.namespace] = self.width
        reflow_all()

    def release_slot(self):
        if SLOTS.pop(self.namespace, None) is not None:
            reflow_all()

    def reflow(self):
        """Shift left by the widths of open popups that sit to our right."""
        mine = STACK_ORDER.index(self.namespace) if self.namespace in STACK_ORDER else 0
        offset = STACK_GAP
        for other in STACK_ORDER[:mine]:
            if other in SLOTS:
                offset += SLOTS[other] + STACK_GAP
        if offset != self.right_margin:
            self.right_margin = offset
            GtkLayerShell.set_margin(self, GtkLayerShell.Edge.RIGHT, offset)

    # ----- showing, hiding, closing ------------------------------------------

    # Popups that must outlive their window (the clock's timer) hide instead
    # of closing: override close_popup() to call hide_popup().
    hidden = False

    def hide_popup(self):
        self.hidden = True
        self.hide()
        self.release_slot()

    def show_popup(self):
        self.hidden = False
        self.show()
        if self.width:
            self.claim_slot()

    def toggle_visibility(self):
        if self.get_visible():
            self.close_popup()
        else:
            self.show_popup()

    def close_popup(self):
        """Close button, Esc, the bar block. Override to hide instead."""
        self.destroy_popup()

    def destroy_popup(self):
        """Tear the popup down for good: stop its timers, threads and helpers."""
        if self.closed:
            return
        self.closed = True
        if OPEN.get(self.namespace) is self:
            del OPEN[self.namespace]
        self.hide()
        self.release_slot()
        for hook in reversed(self.close_hooks):
            try:
                hook()
            except Exception as e:  # one failing hook must not skip the rest
                print(f"{self.namespace}: close hook failed: {e!r}", file=sys.stderr)
        self.destroy()

    def on_close(self, fn):
        """Run fn when the popup is destroyed (kill child processes, unregister...)."""
        self.close_hooks.append(fn)

    def timeout_add(self, ms, fn):
        """GLib.timeout_add that stops when the popup is closed."""
        return GLib.timeout_add(ms, lambda: not self.closed and fn())

    def timeout_add_seconds(self, seconds, fn):
        return GLib.timeout_add_seconds(seconds, lambda: not self.closed and fn())

    def background(self, work, done):
        """Run work() in a thread, then done(result) on the GTK main loop,
        unless the popup was closed in the meantime."""
        def finish(result):
            if not self.closed:
                done(result)
            return False
        threading.Thread(target=lambda: GLib.idle_add(finish, work()), daemon=True).start()

    def after_show(self):
        """Hook: runs once the window is shown (show_all re-shows hidden widgets)."""

    def section(self, title):
        label = Gtk.Label(label=title.upper(), xalign=0)
        label.get_style_context().add_class("section")
        self.card.pack_start(label, False, False, 0)

    def row(self, *args, **kwargs):
        return Row(self.card, *args, dark=self.dark, **kwargs)

    def finish(self, hint_text="click to close", refresh=True):
        """Add the footer and start the one-second refresh."""
        hint = Gtk.Label(label=hint_text)
        hint.get_style_context().add_class("hint")
        self.card.pack_start(hint, False, False, 0)
        if refresh:
            self.timeout_add(1000, self.update)

    def update(self):
        raise NotImplementedError


def unix_signal_add(sig, fn):
    try:  # PyGObject >= 3.52 moved it
        from gi.repository import GLibUnix
        return GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, sig, fn)
    except ImportError:
        return GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, fn)


def reflow_all():
    for popup in list(OPEN.values()):
        popup.reflow()


def open_popup(popup_class):
    """Build a popup and put it on screen. Returns the window."""
    win = popup_class()
    win.show_all()
    win.after_show()
    return win


def run(popup_class, name):
    """Entry point of a popup script.

    "toggle": ask the daemon to open/close it (normally done before this module
    is even imported, see the top of each popup script). No argument: show the
    popup in this process, for debugging; it exits when the popup closes.
    """
    if sys.argv[1:] == ["toggle"]:
        import popupctl
        popupctl.main(["toggle", name])
        return
    win = open_popup(popup_class)
    win.connect("destroy", Gtk.main_quit)
    for sig in (signal.SIGTERM, signal.SIGINT):
        unix_signal_add(sig, lambda: win.destroy_popup() or False)
    Gtk.main()
