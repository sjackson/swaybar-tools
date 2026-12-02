#!/usr/bin/env python3
"""Bluetooth popup for the swaybar.

Radio switch, paired devices (connect/disconnect, battery, trust, forget),
and scan-and-pair for new devices, including PIN / passkey prompts.
Talks to BlueZ over D-Bus. Close with Esc, ✕, or the bar block.
"""
if __name__ == "__main__":
    import popupctl
    popupctl.fast_path("bluetooth-popup")  # "toggle": hand the click to popupd before loading GTK

import time

from popup_common import GLib, Gtk, GtkLayerShell, Popup, add_css, hex_rgb, run
from gi.repository import Gio  # noqa: E402

BUS = "org.bluez"
AGENT_PATH = "/org/swaybar/btagent"
SCAN_SECONDS = 30
BATTERY_LOW, BATTERY_WARN = 15, 30

AGENT_XML = """
<node>
  <interface name="org.bluez.Agent1">
    <method name="Release"/>
    <method name="RequestPinCode"><arg type="o" direction="in"/><arg type="s" direction="out"/></method>
    <method name="DisplayPinCode"><arg type="o" direction="in"/><arg type="s" direction="in"/></method>
    <method name="RequestPasskey"><arg type="o" direction="in"/><arg type="u" direction="out"/></method>
    <method name="DisplayPasskey"><arg type="o" direction="in"/><arg type="u" direction="in"/><arg type="q" direction="in"/></method>
    <method name="RequestConfirmation"><arg type="o" direction="in"/><arg type="u" direction="in"/></method>
    <method name="RequestAuthorization"><arg type="o" direction="in"/></method>
    <method name="AuthorizeService"><arg type="o" direction="in"/><arg type="s" direction="in"/></method>
    <method name="Cancel"/>
  </interface>
</node>
"""

EXTRA_CSS = """
.prompt { background: alpha(@accent, 0.12); border: 1px solid @accent; border-radius: 10px;
          padding: 10px; margin-top: 8px; }
.code { font-size: 26px; font-weight: 700; font-family: "DejaVu Sans Mono", monospace;
        letter-spacing: 4px; }
.card button.small { font-size: 11px; padding: 2px 8px; }
.card button.danger { color: @hot; }
.empty { font-size: 11px; color: @dim; margin-top: 6px; }
"""


def css_classes(widget, *names):
    ctx = widget.get_style_context()
    for n in names:
        ctx.add_class(n)
    return widget


def unpack(props):
    return {k: (v.unpack() if hasattr(v, "unpack") else v) for k, v in props.items()}


class BatteryBar(Gtk.DrawingArea):
    def __init__(self):
        super().__init__()
        self.pct = None
        self.set_size_request(36, 6)
        self.set_valign(Gtk.Align.CENTER)
        self.connect("draw", self.on_draw)

    def set(self, pct):
        self.pct = pct
        self.set_visible(pct is not None)
        self.queue_draw()

    def on_draw(self, widget, cr):
        if self.pct is None:
            return
        w, h = self.get_allocated_width(), self.get_allocated_height()
        fg = widget.get_style_context().get_color(widget.get_state_flags())
        cr.rectangle(0, 0, w, h)
        cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.12)
        cr.fill()
        colour = "#ef4444" if self.pct <= BATTERY_LOW else "#f59e0b" if self.pct <= BATTERY_WARN else "#22c55e"
        cr.rectangle(0, 0, w * self.pct / 100, h)
        cr.set_source_rgb(*hex_rgb(colour))
        cr.fill()


class DeviceRow:
    """A paired device: icon, name, status, battery, connect button, more actions."""

    def __init__(self, popup, path):
        self.popup, self.path = popup, path
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.box.set_margin_top(6)
        top = Gtk.Box(spacing=10)
        self.icon = Gtk.Image()
        self.icon.set_pixel_size(20)
        top.pack_start(self.icon, False, False, 0)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER)
        self.name = css_classes(Gtk.Label(xalign=0, ellipsize=3, max_width_chars=20), "row-name")
        status = Gtk.Box(spacing=6)
        self.status = css_classes(Gtk.Label(xalign=0), "row-desc")
        self.battery = BatteryBar()
        status.pack_start(self.status, False, False, 0)
        status.pack_start(self.battery, False, False, 0)
        text.pack_start(self.name, False, False, 0)
        text.pack_start(status, False, False, 0)
        top.pack_start(text, True, True, 0)
        self.spinner = Gtk.Spinner()
        top.pack_start(self.spinner, False, False, 0)
        self.action = css_classes(Gtk.Button(), "small")
        self.action.connect("clicked", lambda *_: self.on_action())
        top.pack_start(self.action, False, False, 0)
        more = css_classes(Gtk.Button(label="⋯", tooltip_text="More"), "icon")
        more.connect("clicked", lambda *_: self.revealer.set_reveal_child(
            not self.revealer.get_reveal_child()))
        top.pack_start(more, False, False, 0)
        self.box.pack_start(top, False, False, 0)

        # Extra actions.
        self.revealer = Gtk.Revealer()
        extra = Gtk.Box(spacing=8, margin_start=30, margin_top=4, margin_bottom=2)
        extra.pack_start(css_classes(Gtk.Label(label="Auto-reconnect"), "row-desc"), False, False, 0)
        self.trust = Gtk.Switch(valign=Gtk.Align.CENTER, tooltip_text="Trusted devices reconnect on their own")
        self.trust_handler = self.trust.connect("notify::active", lambda s, _p: popup.set_prop(
            path, "Trusted", GLib.Variant("b", s.get_active())))
        extra.pack_start(self.trust, False, False, 0)
        self.addr = css_classes(Gtk.Label(xalign=0, hexpand=True), "note")
        extra.pack_start(self.addr, True, True, 0)
        self.forget = css_classes(Gtk.Button(label="Forget"), "small", "danger")
        self.forget.connect("clicked", lambda *_: self.on_forget())
        extra.pack_start(self.forget, False, False, 0)
        self.revealer.add(extra)
        self.box.pack_start(self.revealer, False, False, 0)
        self.forget_armed = 0
        self.connected = False
        self.busy = False

    def update(self, dev, battery):
        self.connected = dev.get("Connected", False)
        self.icon.set_from_icon_name(f"{dev.get('Icon', 'bluetooth')}-symbolic", Gtk.IconSize.BUTTON)
        self.name.set_text(dev.get("Alias") or dev.get("Name") or dev.get("Address"))
        parts = ["Connected" if self.connected else "Not connected"]
        if battery is not None:
            parts.append(f"{battery}%")
        self.status.set_text(" · ".join(parts))
        self.battery.set(battery)
        self.addr.set_text(dev.get("Address", ""))
        self.trust.handler_block(self.trust_handler)
        self.trust.set_active(dev.get("Trusted", False))
        self.trust.handler_unblock(self.trust_handler)
        if not self.busy:
            self.action.set_label("Disconnect" if self.connected else "Connect")
            ctx = self.action.get_style_context()
            (ctx.remove_class if self.connected else ctx.add_class)("primary")

    def set_busy(self, busy, label=None):
        self.busy = busy
        self.action.set_sensitive(not busy)
        (self.spinner.start if busy else self.spinner.stop)()
        if label:
            self.action.set_label(label)

    def on_action(self):
        method = "Disconnect" if self.connected else "Connect"
        self.set_busy(True, "Disconnecting…" if self.connected else "Connecting…")
        self.popup.call(self.path, "org.bluez.Device1", method, None,
                        lambda ok, err: self.done(ok, err, method))

    def done(self, ok, err, method):
        self.set_busy(False)
        if not ok:
            self.popup.show_error(f"{method} failed: {err}")
        self.popup.refresh()

    def on_forget(self):
        # Two clicks within 3 s, because forgetting means pairing again.
        if time.monotonic() - self.forget_armed > 3:
            self.forget_armed = time.monotonic()
            self.forget.set_label("Really forget?")
            GLib.timeout_add(3000, lambda: self.forget.set_label("Forget") and False)
            return
        adapter = self.path.rsplit("/", 1)[0]
        self.popup.call(adapter, "org.bluez.Adapter1", "RemoveDevice",
                        GLib.Variant("(o)", (self.path,)),
                        lambda ok, err: (not ok and self.popup.show_error(f"Forget failed: {err}"),
                                         self.popup.refresh()))


class NearbyRow:
    """An unpaired device found by scanning: signal, name, Pair button."""

    def __init__(self, popup, path):
        self.popup, self.path = popup, path
        self.box = Gtk.Box(spacing=10)
        self.box.set_margin_top(6)
        self.icon = Gtk.Image()
        self.icon.set_pixel_size(20)
        self.box.pack_start(self.icon, False, False, 0)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER)
        self.name = css_classes(Gtk.Label(xalign=0, ellipsize=3, max_width_chars=22), "row-name")
        self.desc = css_classes(Gtk.Label(xalign=0), "row-desc")
        text.pack_start(self.name, False, False, 0)
        text.pack_start(self.desc, False, False, 0)
        self.box.pack_start(text, True, True, 0)
        self.spinner = Gtk.Spinner()
        self.box.pack_start(self.spinner, False, False, 0)
        self.pair = css_classes(Gtk.Button(label="Pair"), "small", "primary")
        self.pair.connect("clicked", lambda *_: popup.pair(self))
        self.box.pack_start(self.pair, False, False, 0)
        self.rssi = -100

    def update(self, dev):
        self.icon.set_from_icon_name(f"{dev.get('Icon', 'bluetooth')}-symbolic", Gtk.IconSize.BUTTON)
        self.name.set_text(dev.get("Alias") or dev.get("Name"))
        self.rssi = dev.get("RSSI", -100)
        bars = 4 if self.rssi > -60 else 3 if self.rssi > -70 else 2 if self.rssi > -80 else 1
        signal = "▮" * bars + "▯" * (4 - bars)
        kind = (dev.get("Icon") or "device").split("-")[-1]
        self.desc.set_text(f"{signal}  {kind} · {dev.get('Address', '')}")


class BluetoothPopup(Popup):
    def __init__(self):
        super().__init__("BLUETOOTH", "", "bluetooth-popup", click_to_close=False)
        add_css(EXTRA_CSS)
        self.card.set_size_request(350, -1)
        self.bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        self.adapter = None

        self.radio = Gtk.Switch(valign=Gtk.Align.CENTER, tooltip_text="Bluetooth radio")
        self.radio_handler = self.radio.connect("notify::active", self.on_radio)
        close = css_classes(Gtk.Button(label="✕", tooltip_text="Close (Esc)"), "icon")
        close.connect("clicked", lambda *_: self.close_popup())
        self.header.pack_start(self.radio, False, False, 0)
        self.header.pack_start(close, False, False, 0)

        ctx = self.total.get_style_context()
        ctx.remove_class("total")
        ctx.add_class("headline")

        self.error = css_classes(Gtk.Label(xalign=0, wrap=True), "error")
        self.card.pack_start(self.error, False, False, 0)

        # Pairing prompt (filled in by the agent).
        self.prompt = css_classes(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6), "prompt")
        self.prompt.set_no_show_all(True)
        self.card.pack_start(self.prompt, False, False, 0)
        self.pending = None  # D-Bus invocation waiting for an answer
        self.pairing_path = None  # device the user clicked Pair on

        self.section("Paired devices")
        self.paired_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.card.pack_start(self.paired_box, False, False, 0)
        self.paired_empty = css_classes(Gtk.Label(label="No paired devices", xalign=0), "empty")
        self.paired_box.pack_start(self.paired_empty, False, False, 0)
        self.paired_empty.show()
        self.paired_empty.set_no_show_all(True)

        nearby_head = Gtk.Box()
        label = css_classes(Gtk.Label(label="NEARBY", xalign=0, hexpand=True), "section")
        self.scan_btn = css_classes(Gtk.Button(label="Scan"), "small")
        self.scan_btn.set_valign(Gtk.Align.END)
        self.scan_btn.connect("clicked", lambda *_: self.toggle_scan())
        self.scan_spinner = Gtk.Spinner(valign=Gtk.Align.END)
        nearby_head.pack_start(label, True, True, 0)
        nearby_head.pack_start(self.scan_spinner, False, False, 4)
        nearby_head.pack_start(self.scan_btn, False, False, 0)
        self.card.pack_start(nearby_head, False, False, 0)
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_propagate_natural_height(True)
        scroller.set_max_content_height(260)
        self.nearby_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        scroller.add(self.nearby_box)
        self.nearby_scroller = scroller
        self.card.pack_start(scroller, False, False, 0)
        scroller.show_all()
        scroller.set_no_show_all(True)  # hidden while the list is empty
        self.nearby_note = css_classes(Gtk.Label(label="Press Scan to look for new devices", xalign=0), "empty")
        self.card.pack_start(self.nearby_note, False, False, 0)

        self.paired_rows, self.nearby_rows = {}, {}
        self.scanning = False
        self.scan_stop_at = 0
        self.was_pairable = None

        self.finish("Esc to close", refresh=False)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.ON_DEMAND)
        self.connect("key-press-event", self.on_key)
        self.on_close(self.cleanup)

        self.register_agent()
        self.subscription = self.bus.signal_subscribe(
            BUS, None, None, None, None, Gio.DBusSignalFlags.NONE, lambda *_: self.refresh_soon())
        self.refresh_queued = False
        self.refresh()
        self.timeout_add(1000, self.tick)

    # ----- D-Bus helpers ------------------------------------------------------------

    def call(self, path, iface, method, params, callback=None, timeout=60000):
        def done(bus, res):
            try:
                bus.call_finish(res)
                ok, err = True, None
            except GLib.Error as e:
                ok, err = False, e.message.split(":")[-1].strip()
            if callback:
                callback(ok, err)
        self.bus.call(BUS, path, iface, method, params, None, Gio.DBusCallFlags.NONE,
                      timeout, None, done)

    def set_prop(self, path, name, value, iface=None):
        iface = iface or ("org.bluez.Adapter1" if path == self.adapter else "org.bluez.Device1")
        self.call(path, "org.freedesktop.DBus.Properties", "Set",
                  GLib.Variant("(ssv)", (iface, name, value)),
                  lambda ok, err: ok or self.show_error(f"Couldn't set {name}: {err}"))

    def objects(self):
        try:
            res = self.bus.call_sync(BUS, "/", "org.freedesktop.DBus.ObjectManager",
                                     "GetManagedObjects", None, None, Gio.DBusCallFlags.NONE,
                                     3000, None)
            return res.unpack()[0]
        except GLib.Error as e:
            self.show_error(f"Bluetooth service unavailable: {e.message}")
            return {}

    def show_error(self, text):
        self.error.set_text(text or "")
        self.error.set_visible(bool(text))

    # ----- state ------------------------------------------------------------------

    def refresh_soon(self):
        if not self.refresh_queued:
            self.refresh_queued = True
            self.timeout_add(150, self.refresh)

    def refresh(self):
        self.refresh_queued = False
        objs = self.objects()
        adapters = {p: i["org.bluez.Adapter1"] for p, i in objs.items() if "org.bluez.Adapter1" in i}
        if not adapters:
            self.total.set_text("No adapter")
            self.source.set_text("")
            return False
        self.adapter, ad = next(iter(sorted(adapters.items())))
        powered = ad.get("Powered", False)
        # BlueZ reports Discovering a moment after StartDiscovery; allow for that.
        if self.scanning and not ad.get("Discovering", False) \
                and time.monotonic() > self.scan_stop_at - SCAN_SECONDS + 3:
            self.scanning = False
        if self.was_pairable is None:
            self.was_pairable = ad.get("Pairable", False)

        self.radio.handler_block(self.radio_handler)
        self.radio.set_active(powered)
        self.radio.handler_unblock(self.radio_handler)

        devices = {p: (i["org.bluez.Device1"], i.get("org.bluez.Battery1", {}).get("Percentage"))
                   for p, i in objs.items() if "org.bluez.Device1" in i and p.startswith(self.adapter)}
        connected = [d for d, _b in devices.values() if d.get("Connected")]
        if not powered:
            self.total.set_text("Off")
            self.source.set_text(f"Adapter {ad.get('Alias', ad.get('Name', ''))} · turn on to connect")
        else:
            names = ", ".join(d.get("Alias", "?") for d in connected)
            self.total.set_text(f"{len(connected)} connected" if connected else "On")
            self.source.set_text(f"{ad.get('Alias', ad.get('Name', ''))}"
                                 + (f" · {names}" if names else " · nothing connected"))

        # Paired devices.
        paired = {p: v for p, v in devices.items() if v[0].get("Paired")}
        for p in sorted(paired, key=lambda p: (not paired[p][0].get("Connected"),
                                               paired[p][0].get("Alias", ""))):
            row = self.paired_rows.get(p)
            if row is None:
                row = self.paired_rows[p] = DeviceRow(self, p)
                self.paired_box.pack_start(row.box, False, False, 0)
                row.box.show_all()
                row.battery.set(None)
            row.update(*paired[p])
        for p in list(self.paired_rows):
            if p not in paired:
                self.paired_rows.pop(p).box.destroy()
        self.paired_empty.set_visible(not self.paired_rows)
        self.paired_box.set_sensitive(powered)

        # Nearby (unpaired, named) devices.
        nearby = {p: v[0] for p, v in devices.items()
                  if not v[0].get("Paired") and v[0].get("Name") and "RSSI" in v[0]}
        for p, dev in nearby.items():
            row = self.nearby_rows.get(p)
            if row is None:
                row = self.nearby_rows[p] = NearbyRow(self, p)
                self.nearby_box.pack_start(row.box, False, False, 0)
                row.box.show_all()
            row.update(dev)
        for p in list(self.nearby_rows):
            if p not in nearby and not self.nearby_rows[p].spinner.get_property("active"):
                self.nearby_rows.pop(p).box.destroy()
        # Strongest signal first.
        for i, row in enumerate(sorted(self.nearby_rows.values(), key=lambda r: -r.rssi)):
            self.nearby_box.reorder_child(row.box, i)
        _min, natural = self.nearby_box.get_preferred_height()
        self.nearby_scroller.set_min_content_height(min(natural, 260))
        self.nearby_scroller.set_visible(bool(self.nearby_rows))

        if self.scanning:
            self.nearby_note.set_text(f"Scanning… {len(self.nearby_rows)} found"
                                      if self.nearby_rows else "Scanning… put the device in pairing mode")
        elif self.nearby_rows:
            self.nearby_note.set_text("")
        else:
            self.nearby_note.set_text("Press Scan to look for new devices")
        self.nearby_note.set_visible(bool(self.nearby_note.get_text()))
        self.scan_btn.set_label("Stop" if self.scanning else "Scan")
        self.scan_btn.set_sensitive(powered)
        (self.scan_spinner.start if self.scanning else self.scan_spinner.stop)()
        return False

    def tick(self):
        if self.scanning and time.monotonic() > self.scan_stop_at:
            self.toggle_scan()
        return True

    # ----- actions ------------------------------------------------------------------

    def on_radio(self, switch, _param):
        if self.adapter:
            self.set_prop(self.adapter, "Powered", GLib.Variant("b", switch.get_active()))

    def toggle_scan(self):
        if not self.adapter:
            return
        if self.scanning:
            self.scanning = False
            self.call(self.adapter, "org.bluez.Adapter1", "StopDiscovery", None)
            if self.was_pairable is False:
                self.set_prop(self.adapter, "Pairable", GLib.Variant("b", False))
        else:
            self.scanning = True
            self.scan_stop_at = time.monotonic() + SCAN_SECONDS
            self.set_prop(self.adapter, "Pairable", GLib.Variant("b", True))
            self.call(self.adapter, "org.bluez.Adapter1", "StartDiscovery", None,
                      lambda ok, err: ok or (self.show_error(f"Scan failed: {err}"),
                                             setattr(self, "scanning", False)))
        self.refresh()

    def pair(self, row):
        self.pairing_path = row.path
        row.pair.set_sensitive(False)
        row.pair.set_label("Pairing…")
        row.spinner.start()
        self.show_error("")

        def paired(ok, err):
            self.pairing_path = None
            if not ok:
                row.spinner.stop()
                row.pair.set_sensitive(True)
                row.pair.set_label("Pair")
                self.hide_prompt()
                self.show_error(f"Pairing failed: {err}")
                return
            # Trust it so it reconnects by itself, then connect.
            self.set_prop(row.path, "Trusted", GLib.Variant("b", True), "org.bluez.Device1")
            self.call(row.path, "org.bluez.Device1", "Connect", None,
                      lambda ok2, err2: (row.spinner.stop(), self.hide_prompt(),
                                         ok2 or self.show_error(f"Paired, but connect failed: {err2}"),
                                         self.refresh()))
        self.call(row.path, "org.bluez.Device1", "Pair", None, paired, timeout=90000)

    # ----- pairing agent --------------------------------------------------------------

    def register_agent(self):
        info = Gio.DBusNodeInfo.new_for_xml(AGENT_XML).interfaces[0]
        self.agent_id = self.bus.register_object(AGENT_PATH, info, self.agent_call, None, None)
        self.call("/org/bluez", "org.bluez.AgentManager1", "RegisterAgent",
                  GLib.Variant("(os)", (AGENT_PATH, "KeyboardDisplay")),
                  lambda ok, err: ok or self.show_error(f"Pairing helper unavailable: {err}"))

    def device_trusted(self, path):
        try:
            res = self.bus.call_sync(BUS, path, "org.freedesktop.DBus.Properties", "Get",
                                     GLib.Variant("(ss)", ("org.bluez.Device1", "Trusted")),
                                     None, Gio.DBusCallFlags.NONE, 2000, None)
            return bool(res.unpack()[0])
        except GLib.Error:
            return False

    def device_name(self, path):
        try:
            res = self.bus.call_sync(BUS, path, "org.freedesktop.DBus.Properties", "Get",
                                     GLib.Variant("(ss)", ("org.bluez.Device1", "Alias")),
                                     None, Gio.DBusCallFlags.NONE, 2000, None)
            return res.unpack()[0]
        except GLib.Error:
            return "the device"

    def agent_call(self, _conn, _sender, _path, _iface, method, params, invocation):
        args = params.unpack()
        if method in ("Release", "Cancel"):
            self.hide_prompt()
            invocation.return_value(None)
        elif method == "DisplayPinCode":
            self.show_prompt(f"Type this PIN on {self.device_name(args[0])}, then press Enter",
                             code=args[1])
            invocation.return_value(None)
        elif method == "DisplayPasskey":
            self.show_prompt(f"Type this code on {self.device_name(args[0])}, then press Enter",
                             code=f"{args[1]:06d}")
            invocation.return_value(None)
        elif method == "RequestConfirmation":
            self.show_prompt(f"Does {self.device_name(args[0])} show this code?",
                             code=f"{args[1]:06d}", confirm=invocation)
        elif method in ("RequestPinCode", "RequestPasskey"):
            self.show_prompt(f"Enter the PIN for {self.device_name(args[0])}",
                             entry=(invocation, method == "RequestPasskey"))
        elif method == "RequestAuthorization":
            # Only the device the user is pairing right now; reject anything else.
            if args[0] == self.pairing_path:
                invocation.return_value(None)
            else:
                invocation.return_dbus_error("org.bluez.Error.Rejected", "Not authorized")
        elif method == "AuthorizeService":
            # Trusted devices and the one being paired are fine; otherwise ask.
            if args[0] == self.pairing_path or self.device_trusted(args[0]):
                invocation.return_value(None)
            else:
                self.show_prompt(f"Allow {self.device_name(args[0])} to use a Bluetooth service?",
                                 confirm=invocation)
        else:
            invocation.return_dbus_error("org.bluez.Error.Rejected", "Unsupported")

    def show_prompt(self, text, code=None, confirm=None, entry=None):
        for child in self.prompt.get_children():
            child.destroy()
        self.prompt.pack_start(css_classes(Gtk.Label(label=text, xalign=0, wrap=True), "row-name"),
                               False, False, 0)
        if code:
            self.prompt.pack_start(css_classes(Gtk.Label(label=str(code)), "code"), False, False, 0)
        buttons = Gtk.Box(spacing=6, halign=Gtk.Align.END)
        if confirm:
            no = css_classes(Gtk.Button(label="No"), "small")
            yes = css_classes(Gtk.Button(label="Yes, pair"), "small", "primary")
            no.connect("clicked", lambda *_: self.answer(confirm, None, reject=True))
            yes.connect("clicked", lambda *_: self.answer(confirm, None))
            buttons.pack_start(no, False, False, 0)
            buttons.pack_start(yes, False, False, 0)
        if entry:
            invocation, numeric = entry
            field = Gtk.Entry(placeholder_text="PIN", hexpand=True)
            ok = css_classes(Gtk.Button(label="Pair"), "small", "primary")

            def submit(*_):
                text_ = field.get_text().strip()
                if numeric:
                    if not text_.isdigit():
                        return
                    self.answer(invocation, GLib.Variant("(u)", (int(text_),)))
                else:
                    self.answer(invocation, GLib.Variant("(s)", (text_,)))
            field.connect("activate", submit)
            ok.connect("clicked", submit)
            row = Gtk.Box(spacing=6)
            row.pack_start(field, True, True, 0)
            row.pack_start(ok, False, False, 0)
            self.prompt.pack_start(row, False, False, 0)
            GLib.idle_add(field.grab_focus)
        if confirm or entry:
            self.pending = confirm or entry[0]
            cancel_row = buttons if confirm else Gtk.Box(halign=Gtk.Align.END)
            if entry:
                cancel = css_classes(Gtk.Button(label="Cancel"), "small")
                cancel.connect("clicked", lambda *_: self.answer(self.pending, None, reject=True))
                cancel_row.pack_start(cancel, False, False, 0)
                self.prompt.pack_start(cancel_row, False, False, 0)
            else:
                self.prompt.pack_start(buttons, False, False, 0)
        for child in self.prompt.get_children():
            child.show_all()
        self.prompt.show()

    def answer(self, invocation, value, reject=False):
        if invocation is None:
            return
        if reject:
            invocation.return_dbus_error("org.bluez.Error.Rejected", "Rejected by user")
        else:
            invocation.return_value(value)
        self.pending = None
        # Keep the prompt until pairing finishes, but remove the controls.
        for child in self.prompt.get_children()[1:]:
            child.destroy()
        if reject:
            self.hide_prompt()

    def hide_prompt(self):
        if self.pending:
            self.pending.return_dbus_error("org.bluez.Error.Canceled", "Canceled")
            self.pending = None
        self.prompt.hide()

    # ----- closing --------------------------------------------------------------------

    def on_key(self, _w, event):
        from gi.repository import Gdk
        if event.keyval == Gdk.KEY_Escape:
            self.close_popup()
        return False

    def cleanup(self):
        """On close: stop scanning, restore Pairable, unregister the agent."""
        if getattr(self, "subscription", None):
            self.bus.signal_unsubscribe(self.subscription)
        if self.pending:
            self.pending.return_dbus_error("org.bluez.Error.Canceled", "Canceled")
            self.pending = None
        if getattr(self, "agent_id", None):
            self.bus.unregister_object(self.agent_id)
        calls = [("/org/bluez", "org.bluez.AgentManager1", "UnregisterAgent",
                  GLib.Variant("(o)", (AGENT_PATH,)))]
        if self.adapter and self.scanning:
            calls.insert(0, (self.adapter, "org.bluez.Adapter1", "StopDiscovery", None))
        if self.adapter and self.was_pairable is False:
            calls.insert(0, (self.adapter, "org.freedesktop.DBus.Properties", "Set",
                             GLib.Variant("(ssv)", ("org.bluez.Adapter1", "Pairable",
                                                    GLib.Variant("b", False)))))
        for path, iface, method, params in calls:
            try:
                self.bus.call_sync(BUS, path, iface, method, params, None,
                                   Gio.DBusCallFlags.NONE, 1000, None)
            except GLib.Error:
                pass


if __name__ == "__main__":
    run(BluetoothPopup, "bluetooth-popup")
