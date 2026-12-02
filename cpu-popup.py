#!/usr/bin/env python3
"""CPU usage popup for the swaybar.

Overall usage with a one-minute graph, a small graph per thread with its
clock speed, and the busiest processes. Click the card to close; "toggle"
opens/closes it.
"""
if __name__ == "__main__":
    import popupctl
    popupctl.fast_path("cpu-popup")  # "toggle": hand the click to popupd before loading GTK

import os
from pathlib import Path

from popup_common import Gtk, Popup, Sparkline, read, run

THREAD_COLOURS = ["#ef4444", "#f97316", "#eab308", "#84cc16",
                  "#14b8a6", "#0ea5e9", "#6366f1", "#a855f7"]
TOP_N = 5
CLK_TCK = os.sysconf("SC_CLK_TCK")
WARM, HOT = 70, 90  # % usage


def level(pct):
    return "hot" if pct >= HOT else "warm" if pct >= WARM else None


def cpu_times():
    """{"cpu": (busy, total), "cpu0": ...} from /proc/stat, in jiffies."""
    out = {}
    for line in read("/proc/stat", "").splitlines():
        if not line.startswith("cpu"):
            break
        name, *vals = line.split()
        vals = list(map(int, vals[:8]))
        idle = vals[3] + vals[4]  # idle + iowait
        out[name] = (sum(vals) - idle, sum(vals), vals[0] + vals[1], vals[2])
    return out


def process_times():
    """{pid: (name, utime+stime jiffies)} for every process."""
    out = {}
    for d in os.scandir("/proc"):
        if not d.name.isdigit():
            continue
        stat = read(f"/proc/{d.name}/stat")
        if not stat:
            continue
        # comm is in parentheses and may contain spaces.
        name = stat[stat.find("(") + 1:stat.rfind(")")]
        fields = stat[stat.rfind(")") + 2:].split()
        out[int(d.name)] = (name, int(fields[11]) + int(fields[12]))
    return out


def freq_ghz(cpu):
    raw = read(f"/sys/devices/system/cpu/{cpu}/cpufreq/scaling_cur_freq")
    return int(raw) / 1e6 if raw else None


class Cell:
    """Compact per-thread tile: name, usage, graph, clock speed."""

    def __init__(self, name, colour, dark):
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
        top = Gtk.Box(spacing=4)
        label = Gtk.Label(label=name, xalign=0, hexpand=True)
        label.get_style_context().add_class("row-name")
        self.value = Gtk.Label(label="…", xalign=1)
        self.value.get_style_context().add_class("row-value")
        top.pack_start(label, True, True, 0)
        top.pack_start(self.value, False, False, 0)
        self.spark = Sparkline(colour, dark, lo=0, hi=100)
        self.spark.set_size_request(-1, 22)
        self.spark.set_margin_top(3)
        self.freq = Gtk.Label(xalign=0)
        self.freq.get_style_context().add_class("row-desc")
        self.box.pack_start(top, False, False, 0)
        self.box.pack_start(self.spark, False, False, 0)
        self.box.pack_start(self.freq, False, False, 0)

    def set(self, pct, ghz):
        ctx = self.value.get_style_context()
        ctx.remove_class("warm")
        ctx.remove_class("hot")
        if level(pct):
            ctx.add_class(level(pct))
        self.value.set_text(f"{pct:3.0f}%")
        self.freq.set_text(f"{ghz:.2f} GHz" if ghz else "")
        self.spark.push(pct)


class CpuPopup(Popup):
    def __init__(self):
        super().__init__("CPU USAGE", "%", "cpu-popup")
        self.prev = cpu_times()
        self.prev_procs = process_times()
        self.threads = sorted((k for k in self.prev if k != "cpu"), key=lambda k: int(k[3:]))
        self.max_ghz = int(read("/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq", "0")) / 1e6
        self.ncpu = len(self.threads)

        model = ""
        for line in read("/proc/cpuinfo", "").splitlines():
            if line.startswith("model name"):
                model = line.split(":", 1)[1].replace("(R)", "").replace("(TM)", "")
                model = model.replace(" CPU", "").split("@")[0].strip()
                break

        self.section("Overall")
        self.overall = self.row("All threads", model, "#3b82f6", lo=0, hi=100)

        self.section("Threads")
        grid = Gtk.Grid(column_spacing=14, row_spacing=10, column_homogeneous=True)
        grid.set_margin_top(8)
        self.cells = []
        for i, t in enumerate(self.threads):
            cell = Cell(f"CPU {t[3:]}", THREAD_COLOURS[i % len(THREAD_COLOURS)], self.dark)
            grid.attach(cell.box, i % 2, i // 2, 1, 1)
            self.cells.append(cell)
        self.card.pack_start(grid, False, False, 0)

        self.section("Top processes")
        self.procs = Gtk.Grid(column_spacing=8, row_spacing=3)
        self.procs.set_margin_top(6)
        self.proc_labels = []
        for r in range(TOP_N):
            name = Gtk.Label(xalign=0, hexpand=True, ellipsize=3)
            name.get_style_context().add_class("row-name")
            pid = Gtk.Label(xalign=1)
            pid.get_style_context().add_class("row-desc")
            pct = Gtk.Label(xalign=1)
            pct.get_style_context().add_class("row-value")
            pct.set_size_request(64, -1)
            self.procs.attach(name, 0, r, 1, 1)
            self.procs.attach(pid, 1, r, 1, 1)
            self.procs.attach(pct, 2, r, 1, 1)
            self.proc_labels.append((name, pid, pct))
        self.card.pack_start(self.procs, False, False, 0)

        self.finish()

    def update(self):
        now = cpu_times()

        def pct(name):
            busy0, total0 = self.prev[name][:2]
            busy1, total1 = now[name][:2]
            return 100 * (busy1 - busy0) / max(total1 - total0, 1)

        total = pct("cpu")
        d_total = max(now["cpu"][1] - self.prev["cpu"][1], 1)
        user = 100 * (now["cpu"][2] - self.prev["cpu"][2]) / d_total
        system = 100 * (now["cpu"][3] - self.prev["cpu"][3]) / d_total

        freqs = []
        for t, cell in zip(self.threads, self.cells):
            ghz = freq_ghz(t)
            if ghz:
                freqs.append(ghz)
            cell.set(pct(t), ghz)

        self.overall.set(total, f"{total:4.1f}%", level(total))
        self.overall.desc.set_text(f"user {user:.0f}% · system {system:.0f}%")
        self.total.set_text(f"{total:.0f}")
        load = " ".join(read("/proc/loadavg", "0 0 0").split()[:3])
        avg = f"{sum(freqs) / len(freqs):.2f}" if freqs else "?"
        self.source.set_text(f"Avg {avg} / {self.max_ghz:.1f} GHz · load {load} · {self.ncpu} threads")

        # Busiest processes since the last sample (100% = one full thread).
        procs = process_times()
        busy = []
        for p, (name, ticks) in procs.items():
            before = self.prev_procs.get(p)
            if before and before[0] == name:
                busy.append((ticks - before[1], name, p))
        busy.sort(reverse=True)
        d_secs = d_total / self.ncpu / CLK_TCK  # wall time between samples
        for (name_l, pid_l, pct_l), item in zip(self.proc_labels, busy[:TOP_N] + [None] * TOP_N):
            if item is None:
                name_l.set_text(""), pid_l.set_text(""), pct_l.set_text("")
                continue
            ticks, name, p = item
            share = 100 * ticks / CLK_TCK / max(d_secs, 1e-3)
            name_l.set_text(name)
            pid_l.set_text(str(p))
            pct_l.set_text(f"{share:5.1f}%")

        self.prev, self.prev_procs = now, procs
        return True


if __name__ == "__main__":
    run(CpuPopup, "cpu-popup")
