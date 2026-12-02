#!/usr/bin/env python3
"""Power meters popup for the swaybar.

Live power draw from every meter the laptop exposes, with a one-minute
history graph per meter. The RAPL meters are root-only; the rapl-watts helper
(rapl-watts/) publishes one-second averages of them in /run/rapl-watts/watts. Click the card to close; "toggle" opens/closes it.
"""
if __name__ == "__main__":
    import popupctl
    popupctl.fast_path("power-popup")  # "toggle": hand the click to popupd before loading GTK

import time
from pathlib import Path

from popup_common import Popup, read, run

POWERCAP = Path("/sys/class/powercap")
PSU = Path("/sys/class/power_supply")
RAPL_WATTS = Path("/run/rapl-watts/watts")
STALE = 5  # seconds: the helper rewrites the file every second

# (RAPL domain name, label, description, colour)
RAPL_METERS = [
    ("psys", "Platform", "Whole system as seen by the CPU", "#3b82f6"),
    ("package-0", "CPU package", "Cores, graphics and memory controller", "#f97316"),
    ("core", "CPU cores", "Compute cores only", "#ef4444"),
    ("uncore", "Graphics", "Intel UHD 620 and cache", "#a855f7"),
    ("dram", "Memory", "RAM", "#14b8a6"),
]
BATTERY_COLOUR = "#22c55e"


def rapl_watts():
    """{domain: watts} from the rapl-watts helper, or None if it is not running."""
    try:
        if time.time() - RAPL_WATTS.stat().st_mtime > STALE:
            return None
        text = RAPL_WATTS.read_text()
    except OSError:
        return None
    watts = {}
    for line in text.splitlines():
        try:
            name, value = line.split()
            watts[name] = float(value)
        except ValueError:
            continue
    return watts


def find_rapl(name):
    # Only the MSR interface (intel-rapl:*); intel-rapl-mmio duplicates package/dram.
    for d in sorted(POWERCAP.glob("intel-rapl:*")):
        if read(d / "name") == name:
            return d
    return None


def battery_watts():
    """Signed watts: positive charging, negative discharging, None if unknown."""
    bat = PSU / "BAT0"
    cur, volt = read(bat / "current_now"), read(bat / "voltage_now")
    if cur is None or volt is None:
        return None
    w = int(cur) * int(volt) / 1e12
    status = read(bat / "status", "")
    if status == "Discharging":
        return -w
    if status == "Charging":
        return w
    return 0.0


def charger_info():
    for d in PSU.glob("ucsi-source-psy-*"):
        if read(d / "online") == "1":
            v = int(read(d / "voltage_max", "0")) / 1e6
            a = int(read(d / "current_max", "0")) / 1e6
            if v and a:
                return f"USB-C charger · {v * a:.0f} W max"
    return "AC adapter"


class PowerPopup(Popup):
    def __init__(self):
        super().__init__("POWER DRAW", "W", "power-popup")
        self.rapl = []
        for name, label, desc, colour in RAPL_METERS:
            if find_rapl(name) is not None:
                self.rapl.append((name, self.row(label, desc, colour)))
        self.battery = self.row("Battery", "Charge / discharge rate", BATTERY_COLOUR)
        self.finish()

    def update(self):
        on_ac = read(PSU / "AC" / "online") == "1"
        readings = rapl_watts()
        for name, row in self.rapl:
            w = None if readings is None else readings.get(name)
            row.set(w, "rapl-watts not running" if readings is None
                    else "n/a" if w is None else f"{w:5.1f} W")
        readings = readings or {}

        bw = battery_watts()
        cap = read(PSU / "BAT0" / "capacity", "?")
        if bw is None:
            self.battery.set(None, "n/a")
        elif bw > 0.05:
            self.battery.set(bw, f"+{bw:4.1f} W")
        elif bw < -0.05:
            self.battery.set(-bw, f"−{-bw:4.1f} W")
        else:
            self.battery.set(0.0, "idle")

        if on_ac:
            total = readings.get("psys")
            self.source.set_text(f"On AC · {charger_info()} · battery {cap}%")
        else:
            total = -bw if bw is not None else None
            self.source.set_text(f"On battery · {cap}%")
        self.total.set_text("—" if total is None else f"{total:.1f}")
        return True


if __name__ == "__main__":
    run(PowerPopup, "power-popup")
