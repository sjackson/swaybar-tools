#!/usr/bin/env python3
"""Memory usage popup for the swaybar.

Used / cache / free breakdown, one-minute graphs for used memory, cache and
swap, and the programs using the most memory. Click the card to close;
"toggle" opens/closes it.
"""
if __name__ == "__main__":
    import popupctl
    popupctl.fast_path("memory-popup")  # "toggle": hand the click to popupd before loading GTK

import os
from collections import defaultdict

from popup_common import Gtk, Popup, hex_rgb, read, run

USED, CACHE, FREE, SWAP = "#8b5cf6", "#0ea5e9", "#94a3b8", "#f97316"
TOP_N = 6
PAGE = os.sysconf("SC_PAGE_SIZE")
WARM, HOT = 75, 90  # % of RAM used


def meminfo():
    """/proc/meminfo in bytes."""
    out = {}
    for line in read("/proc/meminfo", "").splitlines():
        key, val = line.split(":", 1)
        out[key] = int(val.split()[0]) * 1024
    return out


def gib(b):
    return b / 1024 ** 3


def size(b):
    return f"{gib(b):.1f} GB" if b >= 1024 ** 3 else f"{b / 1024 ** 2:.0f} MB"


def top_programs():
    """[(resident bytes, name, process count)] grouped by program name."""
    totals = defaultdict(lambda: [0, 0])
    for d in os.scandir("/proc"):
        if not d.name.isdigit():
            continue
        statm, comm = read(f"/proc/{d.name}/statm"), read(f"/proc/{d.name}/comm")
        if not statm or not comm:
            continue
        rss = int(statm.split()[1]) * PAGE
        if rss:
            totals[comm][0] += rss
            totals[comm][1] += 1
    return sorted(((v[0], k, v[1]) for k, v in totals.items()), reverse=True)


class Breakdown(Gtk.DrawingArea):
    """Horizontal stacked bar: used | cache | free."""

    def __init__(self):
        super().__init__()
        self.parts = []
        self.set_size_request(-1, 12)
        self.set_margin_top(10)
        self.connect("draw", self.on_draw)

    def set(self, parts):
        self.parts = parts  # [(fraction, colour)]
        self.queue_draw()

    def on_draw(self, _w, cr):
        w, h = self.get_allocated_width(), self.get_allocated_height()
        r = h / 2
        # Rounded clip for the whole bar.
        cr.new_sub_path()
        cr.arc(r, r, r, 1.5708, 4.7124)
        cr.arc(w - r, r, r, 4.7124, 1.5708)
        cr.close_path()
        cr.clip()
        x = 0.0
        for frac, colour in self.parts:
            width = frac * w
            cr.rectangle(x, 0, width, h)
            cr.set_source_rgb(*hex_rgb(colour))
            cr.fill()
            x += width


class MemoryPopup(Popup):
    def __init__(self):
        super().__init__("MEMORY USAGE", "GB", "memory-popup")
        m = meminfo()
        self.total_b = m["MemTotal"]
        self.swap_b = m.get("SwapTotal", 0)

        self.bar = Breakdown()
        self.card.pack_start(self.bar, False, False, 0)
        legend = Gtk.Box(spacing=14)
        legend.set_margin_top(6)
        self.legend = {}
        for key, name, colour in (("used", "Used", USED), ("cache", "Cache", CACHE),
                                  ("free", "Free", FREE)):
            item = Gtk.Box(spacing=5)
            dot = Gtk.DrawingArea()
            dot.set_size_request(8, 8)
            dot.set_valign(Gtk.Align.CENTER)
            dot.connect("draw", lambda _w, cr, c=colour: (
                cr.arc(4, 4, 4, 0, 6.283), cr.set_source_rgb(*hex_rgb(c)), cr.fill()))
            label = Gtk.Label()
            label.get_style_context().add_class("row-desc")
            item.pack_start(dot, False, False, 0)
            item.pack_start(label, False, False, 0)
            legend.pack_start(item, False, False, 0)
            self.legend[key] = (name, label)
        self.card.pack_start(legend, False, False, 0)

        self.section("History")
        total_gb = gib(self.total_b)
        self.used = self.row("Used", "Programs and the kernel", USED, lo=0, hi=total_gb)
        self.cache = self.row("Cache", "File cache, freed when needed", CACHE, lo=0, hi=total_gb)
        self.swap = self.row("Swap", f"{size(self.swap_b)} on disk" if self.swap_b else "None",
                             SWAP, lo=0, hi=max(gib(self.swap_b), 0.001))

        self.section("Top programs")
        self.procs = Gtk.Grid(column_spacing=8, row_spacing=3)
        self.procs.set_margin_top(6)
        self.proc_labels = []
        for r in range(TOP_N):
            name = Gtk.Label(xalign=0, hexpand=True, ellipsize=3)
            name.get_style_context().add_class("row-name")
            count = Gtk.Label(xalign=1)
            count.get_style_context().add_class("row-desc")
            amount = Gtk.Label(xalign=1)
            amount.get_style_context().add_class("row-value")
            amount.set_size_request(72, -1)
            self.procs.attach(name, 0, r, 1, 1)
            self.procs.attach(count, 1, r, 1, 1)
            self.procs.attach(amount, 2, r, 1, 1)
            self.proc_labels.append((name, count, amount))
        self.card.pack_start(self.procs, False, False, 0)

        self.ticks = 0
        self.finish()
        self.update()

    def update(self):
        m = meminfo()
        total = m["MemTotal"]
        used = total - m["MemAvailable"]
        cache = max(m["Buffers"] + m["Cached"] + m.get("SReclaimable", 0) - m.get("Shmem", 0), 0)
        free = max(total - used - cache, 0)
        swap_used = m.get("SwapTotal", 0) - m.get("SwapFree", 0)
        used_pct = 100 * used / total

        self.total.set_text(f"{gib(used):.1f}")
        self.source.set_text(f"of {gib(total):.1f} GB · {used_pct:.0f}% used"
                             f" · {size(m['MemAvailable'])} available")
        self.bar.set([(used / total, USED), (cache / total, CACHE), (free / total, FREE)])
        for key, val in (("used", used), ("cache", cache), ("free", free)):
            name, label = self.legend[key]
            label.set_text(f"{name} {size(val)}")

        lvl = "hot" if used_pct >= HOT else "warm" if used_pct >= WARM else None
        self.used.set(gib(used), size(used), lvl)
        self.cache.set(gib(cache), size(cache))
        if self.swap_b:
            self.swap.set(gib(swap_used), size(swap_used) if swap_used else "unused")
        else:
            self.swap.set(None, "none")

        # Process list is heavier; refresh it every 3 seconds.
        if self.ticks % 3 == 0:
            progs = top_programs()[:TOP_N]
            for (name_l, count_l, amount_l), item in zip(self.proc_labels,
                                                         progs + [None] * TOP_N):
                if item is None:
                    name_l.set_text(""), count_l.set_text(""), amount_l.set_text("")
                    continue
                rss, name, n = item
                name_l.set_text(name)
                count_l.set_text(f"×{n}" if n > 1 else "")
                amount_l.set_text(size(rss))
        self.ticks += 1
        return True


if __name__ == "__main__":
    run(MemoryPopup, "memory-popup")
