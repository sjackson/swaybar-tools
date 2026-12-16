#!/usr/bin/env python3
"""Shared brightness controls for the bar and display popup."""
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time

from popupctl import runtime_dir

HERE = Path(__file__).resolve().parent
STATE = HERE / "display-state"
GAMMAD = HERE / "gammad" / "gammad"
MIN_EXTERNAL = 10


def active_output(name=None):
    """Resolve a bar's explicit output, or use focus on a shared bar."""
    try:
        result = subprocess.run(["swaymsg", "-t", "get_outputs", "-r"], capture_output=True,
                                text=True, timeout=2, check=True)
        for output in json.loads(result.stdout):
            if output.get("active") and (output["name"] == name if name else output.get("focused")):
                return output
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return None


def internal(name):
    return name.startswith(("eDP-", "LVDS-", "DSI-"))


def state_values():
    try:
        lines = STATE.read_text().splitlines()
    except FileNotFoundError:
        return {}
    values = {}
    for line in lines:
        key, _, value = line.partition("=")
        try:
            values[key.strip()] = float(value)
        except ValueError:
            pass
    return values


def external_percent(values, name):
    value = values.get("brightness." + name, 100)
    return round(max(MIN_EXTERNAL, min(100, value)))


def percent(name):
    if not internal(name):
        return external_percent(state_values(), name)
    try:
        panel = next(Path("/sys/class/backlight").iterdir())
        return round(100 * int((panel / "brightness").read_text()) /
                     int((panel / "max_brightness").read_text()))
    except (OSError, StopIteration, ValueError, ZeroDivisionError):
        return None


def gammad_pid():
    try:
        out = subprocess.run(["pgrep", "-u", str(os.getuid()), "-x", "gammad"],
                             capture_output=True, text=True, timeout=2).stdout.split()
        return int(out[0]) if out else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None


def ensure_gammad(reload=False):
    pid = gammad_pid()
    if pid:
        if reload:
            os.kill(pid, signal.SIGUSR1)
    else:
        subprocess.Popen([str(GAMMAD)], start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def update_state(changes):
    """Merge under a lock so wheel steps and picture presets can't overwrite each other."""
    fd = os.open(runtime_dir() / "swaybar-display.lock",
                 os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        values = state_values()
        values.update(changes(values))
        with tempfile.NamedTemporaryFile(mode="w", dir=STATE.parent, delete=False) as tmp:
            tmp.writelines(f"{key}={value:g}\n" for key, value in values.items())
        os.replace(tmp.name, STATE)
        ensure_gammad(reload=True)


def adjust(name, *, value=None, step=0):
    if internal(name):
        if value is None:
            current = percent(name)
            if current is None:
                return
            value = current + step
        setting = f"{max(1, min(100, round(value)))}%"
        subprocess.run(["brightnessctl", "-q", "-c", "backlight", "set", setting],
                       check=True, timeout=2)
        return

    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,63}", name):
        raise ValueError("Invalid output name")

    def change(values):
        pct = value if value is not None else external_percent(values, name) + step
        return {"brightness." + name: max(MIN_EXTERNAL, min(100, round(pct)))}

    update_state(change)


def main(action):
    name = os.environ.get("SWAYBAR_OUTPUT")
    if action == "watch":
        while True:
            target = name or (active_output() or {}).get("name")
            pct = percent(target) if target else None
            print(" " + (f"{pct}%" if pct is not None else "—"), flush=True)
            time.sleep(0.5 if name else 1)
    elif action in ("up", "down"):
        output = active_output(name)
        if output:
            adjust(output["name"], step=5 if action == "up" else -5)


if __name__ == "__main__":
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    main(sys.argv[1])
