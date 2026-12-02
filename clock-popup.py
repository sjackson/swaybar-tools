#!/usr/bin/env python3
"""Clock popup for the swaybar.

Live time and date, a month calendar with week numbers, world clocks,
sunrise/sunset, system time status, and a timer and stopwatch.
Close with Esc, the ✕ button, or by clicking the bar clock again. While the
timer or stopwatch is running, closing only hides the popup so they keep going.
"""
import calendar
import math
import os
import subprocess
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from popup_common import GLib, Gtk, GtkLayerShell, Popup, hex_rgb, read, run

# Sunrise/sunset location (London). Change to your own lat/lon if needed.
HOME = ("London", 51.5074, -0.1278)

WORLD = [  # (city, zone, lat, lon)
    ("London", "Europe/London", 51.5074, -0.1278),
    ("Bangkok", "Asia/Bangkok", 13.7563, 100.5018),
    ("Toronto", "America/Toronto", 43.6532, -79.3832),
]
TIMER_PRESETS = [1, 5, 10, 25]  # minutes
SOUND = "/usr/share/sounds/freedesktop/stereo/alarm-clock-elapsed.oga"
SUN, NIGHT, ACCENT = "#f59e0b", "#6366f1", "#3b82f6"

EXTRA_CSS = """
.clock { font-size: 34px; font-weight: 700; font-family: "DejaVu Sans Mono", monospace; }
.clock-sec { font-size: 18px; color: @dim; font-weight: 600; font-family: "DejaVu Sans Mono", monospace; }
.cal-title { font-size: 13px; font-weight: 700; }
.cal-head { font-size: 10px; font-weight: 700; color: @dim; }
.cal-week { font-size: 10px; color: @dim; }
.cal-day { font-size: 12px; min-width: 32px; min-height: 26px; }
.cal-day.other { color: alpha(@dim, 0.5); }
.cal-day.weekend { color: @dim; }
.cal-day.today { background: @accent; color: #ffffff; font-weight: 700; border-radius: 13px; }
.big-time { font-size: 30px; font-weight: 700; font-family: "DejaVu Sans Mono", monospace; }
.big-time.done { color: @hot; }
.lap { font-size: 11px; font-family: "DejaVu Sans Mono", monospace; color: @dim; }
"""


# ----- time helpers -----------------------------------------------------------

def local_zone():
    try:
        return ZoneInfo(os.readlink("/etc/localtime").split("zoneinfo/", 1)[1])
    except (OSError, IndexError):
        return datetime.now().astimezone().tzinfo


def sun_times(day, lat, lon):
    """(sunrise, sunset) as UTC datetimes for a date, or (None, None) in polar day/night.

    NOAA's low-precision solar equations; accurate to about a minute.
    """
    n = day.timetuple().tm_yday
    g = 2 * math.pi / 365 * (n - 1)
    eqtime = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
                       - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g)
            - 0.006758 * math.cos(2 * g) + 0.000907 * math.sin(2 * g)
            - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    la = math.radians(lat)
    cos_ha = (math.cos(math.radians(90.833)) / (math.cos(la) * math.cos(decl))
              - math.tan(la) * math.tan(decl))
    if not -1 <= cos_ha <= 1:
        return None, None
    ha = math.degrees(math.acos(cos_ha))
    midnight = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    rise = midnight + timedelta(minutes=720 - 4 * (lon + ha) - eqtime)
    sset = midnight + timedelta(minutes=720 - 4 * (lon - ha) - eqtime)
    return rise, sset


def is_daylight(now_utc, lat, lon):
    for d in (now_utc.date() - timedelta(days=1), now_utc.date(), now_utc.date() + timedelta(days=1)):
        rise, sset = sun_times(d, lat, lon)
        if rise and rise <= now_utc <= sset:
            return True
    return False


def next_clock_change(tz, now):
    """(datetime, 'forward'/'back') of the next DST change within a year, or None."""
    step = timedelta(days=1)
    t = now
    off = t.utcoffset()
    for _ in range(400):
        nxt = (t + step).astimezone(tz)
        if nxt.utcoffset() != off:
            # Narrow down to the hour.
            h = t
            while h.astimezone(tz).utcoffset() == off:
                h += timedelta(hours=1)
            h = h.astimezone(tz)
            return h, "forward" if h.utcoffset() > off else "back"
        t = nxt
    return None


def fmt_dur(seconds, tenths=False):
    seconds = max(seconds, 0)
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    out = f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"
    if tenths:
        out += f".{int(seconds * 10) % 10}"
    return out


def css_classes(widget, *names):
    ctx = widget.get_style_context()
    for n in names:
        ctx.add_class(n)
    return widget


# ----- widgets -------------------------------------------------------------------

class DayBar(Gtk.DrawingArea):
    """24 hours across; daylight shaded, a tick at the current time."""

    def __init__(self):
        super().__init__()
        self.span = None  # (rise_frac, set_frac)
        self.now = 0.0
        self.set_size_request(-1, 10)
        self.set_margin_top(6)
        self.connect("draw", self.on_draw)

    def set(self, span, now):
        self.span, self.now = span, now
        self.queue_draw()

    def on_draw(self, widget, cr):
        w, h = self.get_allocated_width(), self.get_allocated_height()
        r = h / 2
        cr.save()
        cr.new_sub_path()
        cr.arc(r, r, r, 1.5708, 4.7124)
        cr.arc(w - r, r, r, 4.7124, 1.5708)
        cr.close_path()
        cr.clip()
        cr.set_source_rgba(*hex_rgb(NIGHT), 0.35)
        cr.paint()
        if self.span:
            a, b = self.span
            cr.rectangle(a * w, 0, (b - a) * w, h)
            cr.set_source_rgba(*hex_rgb(SUN), 0.85)
            cr.fill()
        cr.restore()
        fg = widget.get_style_context().get_color(widget.get_state_flags())
        cr.rectangle(self.now * w - 1, -1, 2, h + 2)
        cr.set_source_rgba(fg.red, fg.green, fg.blue, 1)
        cr.fill()


class ClockPopup(Popup):
    def __init__(self):
        super().__init__("", "", "clock-popup", click_to_close=False)
        from gi.repository import Gdk
        provider = Gtk.CssProvider()
        provider.load_from_data(EXTRA_CSS.encode())
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)

        self.tz = local_zone()
        self.card.set_size_request(340, -1)

        close = css_classes(Gtk.Button(label="✕", tooltip_text="Close (Esc)"), "icon")
        close.connect("clicked", lambda *_: self.close_popup())
        self.header.pack_start(close, False, False, 0)
        self.eyebrow = self.header.get_children()[0]

        # Big clock replaces the default headline.
        for child in self.total_box.get_children():
            child.destroy()
        self.clock = css_classes(Gtk.Label(xalign=0), "clock")
        self.clock_sec = css_classes(Gtk.Label(xalign=0, valign=Gtk.Align.BASELINE), "clock-sec")
        self.total_box.pack_start(self.clock, False, False, 0)
        self.total_box.pack_start(self.clock_sec, False, False, 0)

        self.build_calendar()
        self.build_world()
        self.build_sun()
        self.build_system()
        self.build_timers()

        self.finish("Esc to close", refresh=False)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.ON_DEMAND)
        self.connect("key-press-event", self.on_key)

        self.slow_tick()
        self.fast_tick()
        GLib.timeout_add(100, self.fast_tick)
        GLib.timeout_add(1000, self.slow_tick)

    # ----- calendar ---------------------------------------------------------------

    def build_calendar(self):
        self.section("Calendar")
        self.shown = date.today().replace(day=1)

        nav = Gtk.Box(spacing=4)
        nav.set_margin_top(6)
        self.cal_title = css_classes(Gtk.Label(xalign=0, hexpand=True), "cal-title")
        prev_b = css_classes(Gtk.Button(label="‹", tooltip_text="Previous month"), "icon")
        today_b = css_classes(Gtk.Button(label="Today"), "icon")
        next_b = css_classes(Gtk.Button(label="›", tooltip_text="Next month"), "icon")
        prev_b.connect("clicked", lambda *_: self.move_month(-1))
        next_b.connect("clicked", lambda *_: self.move_month(1))
        today_b.connect("clicked", lambda *_: self.move_month(0))
        nav.pack_start(self.cal_title, True, True, 0)
        for b in (prev_b, today_b, next_b):
            nav.pack_start(b, False, False, 0)
        self.card.pack_start(nav, False, False, 0)

        self.cal = Gtk.Grid(column_homogeneous=True, row_spacing=2)
        self.cal.set_margin_top(4)
        self.card.pack_start(self.cal, False, False, 0)
        self.draw_calendar()

    def move_month(self, delta):
        if delta == 0:
            self.shown = date.today().replace(day=1)
        else:
            m = self.shown.month - 1 + delta
            self.shown = date(self.shown.year + m // 12, m % 12 + 1, 1)
        self.draw_calendar()

    def draw_calendar(self):
        for child in self.cal.get_children():
            child.destroy()
        self.cal_title.set_text(self.shown.strftime("%B %Y"))
        self.cal.attach(css_classes(Gtk.Label(label="Wk"), "cal-head"), 0, 0, 1, 1)
        for i, d in enumerate(["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]):
            self.cal.attach(css_classes(Gtk.Label(label=d), "cal-head"), i + 1, 0, 1, 1)
        today = date.today()
        weeks = calendar.Calendar(firstweekday=0).monthdatescalendar(self.shown.year, self.shown.month)
        for r, week in enumerate(weeks, start=1):
            wk = css_classes(Gtk.Label(label=str(week[0].isocalendar()[1])), "cal-week")
            self.cal.attach(wk, 0, r, 1, 1)
            for c, d in enumerate(week):
                label = css_classes(Gtk.Label(label=str(d.day)), "cal-day")
                if d.month != self.shown.month:
                    css_classes(label, "other")
                elif d == today:
                    css_classes(label, "today")
                elif c >= 5:
                    css_classes(label, "weekend")
                label.set_halign(Gtk.Align.CENTER)
                self.cal.attach(label, c + 1, r, 1, 1)
        self.cal.show_all()
        self.cal_day = today

    # ----- world clocks -----------------------------------------------------------

    def build_world(self):
        self.section("World clocks")
        grid = Gtk.Grid(column_spacing=10, row_spacing=4)
        grid.set_margin_top(6)
        self.world = []
        for r, (city, zone, lat, lon) in enumerate(WORLD):
            icon = Gtk.DrawingArea()
            icon.set_size_request(10, 10)
            icon.set_valign(Gtk.Align.CENTER)
            state = {"day": True}
            icon.connect("draw", lambda _w, cr, s=state: (
                cr.arc(5, 5, 5, 0, 6.283),
                cr.set_source_rgb(*hex_rgb(SUN if s["day"] else NIGHT)), cr.fill()))
            name = css_classes(Gtk.Label(label=city, xalign=0, hexpand=True), "row-name")
            sub = css_classes(Gtk.Label(xalign=1), "row-desc")
            when = css_classes(Gtk.Label(xalign=1), "row-value")
            when.set_size_request(54, -1)
            grid.attach(icon, 0, r, 1, 1)
            grid.attach(name, 1, r, 1, 1)
            grid.attach(sub, 2, r, 1, 1)
            grid.attach(when, 3, r, 1, 1)
            self.world.append((ZoneInfo(zone), lat, lon, icon, state, sub, when))
        self.card.pack_start(grid, False, False, 0)

    # ----- sun ---------------------------------------------------------------------

    def build_sun(self):
        self.section(f"Sun · {HOME[0]}")
        self.sun_line = css_classes(Gtk.Label(xalign=0), "row-name")
        self.sun_line.set_margin_top(6)
        self.card.pack_start(self.sun_line, False, False, 0)
        self.sun_desc = css_classes(Gtk.Label(xalign=0), "row-desc")
        self.card.pack_start(self.sun_desc, False, False, 0)
        self.daybar = DayBar()
        self.card.pack_start(self.daybar, False, False, 0)

    # ----- system ------------------------------------------------------------------

    def build_system(self):
        self.section("System")
        self.sys_lines = []
        for _ in range(3):
            label = css_classes(Gtk.Label(xalign=0), "row-desc")
            self.card.pack_start(label, False, False, 0)
            self.sys_lines.append(label)
        self.sys_lines[0].set_margin_top(6)
        self.ntp = "?"
        self.ntp_checked = 0

    # ----- timer & stopwatch ---------------------------------------------------------

    def build_timers(self):
        self.section("Timer & stopwatch")
        seg = Gtk.Box(homogeneous=True)
        seg.set_margin_top(8)
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.tab_buttons = {}
        for i, (key, label) in enumerate((("timer", "Timer"), ("stopwatch", "Stopwatch"))):
            b = css_classes(Gtk.Button(label=label), "seg", "first" if i == 0 else "last")
            b.connect("clicked", lambda _b, k=key: self.show_tab(k))
            seg.pack_start(b, True, True, 0)
            self.tab_buttons[key] = b
        self.card.pack_start(seg, False, False, 0)
        self.card.pack_start(self.stack, False, False, 0)

        # Timer page.
        self.timer_len = 5 * 60
        self.timer_end = None      # monotonic deadline while running
        self.timer_left = self.timer_len
        self.timer_done = False
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        page.set_margin_top(8)
        self.timer_label = css_classes(Gtk.Label(), "big-time")
        page.pack_start(self.timer_label, False, False, 0)
        presets = Gtk.Box(homogeneous=True)
        for i, m in enumerate(TIMER_PRESETS):
            b = css_classes(Gtk.Button(label=f"{m} min"), "seg")
            if i == 0:
                css_classes(b, "first")
            if i == len(TIMER_PRESETS) - 1:
                css_classes(b, "last")
            b.connect("clicked", lambda _b, m=m: self.timer_set(m * 60))
            presets.pack_start(b, True, True, 0)
        page.pack_start(presets, False, False, 0)
        controls = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
        minus = css_classes(Gtk.Button(label="−1 min"), "icon")
        self.timer_go = css_classes(Gtk.Button(label="Start"), "primary")
        reset = css_classes(Gtk.Button(label="Reset"), "icon")
        plus = css_classes(Gtk.Button(label="+1 min"), "icon")
        minus.connect("clicked", lambda *_: self.timer_adjust(-60))
        plus.connect("clicked", lambda *_: self.timer_adjust(60))
        self.timer_go.connect("clicked", lambda *_: self.timer_toggle())
        reset.connect("clicked", lambda *_: self.timer_set(self.timer_len))
        for b in (minus, self.timer_go, reset, plus):
            controls.pack_start(b, False, False, 0)
        page.pack_start(controls, False, False, 0)
        self.stack.add_named(page, "timer")

        # Stopwatch page.
        self.sw_start = None       # monotonic start while running
        self.sw_acc = 0.0          # accumulated seconds while paused
        self.laps = []
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        page.set_margin_top(8)
        self.sw_label = css_classes(Gtk.Label(), "big-time")
        page.pack_start(self.sw_label, False, False, 0)
        controls = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
        self.sw_go = css_classes(Gtk.Button(label="Start"), "primary")
        lap = css_classes(Gtk.Button(label="Lap"), "icon")
        reset = css_classes(Gtk.Button(label="Reset"), "icon")
        self.sw_go.connect("clicked", lambda *_: self.sw_toggle())
        lap.connect("clicked", lambda *_: self.sw_lap())
        reset.connect("clicked", lambda *_: self.sw_reset())
        for b in (self.sw_go, lap, reset):
            controls.pack_start(b, False, False, 0)
        page.pack_start(controls, False, False, 0)
        self.lap_label = css_classes(Gtk.Label(justify=Gtk.Justification.CENTER), "lap")
        page.pack_start(self.lap_label, False, False, 0)
        self.stack.add_named(page, "stopwatch")

        self.show_tab("timer")

    def show_tab(self, key):
        self.stack.set_visible_child_name(key)
        for k, b in self.tab_buttons.items():
            ctx = b.get_style_context()
            (ctx.add_class if k == key else ctx.remove_class)("primary")

    def timer_running(self):
        return self.timer_end is not None

    def timer_set(self, seconds):
        self.timer_len = max(seconds, 60)
        self.timer_left = self.timer_len
        self.timer_end = None
        self.timer_done = False
        self.timer_go.set_label("Start")

    def timer_adjust(self, delta):
        if self.timer_running():
            self.timer_end = max(self.timer_end + delta, time.monotonic() + 1)
        else:
            self.timer_set(self.timer_left + delta)

    def timer_toggle(self):
        if self.timer_running():
            self.timer_left = self.timer_end - time.monotonic()
            self.timer_end = None
            self.timer_go.set_label("Resume")
        else:
            if self.timer_done:
                self.timer_set(self.timer_len)
            self.timer_end = time.monotonic() + self.timer_left
            self.timer_go.set_label("Pause")

    def timer_finished(self):
        self.timer_end = None
        self.timer_left = 0
        self.timer_done = True
        self.timer_go.set_label("Restart")
        subprocess.Popen(["notify-send", "-a", "clock", "-u", "critical", "Timer",
                          f"{fmt_dur(self.timer_len)} timer finished"])
        if os.path.exists(SOUND):
            subprocess.Popen(["paplay", SOUND], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        self.show_tab("timer")
        self.show_popup()

    def sw_elapsed(self):
        return self.sw_acc + (time.monotonic() - self.sw_start if self.sw_start else 0)

    def sw_toggle(self):
        if self.sw_start:
            self.sw_acc = self.sw_elapsed()
            self.sw_start = None
            self.sw_go.set_label("Resume")
        else:
            self.sw_start = time.monotonic()
            self.sw_go.set_label("Pause")

    def sw_lap(self):
        if self.sw_elapsed() > 0:
            self.laps.insert(0, self.sw_elapsed())
            self.lap_label.set_text("\n".join(
                f"Lap {len(self.laps) - i}   {fmt_dur(t, tenths=True)}"
                for i, t in enumerate(self.laps[:4])))

    def sw_reset(self):
        self.sw_start, self.sw_acc, self.laps = None, 0.0, []
        self.sw_go.set_label("Start")
        self.lap_label.set_text("")

    # ----- closing ------------------------------------------------------------------

    def close_popup(self):
        # Keep running in the background while a timer or stopwatch is going.
        if self.timer_running() or self.sw_start:
            self.hide_popup()
        else:
            Gtk.main_quit()

    def on_key(self, _w, event):
        from gi.repository import Gdk
        if event.keyval == Gdk.KEY_Escape:
            self.close_popup()
        return False

    # ----- ticking ------------------------------------------------------------------

    def fast_tick(self):
        """Clock seconds, timer and stopwatch (10x a second)."""
        now = datetime.now(self.tz)
        self.clock.set_text(now.strftime("%H:%M"))
        self.clock_sec.set_text(now.strftime(":%S"))

        if self.timer_running():
            self.timer_left = self.timer_end - time.monotonic()
            if self.timer_left <= 0:
                self.timer_finished()
        self.timer_label.set_text(fmt_dur(math.ceil(self.timer_left)))
        ctx = self.timer_label.get_style_context()
        (ctx.add_class if self.timer_done else ctx.remove_class)("done")
        self.sw_label.set_text(fmt_dur(self.sw_elapsed(), tenths=True))

        # Hidden with nothing running any more: quit.
        if self.hidden and not (self.timer_running() or self.sw_start):
            Gtk.main_quit()
        return True

    def slow_tick(self):
        """Date, world clocks, sun, system info (once a second)."""
        now = datetime.now(self.tz)
        utc = now.astimezone(timezone.utc)
        self.eyebrow.set_text(now.strftime("%A").upper())
        iso = now.isocalendar()
        self.source.set_text(f"{now.day} {now.strftime('%B %Y')} · week {iso[1]}"
                             f" · day {now.timetuple().tm_yday}")
        if date.today() != self.cal_day:
            self.draw_calendar()

        local_off = now.utcoffset()
        for tz, lat, lon, icon, state, sub, when in self.world:
            t = utc.astimezone(tz)
            diff = (t.utcoffset() - local_off).total_seconds() / 3600
            dtext = "same time" if diff == 0 else f"{diff:+g}h"
            day_shift = (t.date() - now.date()).days
            if day_shift:
                dtext += " · tomorrow" if day_shift > 0 else " · yesterday"
            sub.set_text(f"{t.strftime('%a')} · {t.tzname()} · {dtext}")
            when.set_text(t.strftime("%H:%M"))
            day = is_daylight(utc, lat, lon)
            if day != state["day"]:
                state["day"] = day
                icon.queue_draw()

        _city, lat, lon = HOME
        rise, sset = sun_times(now.date(), lat, lon)
        if rise:
            rise_l, set_l = rise.astimezone(self.tz), sset.astimezone(self.tz)
            length = sset - rise
            r2, s2 = sun_times(now.date() + timedelta(days=1), lat, lon)
            change = ((s2 - r2) - length).total_seconds() / 60 if r2 else 0
            self.sun_line.set_text(f"☀ Sunrise {rise_l:%H:%M}   ☾ Sunset {set_l:%H:%M}")
            hours, mins = divmod(int(length.total_seconds() // 60), 60)
            trend = (f"{abs(change):.0f} min {'longer' if change > 0 else 'shorter'} tomorrow"
                     if abs(change) >= 0.5 else "about the same tomorrow")
            self.sun_desc.set_text(f"{hours}h {mins:02d}m of daylight · {trend}")

            def frac(t):
                return (t.hour * 60 + t.minute) / 1440
            self.daybar.set((frac(rise_l), frac(set_l)), frac(now))
        else:
            self.sun_line.set_text("No sunrise or sunset today")
            self.sun_desc.set_text("")
            self.daybar.set(None, (now.hour * 60 + now.minute) / 1440)

        # System lines.
        tzname = getattr(self.tz, "key", str(self.tz))
        change = next_clock_change(self.tz, now)
        change_text = (f" · clocks go {change[1]} {change[0]:%-d %b}" if change else "")
        self.sys_lines[0].set_text(f"Time zone {tzname} ({now.tzname()}, UTC{now:%z}){change_text}")
        if time.monotonic() - self.ntp_checked > 60:
            self.ntp_checked = time.monotonic()
            try:
                out = subprocess.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"],
                                     capture_output=True, text=True, timeout=2).stdout.strip()
                self.ntp = "synced via NTP" if out == "yes" else "not synced"
            except Exception:
                self.ntp = "sync unknown"
        self.sys_lines[1].set_text(f"Clock {self.ntp}")
        up = float((read("/proc/uptime") or "0").split()[0])
        d, rem = divmod(int(up), 86400)
        h, rem = divmod(rem, 3600)
        self.sys_lines[2].set_text(f"Up {d}d {h}h {rem // 60}m" if d else f"Up {h}h {rem // 60}m")
        return True


if __name__ == "__main__":
    run(ClockPopup, "clock-popup", persistent=True)
