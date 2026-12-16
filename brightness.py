#!/usr/bin/env python3
"""Shared brightness controls for the bar and display popup."""
import fcntl
import json
import math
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
        outputs = json.loads(result.stdout)
        for output in outputs:
            if output.get("active") and (output["name"] == name if name else output.get("focused")):
                output["main_output"] = main_output(outputs)
                return output
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return None


def internal(name):
    return name.startswith(("eDP-", "LVDS-", "DSI-"))


def desktop_main(values):
    return next((k[5:] for k in values if k.startswith("main.")), None)


def main_output(outputs):
    """Focus changes must never change which screen supplies the defaults."""
    for output in outputs:
        if internal(output["name"]):
            return output["name"]
    # Remember the desktop's first output across unplugging and reconnecting.
    active = [o for o in outputs if o.get("active")]
    return desktop_main(state_values()) or min(
        active, key=lambda o: (not o.get("primary"), o.get("id", 0), o["name"])
    )["name"]


def state_values():
    try:
        lines = STATE.read_text().splitlines()
    except FileNotFoundError:
        return {}
    values = {}
    for line in lines:
        key, _, value = line.partition("=")
        try:
            number = float(value)
            if math.isfinite(number):
                values[key.strip()] = number
        except ValueError:
            pass
    return values


def settings(values, name, defaults):
    """Resolve each property separately, including explicit zero/false overrides."""
    return {key: values.get(f"{key}.{name}", values.get(key, default))
            for key, default in defaults.items()}


def external_percent(values, name):
    value = values.get("brightness." + name)
    if value is None:
        main = desktop_main(values)
        value = values.get("brightness." + main, 100) if main else backlight_percent()
        if value is None:
            value = 100
    return round(max(MIN_EXTERNAL, min(100, value)))


def percent(name):
    return backlight_percent() if internal(name) else external_percent(state_values(), name)


def backlight_percent():
    try:
        panel = min(Path("/sys/class/backlight").iterdir())
        return round(100 * int((panel / "brightness").read_text()) /
                     int((panel / "max_brightness").read_text()))
    except (OSError, ValueError, ZeroDivisionError):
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


def validate_name(name):
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,63}", name):
        raise ValueError("Invalid output name")


def update_state(changes, main=None):
    """Merge under a lock so wheel steps and picture presets can't overwrite each other."""
    fd = os.open(runtime_dir() / "swaybar-display.lock",
                 os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        values = state_values()
        if main and not internal(main):
            validate_name(main)
            values["main." + main] = 1
        for key, value in changes(values).items():
            if value is None:
                values.pop(key, None)
            else:
                values[key] = value
        with tempfile.NamedTemporaryFile(mode="w", dir=STATE.parent, delete=False) as tmp:
            tmp.writelines(f"{key}={value:g}\n" for key, value in values.items())
        os.replace(tmp.name, STATE)
        ensure_gammad(reload=True)


def save_settings(name, main, changes):
    """Bare keys are main-screen defaults. None removes a connector override."""
    validate_name(name)
    suffix = "" if name == main else "." + name
    update_state(lambda _: {key + suffix: value for key, value in changes.items()}, main)


def adjust(name, *, value=None, step=0, main=None):
    validate_name(name)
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

    def change(values):
        pct = value if value is not None else external_percent(values, name) + step
        return {"brightness." + name: max(MIN_EXTERNAL, min(100, round(pct)))}

    update_state(change, main)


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
            adjust(output["name"], step=5 if action == "up" else -5, main=output["main_output"])


if __name__ == "__main__":
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    main(sys.argv[1])
