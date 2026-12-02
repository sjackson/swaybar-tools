#!/usr/bin/env python3
"""WiFi access point picker for the swaybar.

Lists every access point (by BSSID) sorted by signal. Click one to connect;
if it needs a password, a field appears under it. Close with Esc, the ✕
button, or by clicking the bar block again ("toggle" opens/closes it).
"""
import math
import re
import subprocess
import threading

from popup_common import GLib, Gtk, GtkLayerShell, Popup, run

FIELDS = "IN-USE,BSSID,SSID,SIGNAL,CHAN,FREQ,RATE,SECURITY"
AUTO_REFRESH_S = 5


def nmcli(*args, timeout=30, stdin=None):
    """Run nmcli; returns (ok, output).

    ``stdin`` is used for secrets with ``nmcli --ask``.  In particular, never
    pass a Wi-Fi password as an argv element: argv is visible to same-user
    processes via /proc while nmcli is running.
    """
    try:
        p = subprocess.run(["nmcli", *args], input=stdin, capture_output=True,
                           text=True, timeout=timeout)
        return p.returncode == 0, (p.stdout or p.stderr).strip()
    except subprocess.TimeoutExpired:
        return False, "timed out"


def background(work, done):
    """Run work() in a thread, then done(result) on the GTK main loop."""
    threading.Thread(target=lambda: GLib.idle_add(done, work()), daemon=True).start()


def band(mhz):
    return "2.4 GHz" if mhz < 3000 else "5 GHz" if mhz < 5925 else "6 GHz"


def scan(rescan):
    radio_on = nmcli("radio", "wifi")[1] == "enabled"
    if not radio_on:
        return False, []
    ok, out = nmcli("-t", "-f", FIELDS, "dev", "wifi", "list", "--rescan", rescan)
    aps = []
    for line in out.splitlines() if ok else []:
        # nmcli -t escapes ':' inside fields as '\:'
        parts = [p.replace("\\:", ":").replace("\\\\", "\\")
                 for p in re.split(r"(?<!\\):", line)]
        if len(parts) != 8 or not parts[2]:
            continue
        inuse, bssid, ssid, signal, chan, freq, rate, sec = parts
        aps.append({"inuse": inuse == "*", "bssid": bssid, "ssid": ssid,
                    "signal": int(signal or 0), "chan": chan,
                    "band": band(int(freq.split()[0])) if freq else "?",
                    "rate": rate, "sec": sec})
    aps.sort(key=lambda a: (not a["inuse"], -a["signal"]))
    return True, aps


class SignalIcon(Gtk.DrawingArea):
    """Four rising bars, filled according to signal strength."""

    def __init__(self, signal):
        super().__init__()
        self.filled = max(1, math.ceil(signal / 25)) if signal > 0 else 0
        self.set_size_request(18, 14)
        self.set_valign(Gtk.Align.CENTER)
        self.connect("draw", self.on_draw)

    def on_draw(self, widget, cr):
        fg = widget.get_style_context().get_color(widget.get_state_flags())
        for i in range(4):
            h = 4 + i * 3
            cr.rectangle(i * 4.5, 14 - h, 3, h)
            cr.set_source_rgba(fg.red, fg.green, fg.blue, 1 if i < self.filled else 0.2)
            cr.fill()


class WifiPopup(Popup):
    def __init__(self):
        super().__init__("WIFI", "", "wifi-popup", click_to_close=False)
        self.busy = False  # connecting or typing a password: don't rebuild the list

        # Header controls: rescan, radio switch, close.
        refresh = Gtk.Button(label="↻", tooltip_text="Rescan")
        refresh.get_style_context().add_class("icon")
        refresh.connect("clicked", lambda *_: self.refresh("yes"))
        self.radio = Gtk.Switch(valign=Gtk.Align.CENTER, tooltip_text="WiFi radio")
        self.radio_handler = self.radio.connect("notify::active", self.on_radio)
        close = Gtk.Button(label="✕", tooltip_text="Close (Esc)")
        close.get_style_context().add_class("icon")
        close.connect("clicked", lambda *_: Gtk.main_quit())
        for w in (refresh, self.radio, close):
            self.header.pack_start(w, False, False, 0)

        ctx = self.total.get_style_context()
        ctx.remove_class("total")
        ctx.add_class("headline")
        self.total.set_text("Scanning…")
        self.total.set_ellipsize(3)  # Pango.EllipsizeMode.END
        self.total.set_max_width_chars(24)

        self.error = Gtk.Label(xalign=0, wrap=True)
        self.error.get_style_context().add_class("error")
        self.error.set_no_show_all(True)
        self.card.pack_start(self.error, False, False, 0)

        self.section("Access points")
        scroller = self.scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_propagate_natural_height(True)
        scroller.set_max_content_height(440)
        self.list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.list.set_margin_top(6)
        scroller.add(self.list)
        self.card.pack_start(scroller, False, False, 0)
        self.card.set_size_request(380, -1)

        self.finish("Esc to close", refresh=False)

        # Allow typing passwords; Esc closes.
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.ON_DEMAND)
        self.connect("key-press-event", self.on_key)

        self.refresh("auto")
        GLib.timeout_add_seconds(AUTO_REFRESH_S, self.auto_refresh)

    # ----- events -----------------------------------------------------------

    def on_key(self, _w, event):
        from gi.repository import Gdk
        if event.keyval == Gdk.KEY_Escape:
            Gtk.main_quit()
        return False

    def on_radio(self, switch, _param):
        state = "on" if switch.get_active() else "off"
        self.total.set_text("Turning on…" if state == "on" else "Turning off…")
        background(lambda: nmcli("radio", "wifi", state),
                   lambda _r: GLib.timeout_add_seconds(3 if state == "on" else 0,
                                                       lambda: self.refresh("yes") and False))

    def auto_refresh(self):
        if not self.busy:
            self.refresh("no")
        return True

    # ----- list -------------------------------------------------------------

    def refresh(self, rescan):
        background(lambda: scan(rescan), lambda r: self.populate(*r))

    def show_error(self, text):
        self.error.set_text(text)
        self.error.set_visible(bool(text))

    def populate(self, radio_on, aps):
        if self.busy:
            return
        self.radio.handler_block(self.radio_handler)
        self.radio.set_active(radio_on)
        self.radio.handler_unblock(self.radio_handler)

        for child in self.list.get_children():
            child.destroy()

        current = next((a for a in aps if a["inuse"]), None)
        if not radio_on:
            self.total.set_text("Off")
            self.source.set_text("Turn the radio on to see access points")
        elif current:
            self.total.set_text(current["ssid"])
            self.source.set_text(
                f"{current['bssid']} · {current['band']} · ch {current['chan']}"
                f" · {current['rate']} · {current['signal']}%")
        else:
            self.total.set_text("Not connected")
            self.source.set_text(f"{len(aps)} access points in range")

        for ap in aps:
            self.add_ap(ap)
        self.list.show_all()
        # The scroller doesn't grow with its content on its own; size it to fit.
        _min, natural = self.list.get_preferred_height()
        self.scroller.set_min_content_height(min(natural + 6, 440))

    def add_ap(self, ap):
        wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)

        button = Gtk.Button()
        if ap["inuse"]:
            button.get_style_context().add_class("current")
        row = Gtk.Box(spacing=10)
        row.pack_start(SignalIcon(ap["signal"]), False, False, 0)

        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
        top = Gtk.Box(spacing=6)
        name = Gtk.Label(label=ap["ssid"], xalign=0, ellipsize=3, max_width_chars=22)
        name.get_style_context().add_class("row-name")
        top.pack_start(name, False, False, 0)
        if ap["inuse"]:
            tag = Gtk.Label(label="CONNECTED", valign=Gtk.Align.CENTER)
            tag.get_style_context().add_class("tag")
            top.pack_start(tag, False, False, 0)
        text.pack_start(top, False, False, 0)
        desc = Gtk.Label(xalign=0, label=f"{ap['bssid']} · {ap['band']} · ch {ap['chan']}"
                                         f" · {ap['sec'] or 'open'}")
        desc.get_style_context().add_class("row-desc")
        text.pack_start(desc, False, False, 0)
        row.pack_start(text, True, True, 0)

        right = Gtk.Stack()
        pct = Gtk.Label(label=f"{ap['signal']}%")
        pct.get_style_context().add_class("row-value")
        spinner = Gtk.Spinner()
        right.add_named(pct, "pct")
        right.add_named(spinner, "spin")
        row.pack_start(right, False, False, 0)
        button.add(row)
        wrap.pack_start(button, False, False, 0)

        # Password field, shown when a secured network needs one.
        revealer = Gtk.Revealer()
        pw_box = Gtk.Box(spacing=6, margin_start=36, margin_end=8, margin_top=4, margin_bottom=6)
        entry = Gtk.Entry(visibility=False, placeholder_text=f"Password for {ap['ssid']}",
                          hexpand=True)
        go = Gtk.Button(label="Connect")
        go.get_style_context().add_class("primary")
        pw_box.pack_start(entry, True, True, 0)
        pw_box.pack_start(go, False, False, 0)
        revealer.add(pw_box)
        wrap.pack_start(revealer, False, False, 0)

        ui = {"stack": right, "spinner": spinner, "revealer": revealer, "entry": entry}
        button.connect("clicked", lambda *_: self.connect_ap(ap, ui))
        entry.connect("activate", lambda *_: self.connect_ap(ap, ui, entry.get_text()))
        go.connect("clicked", lambda *_: self.connect_ap(ap, ui, entry.get_text()))
        self.list.pack_start(wrap, False, False, 0)

    # ----- connecting -------------------------------------------------------

    def connect_ap(self, ap, ui, password=None):
        if ap["inuse"] and password is None:
            return
        if password == "":
            return
        self.busy = True
        self.show_error("")
        ui["stack"].set_visible_child_name("spin")
        ui["spinner"].start()
        args = ["dev", "wifi", "connect", ap["bssid"]]
        if password is not None:
            # --ask reads the missing secret from stdin.  Keep it out of argv.
            args.insert(0, "--ask")
        background(lambda: nmcli(*args, timeout=45,
                                 stdin=f"{password}\n" if password is not None else None),
                   lambda r: self.connected(ap, ui, password, *r))

    def connected(self, ap, ui, password, ok, out):
        ui["spinner"].stop()
        ui["stack"].set_visible_child_name("pct")
        if ok:
            subprocess.Popen(["notify-send", "-a", "wifi", "-t", "3000", "Wifi",
                              f"Connected to {ap['ssid']} ({ap['bssid']})"])
            self.busy = False
            self.total.set_text(ap["ssid"])
            GLib.timeout_add(600, Gtk.main_quit)
            return
        msg = out.split("Error:")[-1].strip() or "Connection failed"
        if ap["sec"]:
            # Missing or wrong saved password: ask for one and keep the list still.
            ui["revealer"].set_reveal_child(True)
            ui["entry"].grab_focus()
            self.show_error("Wrong password." if password else f"{ap['ssid']} needs a password.")
        else:
            self.busy = False
            self.show_error(msg)


if __name__ == "__main__":
    run(WifiPopup, "wifi-popup")
