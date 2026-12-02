#!/usr/bin/env python3
"""Power meters popup for the swaybar.

Live power draw from every meter the laptop exposes, with a one-minute
history graph per meter. Click the card to close; "toggle" opens/closes it.
"""
if __name__ == "__main__":
    import popupctl
    popupctl.fast_path("power-popup")  # "toggle": hand the click to popupd before loading GTK

from pathlib import Path

from popup_common import GLib, Popup, read, run

POWERCAP = Path("/sys/class/powercap")
PSU = Path("/sys/class/power_supply")

# (RAPL domain name, label, description, colour)
RAPL_METERS = [
    ("psys", "Platform", "Whole system as seen by the CPU", "#3b82f6"),
    ("package-0", "CPU package", "Cores, graphics and memory controller", "#f97316"),
    ("core", "CPU cores", "Compute cores only", "#ef4444"),
    ("uncore", "Graphics", "Intel UHD 620 and cache", "#a855f7"),
    ("dram", "Memory", "RAM", "#14b8a6"),
]
BATTERY_COLOUR = "#22c55e"


class RaplMeter:
    """Turns a cumulative RAPL energy counter into watts."""

    def __init__(self, directory):
        self.dir = directory
        self.wrap = int(read(directory / "max_energy_range_uj", "0") or 0)
        self.last = None

    def sample(self):
        """Watts since last call, or None if unreadable."""
        raw = read(self.dir / "energy_uj")
        if raw is None:
            return None
        now = (int(raw), GLib.get_monotonic_time())
        prev, self.last = self.last, now
        if prev is None:
            return 0.0
        de = now[0] - prev[0]
        if de < 0:
            de += self.wrap
        dt = (now[1] - prev[1]) / 1e6
        return de / dt / 1e6 if dt > 0 else 0.0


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
            d = find_rapl(name)
            if d is not None:
                meter = RaplMeter(d)
                meter.sample()  # prime; first reading appears after one second
                self.rapl.append((name, meter, self.row(label, desc, colour)))
        self.battery = self.row("Battery", "Charge / discharge rate", BATTERY_COLOUR)
        self.finish()

    def update(self):
        on_ac = read(PSU / "AC" / "online") == "1"
        readings = {}
        for name, meter, row in self.rapl:
            w = meter.sample()
            readings[name] = w
            row.set(w, "no access" if w is None else f"{w:5.1f} W")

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
