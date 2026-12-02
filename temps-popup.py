#!/usr/bin/env python3
"""Temperatures popup for the swaybar.

CPU package and per-core temperatures, NVMe and WiFi temperatures and fan
speed, each with a one-minute history graph. Click the card to close;
"toggle" opens/closes it.
"""
if __name__ == "__main__":
    import popupctl
    popupctl.fast_path("temps-popup")  # "toggle": hand the click to popupd before loading GTK

from pathlib import Path

from popup_common import Popup, read, run

HWMON = Path("/sys/class/hwmon")
CORE_COLOURS = ["#ef4444", "#ec4899", "#a855f7", "#6366f1", "#0ea5e9", "#06b6d4",
                "#84cc16", "#eab308"]
WARM, HOT = 70, 85  # °C


def hwmon(name):
    for d in sorted(HWMON.glob("hwmon*")):
        if read(d / "name") == name:
            return d
    return None


def celsius(path):
    raw = read(path)
    try:
        return int(raw) / 1000
    except (TypeError, ValueError):
        return None  # e.g. WiFi sensor while the radio is off


def level(t):
    return "hot" if t >= HOT else "warm" if t >= WARM else None


class TempsPopup(Popup):
    def __init__(self):
        super().__init__("CPU TEMPERATURE", "°C", "temps-popup")
        self.cpu = []  # (input path, row, is_package)
        self.devices = []  # (input path, row)
        self.fan = None

        cpu = hwmon("coretemp")
        if cpu:
            self.section("CPU")
            inputs = sorted(cpu.glob("temp*_input"), key=lambda p: int(p.name[4:-6]))
            core_i = 0
            for inp in inputs:
                label = read(str(inp).replace("_input", "_label"), inp.name)
                if label.startswith("Package"):
                    row = self.row("Package", "Whole CPU die", "#f97316", lo=20, hi=100)
                    self.cpu.append((inp, row, True))
                else:
                    colour = CORE_COLOURS[core_i % len(CORE_COLOURS)]
                    core_i += 1
                    row = self.row(label, "", colour, lo=20, hi=100)
                    row.desc.hide()
                    row.desc.set_no_show_all(True)
                    self.cpu.append((inp, row, False))

        devices = [("nvme", "NVMe SSD", "Composite", "#14b8a6"),
                   ("iwlwifi_1", "WiFi", "Intel wireless card", "#3b82f6")]
        found = [(hwmon(n), *rest) for n, *rest in devices]
        found = [f for f in found if f[0]]
        if found:
            self.section("Devices")
            for d, label, desc, colour in found:
                self.devices.append((d / "temp1_input", self.row(label, desc, colour, lo=20, hi=100)))

        dell = hwmon("dell_smm")
        if dell and (dell / "fan1_input").exists():
            self.section("Cooling")
            self.fan_max = int(read(dell / "fan1_max", "7000") or 7000)
            self.fan_path = dell / "fan1_input"
            self.fan = self.row("Fan", f"0 – {self.fan_max} rpm", "#64748b", lo=0, hi=self.fan_max)

        self.finish()
        self.update()

    def update(self):
        package = None
        cores = []
        for inp, row, is_package in self.cpu:
            t = celsius(inp)
            if t is None:
                row.set(None, "n/a")
                continue
            row.set(t, f"{t:.0f} °C", level(t))
            if is_package:
                package = t
            else:
                cores.append(t)

        for inp, row in self.devices:
            t = celsius(inp)
            if t is None:
                row.set(None, "off")
            else:
                row.set(t, f"{t:.0f} °C", level(t))

        fan_text = ""
        if self.fan:
            rpm = int(read(self.fan_path, "0") or 0)
            self.fan.set(rpm, "idle" if rpm == 0 else f"{rpm} rpm")
            fan_text = "Fan idle" if rpm == 0 else f"Fan {rpm} rpm"

        if package is None and cores:
            package = max(cores)
        self.total.set_text("—" if package is None else f"{package:.0f}")
        parts = []
        if cores:
            parts.append(f"Hottest core {max(cores):.0f} °C")
        if fan_text:
            parts.append(fan_text)
        self.source.set_text(" · ".join(parts))
        return True


if __name__ == "__main__":
    run(TempsPopup, "temps-popup")
