#!/usr/bin/env python3
"""Popup daemon: one resident GTK process that hosts every swaybar popup.

Started on demand by popupctl.py (no sway config needed). Listens on an
private Unix socket for "toggle <name>" and "quit". Popups are built when
opened and destroyed when closed; the modules stay loaded, so opening one
skips the ~200 ms Python + GTK start-up.

After editing popup code run "popupctl.py quit"; the next click restarts it.
Log: $XDG_RUNTIME_DIR/swaybar-popupd.log
"""
import fcntl
import os
import socket
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import popupctl  # noqa: E402

try:
    directory = popupctl.runtime_dir()
    address = directory / "swaybar-popupd.sock"
    # Hold the lock until exit, so only one process can remove a stale socket.
    lock_fd = os.open(directory / "swaybar-popupd.lock",
                      os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit(0)
    address.unlink(missing_ok=True)
    # Bind before loading GTK: clients that connect meanwhile wait in the backlog.
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(os.fspath(address))
    listener.listen(16)
except OSError as e:
    print(f"popupd: {e}", file=sys.stderr)
    sys.exit(1)

import importlib.util  # noqa: E402
import signal  # noqa: E402
import traceback  # noqa: E402

from popup_common import (OPEN, STACK_ORDER, GLib, Gtk, Popup, open_popup,  # noqa: E402
                          unix_signal_add)

classes = {}  # name -> Popup subclass


def popup_class(name):
    if name not in classes:
        module_name = name.replace("-", "_")
        spec = importlib.util.spec_from_file_location(module_name, HERE / f"{name}.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
        [cls] = [v for v in vars(module).values()
                 if isinstance(v, type) and issubclass(v, Popup) and v.__module__ == module_name]
        classes[name] = cls
    return classes[name]


def toggle(name, output=None):
    win = OPEN.get(name)
    if win is not None and output and output != win.output_name:
        win.destroy_popup()
        win = None
    if win is not None:
        win.toggle_visibility()
        return
    try:
        cls = popup_class(name)
        open_popup((lambda: cls(output)) if output else cls)
    except Exception:
        traceback.print_exc()
        win = OPEN.get(name)
        if win is not None:
            win.destroy_popup()


def quit_daemon():
    for win in list(OPEN.values()):
        win.destroy_popup()
    Gtk.main_quit()
    return False


def on_connect(_fd, _condition):
    try:
        conn, _ = listener.accept()
    except OSError:
        return True
    with conn:
        conn.settimeout(1)
        try:
            if popupctl.peer_uid(conn) != os.getuid():
                return True
            words = conn.recv(256).decode(errors="replace").split()
        except OSError:
            return True
    if len(words) == 2 and words[0] == "toggle" and words[1] in STACK_ORDER:
        toggle(words[1])
    elif len(words) == 3 and words[:2] == ["toggle", "display-popup"]:
        toggle(words[1], words[2])
    elif words == ["quit"]:
        quit_daemon()
    elif words:
        print(f"popupd: ignoring {words!r}", file=sys.stderr)
    return True


def preload(names):
    """Import the popup modules while idle so the first open of each is quick."""
    if names:
        try:
            popup_class(names.pop(0))
        except Exception:
            traceback.print_exc()
    return bool(names)


GLib.io_add_watch(listener.fileno(), GLib.PRIORITY_DEFAULT, GLib.IOCondition.IN, on_connect)
for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
    unix_signal_add(sig, quit_daemon)
GLib.idle_add(preload, list(STACK_ORDER))
try:
    Gtk.main()
finally:
    listener.close()
    address.unlink(missing_ok=True)
