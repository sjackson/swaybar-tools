#!/usr/bin/env python3
"""USB popup for the swaybar.

Every USB socket on the machine and what is plugged into it (name, kind, link
speed, driver, power state, mounted storage), the USB-C port's charger and
power role, and the built-in USB devices (camera, Bluetooth...). Reads sysfs
only, so it never wakes a sleeping device. Click the card to close;
"toggle" opens/closes it.
"""
if __name__ == "__main__":
    import popupctl
    popupctl.fast_path("usb-popup")  # "toggle": hand the click to popupd before loading GTK

import os
from pathlib import Path

from popup_common import Gtk, Popup, add_css, read, run

USB = Path("/sys/bus/usb/devices")
TYPEC = Path("/sys/class/typec")
UDEV = Path("/run/udev/data")
HUB = "09"

EXTRA_CSS = """
.port-name { font-size: 12px; font-weight: 700; margin-top: 10px; }
.port-cap { font-size: 10px; color: @dim; margin-top: 10px; }
.warn { font-size: 10px; color: @warm; }
.fault { font-size: 10px; color: @hot; }
.empty { font-size: 11px; color: @dim; }
"""

# Interface class -> (what it is, icon). The first interface we know wins.
KINDS = {
    "01": ("Audio", "audio-headphones-symbolic"),
    "02": ("Network", "network-wired-symbolic"),
    "03": ("Input device", "input-gaming-symbolic"),
    "06": ("Camera / phone", "camera-photo-symbolic"),
    "07": ("Printer", "printer-symbolic"),
    "08": ("Storage", "drive-removable-media-symbolic"),
    "09": ("Hub", "media-removable-symbolic"),
    "0a": ("Network", "network-wired-symbolic"),
    "0b": ("Smart card reader", "auth-smartcard-symbolic"),
    "0e": ("Camera", "camera-web-symbolic"),
    "10": ("Audio / video", "camera-video-symbolic"),
    "e0": ("Wireless", "network-wireless-symbolic"),
}
KEYBOARD, MOUSE = ("Keyboard", "input-keyboard-symbolic"), ("Mouse", "input-mouse-symbolic")
BLUETOOTH = ("Bluetooth", "bluetooth-symbolic")
OTHER = ("USB device", "media-removable-symbolic")


def number(text, default=0.0):
    try:
        return float(text)
    except (TypeError, ValueError):
        return default


def milli(text):
    """'5000mV' / '3000mA' -> 5.0 / 3.0"""
    return number((text or "").rstrip("mVA")) / 1000


def selected(text):
    """sysfs choice lists mark the current one: 'source [sink]' -> 'sink'."""
    text = text or ""
    if "[" in text:
        return text.split("[", 1)[1].split("]", 1)[0]
    return text.strip()


def link_name(path):
    try:
        return os.path.basename(os.readlink(path))
    except OSError:
        return None


def rate(mbps):
    return f"{mbps:g} Mb/s" if mbps < 1000 else f"{mbps / 1000:g} Gb/s"


def generation(mbps):
    return "USB 1" if mbps <= 12 else "USB 2" if mbps <= 480 else "USB 3" if mbps < 40000 else "USB4"


def size(b):
    gb = b / 1e9
    return f"{gb:.0f} GB" if gb >= 10 else f"{gb:.1f} GB" if gb >= 1 else f"{b / 1e6:.0f} MB"


def kind(dev_class, interfaces):
    """(label, icon) from the device class or its interfaces' classes."""
    if dev_class == HUB:
        return KINDS[HUB]
    hid = {proto for cls, sub, proto in interfaces if cls == "03" and sub == "01"}
    if {"01", "02"} <= hid:
        return "Keyboard and mouse", KEYBOARD[1]
    for cls, sub, proto in interfaces:
        if cls == "03" and sub == "01" and proto in ("01", "02"):
            return KEYBOARD if proto == "01" else MOUSE
        if cls == "e0" and sub == "01" and proto == "01":
            return BLUETOOTH
        if cls in KINDS:
            return KINDS[cls]
    return OTHER


def udev_names(dev):
    """(vendor, model) from udev's hardware database, for devices that do not
    name themselves (built-in Bluetooth, many cheap gadgets)."""
    props = {}
    for line in (read(UDEV / f"c{read(dev / 'dev', '')}", "") or "").splitlines():
        if line.startswith("E:") and "=" in line:
            key, value = line[2:].split("=", 1)
            props[key] = value
    return props.get("ID_VENDOR_FROM_DATABASE"), props.get("ID_MODEL_FROM_DATABASE")


def mount_table():
    table = {}
    for line in (read("/proc/self/mounts", "") or "").splitlines():
        fields = line.split()
        if len(fields) >= 2:
            target = fields[1].replace("\\040", " ").replace("\\011", "\t")
            table.setdefault(fields[0], []).append(target)
    return table


def storage(dev, mounts):
    """((disk, bytes, mount points), ...) for disks that hang off this device."""
    prefix = str(dev.resolve()) + "/"
    disks = []
    for block in sorted(Path("/sys/block").iterdir()):
        if not str(block.resolve()).startswith(prefix):
            continue
        places = []
        for part in [block, *sorted(block.glob(block.name + "*"))]:
            places += mounts.get(f"/dev/{part.name}", [])
        disks.append((block.name, int(number(read(block / "size"))) * 512, tuple(places)))
    return tuple(disks)


def device(name, mounts):
    """Everything we show about one USB device, as plain data (compared
    between refreshes to decide whether to rebuild)."""
    path = USB / name
    interfaces = sorted(path.glob(f"{name}:*"))
    classes = [(read(i / "bInterfaceClass", ""), read(i / "bInterfaceSubClass", ""),
                read(i / "bInterfaceProtocol", "")) for i in interfaces]
    drivers = sorted({link_name(i / "driver") for i in interfaces} - {None})
    dev_class = read(path / "bDeviceClass", "00")
    product, maker = read(path / "product"), read(path / "manufacturer")
    db_maker, db_product = udev_names(path) if not (product and maker) else (None, None)
    label, icon = kind(dev_class, classes)
    children = ()
    if dev_class == HUB and interfaces:
        ports = sorted(interfaces[0].glob(f"{name}-port*"), key=lambda p: int(p.name.rsplit("port", 1)[1]))
        children = tuple(device(child, mounts) for child in
                         (link_name(p / "device") for p in ports) if child)
    return {
        "sysname": name,
        "name": product or db_product or f"{read(path / 'idVendor', '?')}:{read(path / 'idProduct', '?')}",
        "vendor": maker or db_maker or "",
        "kind": label,
        "icon": icon,
        "hub": dev_class == HUB,
        "ports": int(number(read(path / "maxchild"))),
        "speed": number(read(path / "speed")),
        "version": number(read(path / "version")),
        "drivers": tuple(drivers),
        "asleep": read(path / "power/runtime_status") == "suspended",
        "max_power": read(path / "bMaxPower", ""),
        "storage": storage(path, mounts) if any(c[0] == "08" for c in classes) else (),
        "children": children,
    }


def typec(name):
    """Power and data roles of a USB-C port, and what its partner can supply."""
    port = TYPEC / name
    partner = port / f"{name}-partner"
    info = {"name": name, "power_role": selected(read(port / "power_role")),
            "data_role": selected(read(port / "data_role")),
            "partner": partner.is_dir(), "watts": None, "pps": False}
    if not info["partner"] or info["power_role"] != "sink":
        return info  # what the partner could supply only matters when it charges us
    watts = []
    for pdo in (partner / "usb_power_delivery" / "source-capabilities").glob("*_supply"):
        if pdo.name.endswith(":fixed_supply"):
            watts.append(milli(read(pdo / "voltage")) * milli(read(pdo / "maximum_current")))
        elif pdo.name.endswith(":programmable_supply"):
            info["pps"] = True
    if watts:
        info["watts"] = max(watts)
    else:  # no Power Delivery: plain Type-C current advertisement at 5 V
        info["watts"] = {"1.5A": 7.5, "3.0A": 15.0}.get(read(port / "power_operation_mode"))
    return info


def scan():
    """(sockets, built-in devices). A socket is one physical connector: the
    USB 2 and USB 3 halves of a port (peer links) and both buses of a USB-C
    port (connector link) are merged."""
    mounts = mount_table()
    ports = {}
    for hub in sorted(USB.glob("usb*"), key=lambda p: int(p.name[3:])):
        bus = hub.name[3:]
        for p in (hub / f"{bus}-0:1.0").glob(f"usb{bus}-port*"):
            ports[p.name] = {
                "number": int(p.name.rsplit("port", 1)[1]),
                "speed": number(read(hub / "speed")),
                "type": read(p / "connect_type", "unknown"),
                "peer": link_name(p / "peer"),
                "connector": link_name(p / "connector"),
                "over_current": int(number(read(p / "over_current_count"))),
                "device": link_name(p / "device"),
            }

    parent = {n: n for n in ports}

    def find(n):
        while parent[n] != n:
            n = parent[n]
        return n
    first_on_connector = {}
    for n, p in ports.items():
        if p["peer"] in parent:
            parent[find(p["peer"])] = find(n)
        if p["connector"]:
            parent[find(first_on_connector.setdefault(p["connector"], n))] = find(n)
    groups = {}
    for n in ports:
        groups.setdefault(find(n), []).append(ports[n])

    sockets, builtin, linked = [], [], set()
    for members in groups.values():
        types = {m["type"] for m in members} - {"not used"}
        devices = tuple(device(m["device"], mounts) for m in members if m["device"])
        connector = next((m["connector"] for m in members if m["connector"]), None)
        if not types:
            continue
        if types == {"hardwired"}:
            builtin += devices
            continue
        if "hotplug" not in types and not devices and not connector:
            continue  # firmware does not say; only show it when something is in it
        linked.add(connector)
        sockets.append({
            "usb_c": connector is not None,
            "order": min(m["number"] for m in members),
            "speed": max(m["speed"] for m in members),
            "over_current": sum(m["over_current"] for m in members),
            "devices": devices,
            "typec": typec(connector) if connector else None,
        })
    for port in sorted(TYPEC.glob("port*")):  # USB-C ports the kernel did not tie to a USB port
        if "-" not in port.name and "." not in port.name and port.name not in linked:
            sockets.append({"usb_c": True, "order": 1000, "speed": 0, "over_current": 0,
                            "devices": (), "typec": typec(port.name)})
    sockets.sort(key=lambda s: (s["usb_c"], s["order"]))
    return tuple(sockets), tuple(builtin)


def count(devices):
    """Devices, not counting hubs, including what hangs off hubs."""
    return sum((0 if d["hub"] else 1) + count(d["children"]) for d in devices)


def icon_name(name):
    theme = Gtk.IconTheme.get_default()
    return name if theme.has_icon(name) else OTHER[1]


def label(text, *classes, **kwargs):
    widget = Gtk.Label(label=text, xalign=0, **kwargs)
    for c in classes:
        widget.get_style_context().add_class(c)
    return widget


class UsbPopup(Popup):
    def __init__(self):
        super().__init__("USB", "plugged in", "usb-popup")
        add_css(EXTRA_CSS)
        self.body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.card.pack_start(self.body, False, False, 0)
        self.signature = None
        self.finish()
        self.update()

    def update(self):
        snapshot = scan()
        signature = repr(snapshot)
        if signature != self.signature:  # rebuild only on change: no flicker
            self.signature = signature
            self.rebuild(*snapshot)
        return True

    def rebuild(self, sockets, builtin):
        for child in self.body.get_children():
            child.destroy()

        self.total.set_text(str(sum(count(s["devices"]) for s in sockets)))
        used = sum(1 for s in sockets if s["devices"] or (s["typec"] or {}).get("partner"))
        parts = [f"{used} of {len(sockets)} port{'s' if len(sockets) != 1 else ''} in use"]
        for s in sockets:
            c = s["typec"]
            if c and c["partner"] and c["power_role"] == "sink":
                parts.append("charging over USB-C" + (f", up to {c['watts']:.0f} W" if c["watts"] else ""))
        self.source.set_text(" · ".join(parts))

        self.add_section("Ports")
        numbers = {}
        for s in sockets:
            numbers[s["usb_c"]] = numbers.get(s["usb_c"], 0) + 1
        seen = {}
        for s in sockets:
            name = "USB-C" if s["usb_c"] else "USB-A"
            if numbers[s["usb_c"]] > 1:
                seen[s["usb_c"]] = seen.get(s["usb_c"], 0) + 1
                name += f" {seen[s['usb_c']]}"
            self.add_socket(name, s)
        if not sockets:
            self.body.pack_start(label("No USB ports found", "empty", margin_top=6), False, False, 0)

        if builtin:
            self.add_section("Built-in")
            for d in builtin:
                self.add_device(d, 0)
        self.body.show_all()

    def add_section(self, title):
        self.body.pack_start(label(title.upper(), "section"), False, False, 0)

    def add_socket(self, name, s):
        head = Gtk.Box(spacing=8)
        head.pack_start(label(name, "port-name"), True, True, 0)
        if s["speed"]:
            head.pack_start(label(f"{generation(s['speed'])} · up to {rate(s['speed'])}", "port-cap"),
                            False, False, 0)
        self.body.pack_start(head, False, False, 0)

        if s["over_current"]:
            self.body.pack_start(label(
                f"Over-current {s['over_current']}× since boot: a device drew more power than the port gives",
                "fault", wrap=True, max_width_chars=40), False, False, 0)

        c = s["typec"]
        if c and c["partner"] and not s["devices"]:
            if c["power_role"] == "sink":
                what, icon = "Charger", "ac-adapter-symbolic"
                detail = "Charging this computer"
            else:
                what, icon = "Powered device", "battery-symbolic"
                detail = "This computer supplies power"
            text = self.add_line(icon, what, detail, f"{c['watts']:.0f} W" if c["watts"] else "")
            if c["watts"]:
                text.pack_start(label("most it can supply" + (" · PPS" if c["pps"] else ""), "note"),
                                False, False, 0)
        elif c and c["partner"]:
            role = ("Charging this computer" if c["power_role"] == "sink"
                    else "This computer supplies power")
            self.body.pack_start(label(f"{role} {self.power_text(c)}".strip(), "note", margin_top=4),
                                 False, False, 0)

        for d in s["devices"]:
            self.add_device(d, 0, port_speed=s["speed"])
        if not s["devices"] and not (c and c["partner"]):
            self.body.pack_start(label("Empty", "empty", margin_top=2), False, False, 0)

    @staticmethod
    def power_text(c):
        text = f"up to {c['watts']:.0f} W" if c["watts"] else ""
        if c["pps"]:
            text += " · PPS" if text else "PPS"
        return text

    def add_line(self, icon, title, desc, value, depth=0):
        """Icon, title, description and a value on the right. Returns the text box
        so callers can add detail lines under it."""
        row = Gtk.Box(spacing=10, margin_top=6, margin_start=depth * 18)
        image = Gtk.Image.new_from_icon_name(icon_name(icon), Gtk.IconSize.BUTTON)
        image.set_pixel_size(20)
        image.set_valign(Gtk.Align.START)
        row.pack_start(image, False, False, 0)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        text.pack_start(label(title, "row-name", ellipsize=3, max_width_chars=26), False, False, 0)
        if desc:
            text.pack_start(label(desc, "row-desc", ellipsize=3, max_width_chars=34), False, False, 0)
        row.pack_start(text, True, True, 0)
        if value:
            row.pack_start(label(value, "row-value", valign=Gtk.Align.START), False, False, 0)
        self.body.pack_start(row, False, False, 0)
        return text

    def add_device(self, d, depth, port_speed=0):
        desc = " · ".join(p for p in (d["kind"], d["vendor"]) if p)
        text = self.add_line(d["icon"], d["name"], desc, rate(d["speed"]) if d["speed"] else "", depth)

        details = []
        if d["hub"]:
            details.append(f"{d['ports']} ports")
        if d["drivers"]:
            details.append(", ".join(d["drivers"]))
        elif not d["hub"]:
            details.append("no driver")
        if d["max_power"] and d["max_power"] != "0mA":
            details.append(f"draws up to {d['max_power'].replace('mA', ' mA')}")
        if d["asleep"]:
            details.append("asleep")
        text.pack_start(label(" · ".join(details), "note", ellipsize=3, max_width_chars=36), False, False, 0)

        for disk, nbytes, places in d["storage"]:
            where = ", ".join(places) if places else "not mounted"
            text.pack_start(label(f"{disk} · {size(nbytes)} · {where}", "note", ellipsize=2,
                                  max_width_chars=36), False, False, 0)

        # A USB 3 device on a USB 3 port that only linked at USB 2 speed:
        # usually a USB 2 cable, or it is not pushed all the way in.
        if port_speed >= 5000 and d["version"] >= 3 and 0 < d["speed"] <= 480:
            text.pack_start(label("USB 3 device running at USB 2 speed: check the cable",
                                  "warn", ellipsize=3, max_width_chars=36), False, False, 0)

        for child in d["children"]:
            self.add_device(child, depth + 1, port_speed=d["speed"])


if __name__ == "__main__":
    run(UsbPopup, "usb-popup")
