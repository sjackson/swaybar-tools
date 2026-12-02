#!/usr/bin/env python3
"""Network popup for the swaybar.

Live traffic graphs and totals, busiest apps, connection details (with an
on-demand public IP lookup), health checks (gateway / internet ping, DNS,
NetworkManager connectivity), VPNs, saved WiFi networks and Docker networks.
Close with Esc, ✕, or the bar block.
"""
if __name__ == "__main__":
    import popupctl
    popupctl.fast_path("network-popup")  # "toggle": hand the click to popupd before loading GTK

import json
import re
import socket
import subprocess
import time
import urllib.request
from collections import defaultdict

from popup_common import Gtk, GtkLayerShell, Popup, Sparkline, add_css, read, run

PING_TARGETS = [("Gateway", None), ("Internet", "1.1.1.1")]  # None = default gateway
DNS_TEST_NAME = "archlinux.org"
PUBLIC_IP_URL = "https://ipinfo.io/json"
TOP_APPS = 5
DOWN, UP = "#3b82f6", "#22c55e"

EXTRA_CSS = """
.card button.small { font-size: 11px; padding: 2px 8px; }
.card button.danger { color: @hot; }
.kv-key { font-size: 11px; color: @dim; }
.kv-val { font-size: 11px; font-family: "DejaVu Sans Mono", monospace; }
.empty { font-size: 11px; color: @dim; margin-top: 4px; }
.status-ok { color: #16a34a; font-weight: 700; }
.status-bad { color: @hot; font-weight: 700; }
.card expander title { font-size: 10px; font-weight: 700; letter-spacing: 1.5px; color: @dim; }
"""


# ----- helpers -------------------------------------------------------------------------

def sh(*cmd, timeout=5):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode == 0, p.stdout.strip() or p.stderr.strip()
    except (subprocess.TimeoutExpired, FileNotFoundError) as e:
        return False, str(e)


def css_classes(widget, *names):
    ctx = widget.get_style_context()
    for n in names:
        ctx.add_class(n)
    return widget


def rate(bps):
    for unit, size in (("GB/s", 1e9), ("MB/s", 1e6), ("KB/s", 1e3)):
        if bps >= size:
            return f"{bps / size:.1f} {unit}"
    return f"{bps:.0f} B/s"


def amount(b):
    for unit, size in (("TB", 1e12), ("GB", 1e9), ("MB", 1e6), ("KB", 1e3)):
        if b >= size:
            return f"{b / size:.1f} {unit}"
    return f"{b:.0f} B"


def default_route():
    """(interface, gateway) of the default route."""
    for line in (read("/proc/net/route") or "").splitlines()[1:]:
        f = line.split()
        if f[1] == "00000000":
            gw = socket.inet_ntoa(bytes.fromhex(f[2])[::-1])
            return f[0], gw
    return None, None


def iface_bytes(iface):
    for line in (read("/proc/net/dev") or "").splitlines()[2:]:
        name, data = line.split(":", 1)
        if name.strip() == iface:
            f = data.split()
            return int(f[0]), int(f[8])
    return 0, 0


# Sockets of root and other users: ss shows their byte counts but, without
# root, not which process owns them (snapd's downloads, for example).
OTHERS = "System / other users"
# What the network card moved beyond the listed apps: UDP (QUIC, DNS, video
# calls), connections that opened and closed between samples, packet headers.
OTHER_TRAFFIC = "Other traffic"
OTHER_MIN = 1000  # B/s, both directions together; below this the row hides
LOOPBACK = ("127.", "[::1]", "[::ffff:127.")


def tcp_sockets():
    """{(local, peer): (app, sent, received)} for established TCP sockets.
    Loopback connections are left out: they never reach the network."""
    ok, out = sh("ss", "-tinpH", "state", "established")
    sockets = {}
    if not ok:
        return sockets
    head = None
    for line in out.splitlines():
        if not line.startswith(("\t", " ")):
            f = line.split()
            m = re.search(r'users:\(\("([^"]+)"', line)
            head = ((f[2], f[3]), m.group(1) if m else OTHERS) if len(f) >= 4 else None
            if head and head[0][0].startswith(LOOPBACK):
                head = None
            continue
        if head:
            sent = re.search(r"bytes_acked:(\d+)", line)
            recv = re.search(r"bytes_received:(\d+)", line)
            sockets[head[0]] = (head[1], int(sent.group(1)) if sent else 0,
                                int(recv.group(1)) if recv else 0)
        head = None
    return sockets


def ping(host):
    ok, out = sh("ping", "-c1", "-W1", host, timeout=3)
    m = re.search(r"time=([\d.]+)", out)
    return float(m.group(1)) if ok and m else None


def kv_grid():
    grid = Gtk.Grid(column_spacing=10, row_spacing=2)
    grid.set_margin_top(6)
    grid.rows = {}
    return grid


def kv_set(grid, key, value):
    if key not in grid.rows:
        k = css_classes(Gtk.Label(label=key, xalign=0), "kv-key")
        v = css_classes(Gtk.Label(xalign=0, hexpand=True, selectable=True, ellipsize=3), "kv-val")
        r = len(grid.rows)
        grid.attach(k, 0, r, 1, 1)
        grid.attach(v, 1, r, 1, 1)
        k.show()
        v.show()
        grid.rows[key] = v
    grid.rows[key].set_text(value)


# ----- the popup -----------------------------------------------------------------------

class NetworkPopup(Popup):
    def __init__(self):
        super().__init__("NETWORK", "", "network-popup", click_to_close=False)
        add_css(EXTRA_CSS)
        self.card.set_size_request(360, -1)

        close = css_classes(Gtk.Button(label="✕", tooltip_text="Close (Esc)"), "icon")
        close.connect("clicked", lambda *_: self.close_popup())
        self.header.pack_start(close, False, False, 0)
        ctx = self.total.get_style_context()
        ctx.remove_class("total")
        ctx.add_class("headline")

        self.iface, self.gateway = default_route()
        self.prev_bytes = iface_bytes(self.iface) if self.iface else (0, 0)
        self.start_bytes = self.prev_bytes
        self.prev_time = time.monotonic()
        self.prev_sockets = {}
        self.prev_sample = None  # (time, interface bytes) when prev_sockets was taken
        self.ticks = 0

        # Traffic.
        self.section("Traffic")
        self.down = self.row("Download", "", DOWN)
        self.up = self.row("Upload", "", UP)

        self.section("Busiest apps")
        self.apps = Gtk.Grid(column_spacing=8, row_spacing=3)
        self.apps.set_margin_top(6)
        self.app_labels = []
        for r in range(TOP_APPS + 1):  # + the "Other traffic" row
            name = css_classes(Gtk.Label(xalign=0, hexpand=True, ellipsize=3), "row-name")
            dn = css_classes(Gtk.Label(xalign=1), "kv-val")
            upl = css_classes(Gtk.Label(xalign=1), "kv-val")
            dn.set_size_request(80, -1)
            upl.set_size_request(80, -1)
            self.apps.attach(name, 0, r, 1, 1)
            self.apps.attach(dn, 1, r, 1, 1)
            self.apps.attach(upl, 2, r, 1, 1)
            self.app_labels.append((name, dn, upl))
            for w in (name, dn, upl):  # empty rows are hidden in update_apps
                w.show()
                w.set_no_show_all(True)
        self.card.pack_start(self.apps, False, False, 0)
        note = css_classes(Gtk.Label(label="TCP per app (↓ / ↑); other traffic is UDP and QUIC, "
                                    "brief connections and packet headers", xalign=0, wrap=True), "note")
        self.card.pack_start(note, False, False, 0)

        # Connection details.
        self.section("Connection")
        self.details = kv_grid()
        self.card.pack_start(self.details, False, False, 0)
        pub = Gtk.Box(spacing=8)
        pub.set_margin_top(6)
        self.pub_btn = css_classes(Gtk.Button(label="Look up public IP"), "small")
        self.pub_btn.set_tooltip_text(f"Asks {PUBLIC_IP_URL.split('/')[2]} for your public address")
        self.pub_btn.connect("clicked", lambda *_: self.lookup_public())
        self.pub_label = css_classes(Gtk.Label(xalign=0, hexpand=True, selectable=True, wrap=True), "kv-val")
        pub.pack_start(self.pub_btn, False, False, 0)
        pub.pack_start(self.pub_label, True, True, 0)
        self.card.pack_start(pub, False, False, 0)

        # Health.
        self.section("Health")
        self.ping_rows = []
        for name, host in PING_TARGETS:
            target = host or self.gateway or "?"
            row = self.row(name, f"Ping {target}", DOWN if host is None else "#a855f7")
            self.ping_rows.append((row, host))
        self.health = kv_grid()
        self.card.pack_start(self.health, False, False, 0)
        self.portal_btn = css_classes(Gtk.Button(label="Open login page"), "small", "primary")
        self.portal_btn.set_halign(Gtk.Align.START)
        self.portal_btn.connect("clicked", lambda *_: subprocess.Popen(
            ["xdg-open", "http://neverssl.com"]))
        self.card.pack_start(self.portal_btn, False, False, 0)
        self.portal_btn.set_no_show_all(True)

        # VPN (hidden when none).
        self.vpn_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.card.pack_start(self.vpn_box, False, False, 0)
        self.vpn_box.set_no_show_all(True)

        # Saved networks.
        self.section("Saved WiFi networks")
        self.saved_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.card.pack_start(self.saved_box, False, False, 0)

        # Docker (collapsed).
        self.docker = Gtk.Expander(label="DOCKER NETWORKS")
        self.docker.set_margin_top(10)
        self.docker_grid = kv_grid()
        self.docker.add(self.docker_grid)
        self.card.pack_start(self.docker, False, False, 0)

        self.finish("Esc to close", refresh=False)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.ON_DEMAND)
        self.connect("key-press-event", self.on_key)

        self.prev_sockets = self.sample_sockets()[2]
        self.refresh_details()
        self.refresh_saved()
        self.refresh_docker()
        self.run_health(check=True)
        self.timeout_add(1000, self.tick)

    def on_key(self, _w, event):
        from gi.repository import Gdk
        if event.keyval == Gdk.KEY_Escape:
            self.close_popup()
        return False

    # ----- every second -------------------------------------------------------------------

    def tick(self):
        self.ticks += 1
        iface, gw = default_route()
        if iface != self.iface:
            self.iface, self.gateway = iface, gw
            self.prev_bytes = self.start_bytes = iface_bytes(iface) if iface else (0, 0)
            self.prev_sample = None  # the interface byte counts no longer compare
            self.refresh_details()
        now = time.monotonic()
        dt = max(now - self.prev_time, 1e-3)
        rx, tx = iface_bytes(self.iface) if self.iface else (0, 0)
        down = max(rx - self.prev_bytes[0], 0) / dt
        up = max(tx - self.prev_bytes[1], 0) / dt
        self.prev_bytes, self.prev_time = (rx, tx), now

        self.down.set(down, rate(down))
        self.up.set(up, rate(up))
        self.down.desc.set_text(f"{amount(rx - self.start_bytes[0])} while open · "
                                f"{amount(rx)} since connected")
        self.up.desc.set_text(f"{amount(tx - self.start_bytes[1])} while open · "
                              f"{amount(tx)} since connected")
        self.source.set_text(f"↓ {rate(down)}   ↑ {rate(up)}")

        if self.ticks % 2 == 0:
            self.background(self.sample_sockets, self.update_apps)
        if self.ticks % 2 == 1:
            self.run_health(check=self.ticks % 30 == 1)
        if self.ticks % 10 == 0:
            self.refresh_details()
        if self.ticks % 15 == 0:
            self.refresh_saved()
        return True

    def sample_sockets(self):
        """(time, interface bytes, sockets), taken together so they compare."""
        iface = self.iface
        return time.monotonic(), iface_bytes(iface) if iface else (0, 0), tcp_sockets()

    def update_apps(self, sample):
        when, nic, sockets = sample
        prev, self.prev_sample = self.prev_sample, (when, nic)
        per_app = defaultdict(lambda: [0, 0])
        for key, (app, sent, recv) in sockets.items():
            # Sockets opened since the last sample count in full.
            before = self.prev_sockets.get(key, (app, 0, 0))
            per_app[app][0] += max(recv - before[2], 0)
            per_app[app][1] += max(sent - before[1], 0)
        self.prev_sockets = sockets
        top = sorted(per_app.items(), key=lambda kv: -(kv[1][0] + kv[1][1]))
        top = [(app, rcv, snd) for app, (rcv, snd) in top if rcv + snd > 0][:TOP_APPS]
        elapsed = when - prev[0] if prev else 2.0
        if prev:
            # Whatever the card moved that the listed apps don't explain.
            other = (max(nic[0] - prev[1][0] - sum(t[1] for t in top), 0),
                     max(nic[1] - prev[1][1] - sum(t[2] for t in top), 0))
            if sum(other) >= OTHER_MIN * elapsed:
                top.append((OTHER_TRAFFIC, *other))
        for i, (name_l, dn_l, up_l) in enumerate(self.app_labels):
            if i < len(top):
                app, rcv, snd = top[i]
                name_l.set_text(app)
                dn_l.set_text(f"↓ {rate(rcv / elapsed)}")
                up_l.set_text(f"↑ {rate(snd / elapsed)}")
            else:
                name_l.set_text("Nothing busy" if i == 0 and not top else "")
                dn_l.set_text("")
                up_l.set_text("")
            for w in (name_l, dn_l, up_l):
                w.set_visible(bool(name_l.get_text()))
        return False

    # ----- connection details ---------------------------------------------------------------

    def refresh_details(self):
        def work():
            info = {}
            if not self.iface:
                return info
            ok, out = sh("nmcli", "-t", "-f", "GENERAL.CONNECTION,GENERAL.TYPE,GENERAL.HWADDR,"
                         "IP4.ADDRESS,IP4.GATEWAY,IP4.DNS,IP6.ADDRESS,DHCP4", "dev", "show", self.iface)
            for line in out.splitlines() if ok else []:
                key, _, val = line.partition(":")
                info.setdefault(key.split("[")[0], []).append(val)
            return info

        def done(info):
            first = lambda k, d="—": (info.get(k) or [d])[0]  # noqa: E731
            conn = first("GENERAL.CONNECTION", "Disconnected")
            self.total.set_text(conn if self.iface else "Offline")
            kv_set(self.details, "Interface", f"{self.iface or '—'} · {first('GENERAL.TYPE')}"
                                              f" · {first('GENERAL.HWADDR')}")
            kv_set(self.details, "IPv4", ", ".join(info.get("IP4.ADDRESS", ["—"])))
            ipv6 = [a for a in info.get("IP6.ADDRESS", []) if not a.startswith("fe80")]
            kv_set(self.details, "IPv6", ", ".join(ipv6) or "link-local only")
            kv_set(self.details, "Gateway", first("IP4.GATEWAY"))
            kv_set(self.details, "DNS", ", ".join(info.get("IP4.DNS", ["—"])))
            dhcp = " ".join(v for k, vals in info.items() if k.startswith("DHCP4") for v in vals)
            m = re.search(r"expiry = (\d+)", dhcp)
            if m:
                left = int(m.group(1)) - time.time()
                h, rem = divmod(max(int(left), 0), 3600)
                kv_set(self.details, "DHCP lease", f"{h}h {rem // 60:02d}m left")
            return False
        self.background(work, done)
        return False

    def lookup_public(self):
        self.pub_btn.set_sensitive(False)
        self.pub_label.set_text("Looking up…")

        def work():
            try:
                req = urllib.request.Request(PUBLIC_IP_URL, headers={"User-Agent": "curl/8"})
                with urllib.request.urlopen(req, timeout=6) as r:
                    return json.load(r)
            except Exception as e:
                return {"error": str(e)}

        def done(d):
            self.pub_btn.set_sensitive(True)
            if "error" in d:
                self.pub_label.set_text(f"Failed: {d['error']}")
            else:
                place = ", ".join(filter(None, (d.get("city"), d.get("country"))))
                org = re.sub(r"^AS\d+\s*", "", d.get("org", ""))
                self.pub_label.set_text(" · ".join(filter(None, (d.get("ip"), place, org))))
            return False
        self.background(work, done)

    # ----- health ---------------------------------------------------------------------------

    def run_health(self, check=False):
        targets = [(row, host or self.gateway) for row, host in self.ping_rows]

        def work():
            pings = [(row, host, ping(host) if host else None) for row, host in targets]
            t0 = time.monotonic()
            try:
                socket.getaddrinfo(DNS_TEST_NAME, 443)
                dns = (time.monotonic() - t0) * 1000
            except OSError:
                dns = None
            args = ["nmcli", "networking", "connectivity"] + (["check"] if check else [])
            _ok, conn = sh(*args, timeout=10)
            return pings, dns, conn

        def done(result):
            pings, dns, conn = result
            for row, host, ms in pings:
                row.desc.set_text(f"Ping {host or '—'}")
                if ms is None:
                    row.set(0.0, "no reply", "hot")
                else:
                    row.set(ms, f"{ms:.0f} ms", "hot" if ms > 200 else "warm" if ms > 80 else None)
            kv_set(self.health, "DNS lookup", f"{dns:.0f} ms ({DNS_TEST_NAME})" if dns is not None
                   else "failed")
            labels = {"full": "Internet OK", "limited": "Limited (no internet)",
                      "portal": "Captive portal: log in needed", "none": "No network",
                      "unknown": "Unknown"}
            kv_set(self.health, "Connectivity", labels.get(conn, conn))
            val = self.health.rows["Connectivity"]
            ctx = val.get_style_context()
            ctx.remove_class("status-ok")
            ctx.remove_class("status-bad")
            ctx.add_class("status-ok" if conn == "full" else "status-bad")
            self.portal_btn.set_visible(conn == "portal")
            return False
        self.background(work, done)

    # ----- VPN and saved networks -----------------------------------------------------------

    def refresh_saved(self):
        def work():
            ok, out = sh("nmcli", "-t", "-f", "NAME,UUID,TYPE,AUTOCONNECT,ACTIVE", "con", "show")
            rows = []
            for line in out.splitlines() if ok else []:
                parts = [p.replace("\\:", ":") for p in re.split(r"(?<!\\):", line)]
                if len(parts) == 5:
                    rows.append(parts)
            return rows

        def done(rows):
            wifi = [r for r in rows if r[2] == "802-11-wireless"]
            vpns = [r for r in rows if r[2] in ("vpn", "wireguard")]
            self.build_saved(wifi)
            self.build_vpns(vpns)
            return False
        self.background(work, done)

    def build_saved(self, wifi):
        for child in self.saved_box.get_children():
            child.destroy()
        if not wifi:
            self.saved_box.pack_start(css_classes(Gtk.Label(label="None", xalign=0), "empty"),
                                      False, False, 0)
        for name, uuid, _type, auto, active in wifi:
            row = Gtk.Box(spacing=8)
            row.set_margin_top(6)
            label = css_classes(Gtk.Label(label=name, xalign=0, hexpand=True, ellipsize=3), "row-name")
            row.pack_start(label, True, True, 0)
            if active == "yes":
                row.pack_start(css_classes(Gtk.Label(label="CONNECTED", valign=Gtk.Align.CENTER), "tag"),
                               False, False, 0)
            row.pack_start(css_classes(Gtk.Label(label="Auto"), "row-desc"), False, False, 0)
            sw = Gtk.Switch(active=auto == "yes", valign=Gtk.Align.CENTER,
                            tooltip_text="Connect automatically when in range")
            sw.connect("notify::active", lambda s, _p, u=uuid: self.nm_action(
                "con", "modify", u, "connection.autoconnect", "yes" if s.get_active() else "no"))
            row.pack_start(sw, False, False, 0)
            forget = css_classes(Gtk.Button(label="Forget"), "small", "danger")
            forget.armed = 0

            def on_forget(btn, u=uuid):
                # Two clicks within 3 s: forgetting deletes the saved password.
                if time.monotonic() - btn.armed > 3:
                    btn.armed = time.monotonic()
                    btn.set_label("Really?")
                    self.timeout_add(3000, lambda: btn.get_parent() and btn.set_label("Forget") and False)
                    return
                self.nm_action("con", "delete", u)
            forget.connect("clicked", on_forget)
            row.pack_start(forget, False, False, 0)
            self.saved_box.pack_start(row, False, False, 0)
        self.saved_box.show_all()

    def build_vpns(self, vpns):
        for child in self.vpn_box.get_children():
            child.destroy()
        if not vpns:
            self.vpn_box.hide()
            return
        self.vpn_box.pack_start(css_classes(Gtk.Label(label="VPN", xalign=0), "section"),
                                False, False, 0)
        for name, uuid, kind, _auto, active in vpns:
            row = Gtk.Box(spacing=8)
            row.set_margin_top(6)
            row.pack_start(css_classes(Gtk.Label(label=name, xalign=0, hexpand=True), "row-name"),
                           True, True, 0)
            row.pack_start(css_classes(Gtk.Label(label=kind), "row-desc"), False, False, 0)
            sw = Gtk.Switch(active=active == "yes", valign=Gtk.Align.CENTER)
            sw.connect("notify::active", lambda s, _p, u=uuid: self.nm_action(
                "con", "up" if s.get_active() else "down", u))
            row.pack_start(sw, False, False, 0)
            self.vpn_box.pack_start(row, False, False, 0)
        for child in self.vpn_box.get_children():
            child.show_all()
        self.vpn_box.show()

    def nm_action(self, *args):
        def done(result):
            ok, out = result
            if not ok:
                self.pub_label.set_text("")
                kv_set(self.health, "Last action", f"failed: {out.split('Error:')[-1].strip()}")
            self.refresh_saved()
            return False
        self.background(lambda: sh("nmcli", *args, timeout=30), done)

    # ----- docker ----------------------------------------------------------------------------

    def refresh_docker(self):
        def work():
            ok, out = sh("docker", "network", "ls", "--no-trunc", "--format", "{{.ID}} {{.Name}}")
            names = dict(line.split(" ", 1) for line in out.splitlines()) if ok else {}
            ok, out = sh("ip", "-j", "addr")
            nets = []
            for link in json.loads(out) if ok else []:
                ifname = link.get("ifname", "")
                if ifname != "docker0" and not ifname.startswith("br-"):
                    continue
                addr = next((f"{a['local']}/{a['prefixlen']}" for a in link.get("addr_info", [])
                             if a.get("family") == "inet"), "—")
                name = "docker0 (default bridge)" if ifname == "docker0" else next(
                    (n for i, n in names.items() if i.startswith(ifname[3:])), ifname)
                nets.append((name, addr, link.get("operstate", "")))
            return nets

        def done(nets):
            self.docker.set_label(f"DOCKER NETWORKS ({len(nets)})")
            for name, addr, state in sorted(nets):
                kv_set(self.docker_grid, name, f"{addr} · {state.lower()}")
            self.docker.set_visible(bool(nets))
            return False
        self.background(work, done)


if __name__ == "__main__":
    run(NetworkPopup, "network-popup")
