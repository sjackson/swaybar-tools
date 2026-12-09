#!/usr/bin/env python3
"""Sound popup for the swaybar.

Output volume with a live level meter, output device and port picker,
balance, per-app volume, now-playing media controls (playerctl), and a
microphone section when one exists. Close with Esc, ✕, or the bar block.
"""
if __name__ == "__main__":
    import popupctl
    popupctl.fast_path("sound-popup")  # "toggle": hand the click to popupd before loading GTK

import hashlib
import http.client
import json
import os
import struct
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from artwork_http import open_artwork
from popup_common import GLib, Gtk, GtkLayerShell, Popup, add_css, hex_rgb, run, widget_timeout

ART_CACHE = Path.home() / ".cache" / "swaybar-art"
MAX_ART_BYTES = 5 * 1024 * 1024
MAX_ART_CACHE_BYTES = 50 * 1024 * 1024
ART_DOWNLOADS = threading.BoundedSemaphore(2)
METER_GREEN, METER_AMBER, METER_RED = "#22c55e", "#f59e0b", "#ef4444"
MAX_VOLUME = 150  # %, same ceiling as pavucontrol's "amplified" range

EXTRA_CSS = """
.np-title { font-size: 13px; font-weight: 700; }
.media button { font-size: 13px; padding: 4px 12px; }
.empty { font-size: 11px; color: @dim; margin-top: 6px; }
.card button.small { font-size: 11px; padding: 2px 8px; }
"""


def pactl(*args):
    try:
        return subprocess.run(["pactl", *args], capture_output=True, text=True, timeout=3).stdout
    except subprocess.TimeoutExpired:
        return ""


def pactl_json(*args):
    try:
        return json.loads(pactl("-f", "json", *args) or "[]")
    except json.JSONDecodeError:
        return []


def fire(*cmd):
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def prepare_art_cache():
    """Keep untrusted cover art from growing the cache without bound."""
    try:
        ART_CACHE.mkdir(parents=True, exist_ok=True, mode=0o700)
        ART_CACHE.chmod(0o700)
    except OSError:
        return False
    entries = []
    total = 0
    stale = time.time() - 60
    for child in ART_CACHE.iterdir():
        try:
            if not child.is_file():
                continue
            stat = child.stat()
        except OSError:
            continue
        if child.name.startswith("tmp") and stat.st_mtime >= stale:
            continue  # a download may still be writing this file
        entries.append((stat.st_mtime, stat.st_size, child))
        total += stat.st_size
    for _mtime, size, child in sorted(entries):
        if total <= MAX_ART_CACHE_BYTES:
            break
        try:
            child.unlink()
            total -= size
        except OSError:
            pass
    return True


def download_art(url, path):
    """Download a small image atomically; player metadata is untrusted."""
    temp_name = None
    try:
        with open_artwork(url) as response:
            content_type = response.headers.get_content_type()
            content_length = response.headers.get("Content-Length")
            if not content_type.startswith("image/"):
                return None
            size = int(content_length) if content_length is not None else None
            if size is not None and not 0 < size <= MAX_ART_BYTES:
                return None
            with tempfile.NamedTemporaryFile(dir=ART_CACHE, delete=False) as tmp:
                temp_name = tmp.name
                remaining = MAX_ART_BYTES
                while chunk := response.read(min(64 * 1024, remaining + 1)):
                    if len(chunk) > remaining:
                        return None
                    tmp.write(chunk)
                    remaining -= len(chunk)
                if size is not None and size != MAX_ART_BYTES - remaining:
                    return None
        Path(temp_name).replace(path)
        prepare_art_cache()
        return str(path)
    except (OSError, ValueError, http.client.HTTPException):
        return None
    finally:
        if temp_name:
            try:
                os.unlink(temp_name)
            except FileNotFoundError:
                pass


def volume_pct(obj):
    vols = [int(v["value_percent"].rstrip("%")) for v in obj.get("volume", {}).values()]
    return max(vols) if vols else 0


def css_classes(widget, *names):
    ctx = widget.get_style_context()
    for n in names:
        ctx.add_class(n)
    return widget


def mmss(seconds):
    seconds = max(int(seconds), 0)
    return f"{seconds // 60}:{seconds % 60:02d}"


# ----- level meter ----------------------------------------------------------------

class Meter(Gtk.DrawingArea):
    """Stereo peak meter fed by `parec` on a device's monitor / a source."""

    def __init__(self):
        super().__init__()
        self.peaks = [0.0, 0.0]
        self.shown = [0.0, 0.0]
        self.proc = None
        self.device = None
        self.set_size_request(-1, 10)
        self.set_margin_top(6)
        self.connect("draw", self.on_draw)
        widget_timeout(self, 33, self.tick)
        self.connect("destroy", lambda *_: self.stop())

    def listen(self, device):
        if device == self.device:
            return
        self.stop()
        self.device = device
        if not device:
            return
        self.proc = subprocess.Popen(
            ["parec", "-d", device, "--format=s16le", "--channels=2", "--rate=8000",
             "--latency-msec=30", "--raw", "-n", "swaybar level meter"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        threading.Thread(target=self.reader, args=(self.proc,), daemon=True).start()

    def reader(self, proc):
        chunk = 4 * 200  # 200 stereo frames = 25 ms
        while True:
            data = proc.stdout.read(chunk)
            if not data:
                return
            samples = struct.unpack(f"<{len(data) // 2}h", data[: len(data) // 2 * 2])
            left = max((abs(s) for s in samples[0::2]), default=0) / 32768
            right = max((abs(s) for s in samples[1::2]), default=0) / 32768
            self.peaks = [max(self.peaks[0], left), max(self.peaks[1], right)]

    def stop(self):
        if self.proc:
            self.proc.kill()
            self.proc.wait()
            self.proc = None

    def tick(self):
        for i in (0, 1):
            # Fast attack, smooth fall.
            self.shown[i] = max(self.peaks[i], self.shown[i] * 0.85)
            self.peaks[i] = 0.0
        self.queue_draw()
        return True

    def on_draw(self, widget, cr):
        w, h = self.get_allocated_width(), self.get_allocated_height()
        lane = (h - 2) / 2
        fg = widget.get_style_context().get_color(widget.get_state_flags())
        for i, level in enumerate(self.shown):
            y = i * (lane + 2)
            cr.rectangle(0, y, w, lane)
            cr.set_source_rgba(fg.red, fg.green, fg.blue, 0.08)
            cr.fill()
            filled = min(level, 1.0) * w
            for start, end, colour in ((0, 0.7, METER_GREEN), (0.7, 0.9, METER_AMBER),
                                       (0.9, 1.0, METER_RED)):
                seg = min(filled, end * w) - start * w
                if seg > 0:
                    cr.rectangle(start * w, y, seg, lane)
                    cr.set_source_rgb(*hex_rgb(colour))
                    cr.fill()


# ----- a volume slider row ------------------------------------------------------------

class VolumeRow:
    """Name, description, mute button, slider and % label. Calls on_volume/on_mute."""

    def __init__(self, box, name, desc, on_volume, on_mute, big=False):
        self.on_volume, self.on_mute = on_volume, on_mute
        self.pending = None
        grid = Gtk.Grid(column_spacing=8, row_spacing=1)
        grid.set_margin_top(8)
        self.name = css_classes(Gtk.Label(label=name, xalign=0, hexpand=True, ellipsize=3), "row-name")
        self.desc = css_classes(Gtk.Label(label=desc, xalign=0, ellipsize=3), "row-desc")
        self.mute = css_classes(Gtk.Button(label="Mute"), "icon", "small")
        self.mute.connect("clicked", lambda *_: self.on_mute())
        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, MAX_VOLUME, 1)
        self.scale.set_draw_value(False)
        self.scale.set_hexpand(True)
        self.scale.add_mark(100, Gtk.PositionType.BOTTOM, None)
        self.handler = self.scale.connect("value-changed", self.changed)
        self.value = css_classes(Gtk.Label(xalign=1), "row-value")
        self.value.set_size_request(48, -1)
        grid.attach(self.name, 0, 0, 2, 1)
        grid.attach(self.mute, 2, 0, 1, 2)
        grid.attach(self.desc, 0, 1, 2, 1)
        grid.attach(self.scale, 0, 2, 2, 1)
        grid.attach(self.value, 2, 2, 1, 1)
        self.grid = grid
        box.pack_start(grid, False, False, 0)

    def changed(self, scale):
        self.value.set_text(f"{scale.get_value():.0f}%")
        # Throttle: send at most every 40 ms while dragging.
        first = self.pending is None
        self.pending = int(scale.get_value())
        if first:
            GLib.timeout_add(40, self.flush)

    def flush(self):
        if self.pending is not None:
            self.on_volume(self.pending)
            self.pending = None
        return False

    def set(self, pct, muted):
        self.mute.set_label("Unmute" if muted else "Mute")
        self.value.set_text("muted" if muted else f"{pct}%")
        self.grid.set_opacity(0.55 if muted else 1)
        if not self.scale.has_grab() and self.pending is None:
            self.scale.handler_block(self.handler)
            self.scale.set_value(pct)
            self.scale.handler_unblock(self.handler)

    def destroy(self):
        self.grid.destroy()


# ----- the popup ---------------------------------------------------------------------

class SoundPopup(Popup):
    def __init__(self):
        super().__init__("SOUND", "%", "sound-popup", click_to_close=False)
        add_css(EXTRA_CSS)
        self.card.set_size_request(340, -1)

        mixer = css_classes(Gtk.Button(label="Mixer", tooltip_text="Open pavucontrol"), "icon", "small")
        mixer.connect("clicked", lambda *_: (fire("pavucontrol"), self.close_popup()))
        close = css_classes(Gtk.Button(label="✕", tooltip_text="Close (Esc)"), "icon")
        close.connect("clicked", lambda *_: self.close_popup())
        self.header.pack_start(mixer, False, False, 0)
        self.header.pack_start(close, False, False, 0)

        # Output.
        self.section("Output")
        self.out = VolumeRow(self.card, "Volume", "", self.set_out_volume, self.toggle_out_mute)
        self.out_meter = Meter()
        self.card.pack_start(self.out_meter, False, False, 0)

        bal = Gtk.Box(spacing=8)
        bal.set_margin_top(8)
        bal.pack_start(css_classes(Gtk.Label(label="L"), "row-desc"), False, False, 0)
        self.balance = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, -1, 1, 0.05)
        self.balance.set_draw_value(False)
        self.balance.add_mark(0, Gtk.PositionType.BOTTOM, None)
        self.balance_handler = self.balance.connect("value-changed", self.set_balance)
        bal.pack_start(self.balance, True, True, 0)
        bal.pack_start(css_classes(Gtk.Label(label="R"), "row-desc"), False, False, 0)
        self.card.pack_start(bal, False, False, 0)

        self.devices = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.devices.set_margin_top(8)
        self.card.pack_start(self.devices, False, False, 0)
        self.device_key = None

        # Apps.
        self.section("Apps")
        self.apps_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.card.pack_start(self.apps_box, False, False, 0)
        self.app_rows = {}
        self.apps_empty = css_classes(Gtk.Label(label="No apps playing sound", xalign=0), "empty")
        self.apps_box.pack_start(self.apps_empty, False, False, 0)
        self.apps_empty.show()
        self.apps_empty.set_no_show_all(True)  # visibility managed in refresh_audio

        # Now playing.
        self.build_media()

        # Microphone (shown only when one exists).
        self.mic_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.mic_box.set_no_show_all(True)
        label = css_classes(Gtk.Label(label="MICROPHONE", xalign=0), "section")
        self.mic_box.pack_start(label, False, False, 0)
        label.show()
        self.mic = VolumeRow(self.mic_box, "Microphone", "", self.set_mic_volume,
                             self.toggle_mic_mute)
        self.mic.grid.show_all()
        self.mic_meter = Meter()
        self.mic_meter.show()
        self.mic_box.pack_start(self.mic_meter, False, False, 0)
        self.card.pack_start(self.mic_box, False, False, 0)

        self.finish("Esc to close", refresh=False)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.ON_DEMAND)
        self.connect("key-press-event", self.on_key)

        self.sink = None
        self.source_dev = None
        self.refresh_queued = False
        self.refresh_audio()
        self.events = subprocess.Popen(["pactl", "subscribe"], stdout=subprocess.PIPE, text=True)
        self.on_close(lambda: (self.events.kill(), self.events.wait()))
        threading.Thread(target=self.watch_events, args=(self.events,), daemon=True).start()
        self.refresh_media()
        self.timeout_add(1000, self.refresh_media)

    def on_key(self, _w, event):
        from gi.repository import Gdk
        if event.keyval == Gdk.KEY_Escape:
            self.close_popup()
        return False

    # ----- audio state ------------------------------------------------------------

    def watch_events(self, proc):
        """Refresh whenever PipeWire reports a change (volume, new stream, device)."""
        for line in proc.stdout:
            if "client" in line:
                continue
            if not self.refresh_queued and not self.closed:
                self.refresh_queued = True
                self.timeout_add(80, self.refresh_audio)

    def refresh_audio(self):
        self.refresh_queued = False
        default_sink = pactl("get-default-sink").strip()
        default_source = pactl("get-default-source").strip()
        sinks = pactl_json("list", "sinks")
        sink = next((s for s in sinks if s["name"] == default_sink), sinks[0] if sinks else None)
        self.sink = sink

        if sink:
            pct = volume_pct(sink)
            port = next((p["description"] for p in sink.get("ports", [])
                         if p["name"] == sink.get("active_port")), "")
            self.total.set_text("—" if sink["mute"] else str(pct))
            self.source.set_text(" · ".join(filter(None, (
                sink["description"], port, "muted" if sink["mute"] else ""))))
            self.out.desc.set_text(port or sink["description"])
            self.out.set(pct, sink["mute"])
            self.out_meter.listen(sink["name"] + ".monitor")
            if not self.balance.has_grab():
                self.balance.handler_block(self.balance_handler)
                self.balance.set_value(sink.get("balance", 0.0))
                self.balance.handler_unblock(self.balance_handler)
        self.rebuild_devices(sinks, sink)

        # Apps (sink inputs), skipping our own meter.
        inputs = [i for i in pactl_json("list", "sink-inputs")
                  if i.get("properties", {}).get("application.name") != "swaybar level meter"]
        seen = set()
        for i in inputs:
            idx = i["index"]
            seen.add(idx)
            props = i.get("properties", {})
            name = props.get("application.name") or props.get("application.process.binary", "App")
            desc = props.get("media.name", "")
            row = self.app_rows.get(idx)
            if row is None:
                row = VolumeRow(self.apps_box, name, desc,
                                lambda v, n=idx: fire("pactl", "set-sink-input-volume", str(n), f"{v}%"),
                                lambda n=idx: fire("pactl", "set-sink-input-mute", str(n), "toggle"))
                row.grid.show_all()
                self.app_rows[idx] = row
            row.desc.set_text(desc)
            row.set(volume_pct(i), i["mute"])
        for idx in list(self.app_rows):
            if idx not in seen:
                self.app_rows.pop(idx).destroy()
        self.apps_empty.set_visible(not self.app_rows)

        # Microphone: real sources only, not monitors of outputs.
        mics = [s for s in pactl_json("list", "sources")
                if s.get("monitor_source", "") == "" and not s["name"].endswith(".monitor")]
        mic = next((m for m in mics if m["name"] == default_source), mics[0] if mics else None)
        self.source_dev = mic
        if mic:
            self.mic.name.set_text(mic["description"])
            self.mic.desc.set_text("Input")
            self.mic.set(volume_pct(mic), mic["mute"])
            self.mic_meter.listen(mic["name"])
            self.mic_box.show()
        else:
            self.mic_meter.listen(None)
            self.mic_box.hide()
        return False

    def rebuild_devices(self, sinks, current):
        """Buttons for each output device, and each usable port of the current one."""
        ports = [p for p in (current or {}).get("ports", []) if p.get("availability") != "not available"]
        key = (tuple(s["name"] for s in sinks), current and current["name"],
               tuple(p["name"] for p in ports), current and current.get("active_port"))
        if key == self.device_key:
            return
        self.device_key = key
        for child in self.devices.get_children():
            child.destroy()

        def seg_row(items):
            row = Gtk.Box(homogeneous=True)
            for i, (label, active, action) in enumerate(items):
                b = css_classes(Gtk.Button(label=label), "seg")
                b.get_child().set_ellipsize(3)
                if i == 0:
                    css_classes(b, "first")
                if i == len(items) - 1:
                    css_classes(b, "last")
                if active:
                    css_classes(b, "primary")
                b.connect("clicked", lambda *_, a=action: a())
                row.pack_start(b, True, True, 0)
            self.devices.pack_start(row, False, False, 0)

        if len(sinks) > 1:
            seg_row([(s["description"], current and s["name"] == current["name"],
                      lambda n=s["name"]: fire("pactl", "set-default-sink", n)) for s in sinks])
        if len(ports) > 1:
            seg_row([(p["description"], p["name"] == current.get("active_port"),
                      lambda n=p["name"]: fire("pactl", "set-sink-port", current["name"], n))
                     for p in ports])
        self.devices.show_all()

    # ----- output / mic actions -----------------------------------------------------

    def set_out_volume(self, pct):
        if self.sink:
            self.apply_sink_volume(pct, self.balance.get_value())

    def set_balance(self, scale):
        if self.sink:
            self.apply_sink_volume(int(self.out.scale.get_value()), scale.get_value())

    def apply_sink_volume(self, pct, balance):
        left = pct * (1 - balance) if balance > 0 else pct
        right = pct * (1 + balance) if balance < 0 else pct
        fire("pactl", "set-sink-volume", self.sink["name"], f"{left:.0f}%", f"{right:.0f}%")

    def toggle_out_mute(self):
        if self.sink:
            fire("pactl", "set-sink-mute", self.sink["name"], "toggle")

    def set_mic_volume(self, pct):
        if self.source_dev:
            fire("pactl", "set-source-volume", self.source_dev["name"], f"{pct}%")

    def toggle_mic_mute(self):
        if self.source_dev:
            fire("pactl", "set-source-mute", self.source_dev["name"], "toggle")

    # ----- media --------------------------------------------------------------------------

    def build_media(self):
        self.section("Now playing")
        box = Gtk.Box(spacing=10)
        box.set_margin_top(8)
        self.art = Gtk.Image()
        self.art.set_size_request(56, 56)
        self.art_url = None
        box.pack_start(self.art, False, False, 0)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER)
        self.np_title = css_classes(Gtk.Label(xalign=0, ellipsize=3, max_width_chars=26), "np-title")
        self.np_artist = css_classes(Gtk.Label(xalign=0, ellipsize=3, max_width_chars=30), "row-desc")
        self.np_player = css_classes(Gtk.Label(xalign=0), "note")
        for w in (self.np_title, self.np_artist, self.np_player):
            text.pack_start(w, False, False, 0)
        box.pack_start(text, True, True, 0)
        self.card.pack_start(box, False, False, 0)

        pos = Gtk.Box(spacing=8)
        self.np_pos = css_classes(Gtk.Label(label="0:00"), "row-desc")
        self.np_len = css_classes(Gtk.Label(label="0:00"), "row-desc")
        self.seek = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 1)
        self.seek.set_draw_value(False)
        self.seek.connect("button-release-event", self.on_seek)
        pos.pack_start(self.np_pos, False, False, 0)
        pos.pack_start(self.seek, True, True, 0)
        pos.pack_start(self.np_len, False, False, 0)
        self.card.pack_start(pos, False, False, 0)

        controls = css_classes(Gtk.Box(spacing=6, halign=Gtk.Align.CENTER), "media")
        prev = css_classes(Gtk.Button(label="◀◀", tooltip_text="Previous"), "icon")
        self.play = css_classes(Gtk.Button(label="▶", tooltip_text="Play / pause"), "primary")
        nxt = css_classes(Gtk.Button(label="▶▶", tooltip_text="Next"), "icon")
        prev.connect("clicked", lambda *_: self.media("previous"))
        self.play.connect("clicked", lambda *_: self.media("play-pause"))
        nxt.connect("clicked", lambda *_: self.media("next"))
        for b in (prev, self.play, nxt):
            controls.pack_start(b, False, False, 0)
        self.card.pack_start(controls, False, False, 0)
        self.media_widgets = (pos, controls)
        # Visibility managed in refresh_media; keep show_all() from overriding it.
        for w in (*self.media_widgets, self.art):
            w.show_all()
            w.set_no_show_all(True)

    def media(self, action):
        fire("playerctl", action)
        self.timeout_add(250, lambda: self.refresh_media() and False)

    def on_seek(self, scale, _event):
        fire("playerctl", "position", f"{scale.get_value():.0f}")
        return False

    def refresh_media(self):
        fmt = "\t".join(["{{status}}", "{{playerName}}", "{{title}}", "{{artist}}", "{{album}}",
                         "{{mpris:artUrl}}", "{{mpris:length}}", "{{position}}"])
        try:
            out = subprocess.run(["playerctl", "metadata", "--format", fmt],
                                 capture_output=True, text=True, timeout=2)
            fields = out.stdout.rstrip("\n").split("\t") if out.returncode == 0 else []
        except subprocess.TimeoutExpired:
            fields = []
        if len(fields) != 8:
            self.np_title.set_text("Nothing playing")
            self.np_artist.set_text("Start music or a video in any app")
            self.np_player.set_text("")
            self.set_art(None)
            for w in self.media_widgets:
                w.hide()
            self.art.hide()
            return True
        status, player, title, artist, album, art, length, position = fields
        for w in self.media_widgets:
            w.show()
        self.art.show()
        self.np_title.set_text(title or "Unknown title")
        self.np_artist.set_text(" · ".join(filter(None, (artist, album))))
        self.np_player.set_text(f"{player} · {status.lower()}")
        self.play.set_label("❚❚" if status == "Playing" else "▶")
        length_s = int(length) / 1e6 if length.isdigit() else 0
        pos_s = int(position) / 1e6 if position.isdigit() else 0
        self.np_len.set_text(mmss(length_s) if length_s else "live")
        self.np_pos.set_text(mmss(pos_s))
        if not self.seek.has_grab():
            self.seek.set_range(0, max(length_s, 1))
            self.seek.set_value(pos_s)
        self.seek.set_sensitive(length_s > 0)
        self.set_art(art)
        return True

    def set_art(self, url):
        if url == self.art_url:
            return
        self.art_url = url
        self.art.clear()
        if not url:
            return
        if url.startswith("file://"):
            path = Path(url[7:])
            if path.is_absolute() and path.is_file():
                self.show_art_file(str(path))
            return
        if url.startswith(("http://", "https://")):
            if not prepare_art_cache():
                return
            path = ART_CACHE / hashlib.sha1(url.encode()).hexdigest()
            if path.exists():
                self.show_art_file(str(path))
                return

            if not ART_DOWNLOADS.acquire(blocking=False):
                self.art_url = None  # retry on the next metadata refresh
                return

            def fetch():
                try:
                    result = download_art(url, path)
                    if result:
                        GLib.idle_add(lambda: not self.closed and url == self.art_url
                                      and self.show_art_file(result))
                finally:
                    ART_DOWNLOADS.release()

            try:
                threading.Thread(target=fetch, daemon=True).start()
            except RuntimeError:
                ART_DOWNLOADS.release()

    def show_art_file(self, path):
        from gi.repository import GdkPixbuf
        try:
            pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, 56, 56, True)
            self.art.set_from_pixbuf(pb)
        except Exception:
            self.art.clear()
        return False


if __name__ == "__main__":
    run(SoundPopup, "sound-popup")
