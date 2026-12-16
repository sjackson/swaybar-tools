#!/usr/bin/env python3
"""Talk to the popup daemon (popupd.py), starting it if it is not running.

    popupctl.py toggle <name>   open or close a popup, e.g. toggle wifi-popup
    popupctl.py quit            stop the daemon (do this after editing popup code)

Standard library only, so a click on the bar costs a few milliseconds instead
of a full Python + GTK start-up.
"""
import os
import socket
import stat
import struct
import sys
import time
from pathlib import Path

START_TIMEOUT = 5  # seconds to wait for a freshly started daemon


def runtime_dir():
    path = Path(os.environ.get("XDG_RUNTIME_DIR", ""))
    if path.is_absolute():
        info = path.lstat()
        if (stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700
                and info.st_uid == os.getuid()):
            return path
    raise OSError("XDG_RUNTIME_DIR must be an absolute path to a user-owned directory with mode 0700")


def peer_uid(sock):
    creds = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    return struct.unpack("3i", creds)[1]


def send(address, words):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(1)
        s.connect(os.fspath(address))
        if peer_uid(s) != os.getuid():
            raise PermissionError("popupd socket belongs to another user")
        s.sendall(" ".join(words).encode() + b"\n")


def start_daemon(log_path):
    import subprocess  # only needed here; keeps the common path fast
    daemon = os.path.join(os.path.dirname(os.path.realpath(__file__)), "popupd.py")
    # Own session, so the daemon outlives whatever ran us (i3status-rs restarts
    # on theme changes and would take its children with it).
    fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as log:
        subprocess.Popen([sys.executable, "-u", daemon],
                         stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                         start_new_session=True)


def main(argv):
    if not (len(argv) == 2 and argv[0] == "toggle" or argv == ["quit"]):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    try:
        if argv == ["toggle", "display-popup"] and os.environ.get("SWAYBAR_OUTPUT"):
            argv = [*argv, os.environ["SWAYBAR_OUTPUT"]]
        return main_unchecked(runtime_dir(), argv)
    except OSError as e:
        print(f"popupctl: {e}", file=sys.stderr)
        return 1


def main_unchecked(directory, argv):
    address = directory / "swaybar-popupd.sock"
    log_path = directory / "swaybar-popupd.log"
    try:
        send(address, argv)
        return 0
    except (ConnectionRefusedError, FileNotFoundError):
        if argv == ["quit"]:
            return 0
    start_daemon(log_path)
    deadline = time.monotonic() + START_TIMEOUT
    while time.monotonic() < deadline:
        time.sleep(0.01)
        try:
            send(address, argv)
            return 0
        except (ConnectionRefusedError, FileNotFoundError):
            pass
    print(f"popupd did not start, see {log_path}", file=sys.stderr)
    return 1


def fast_path(name):
    """Called first thing by each popup script: "toggle" goes to the daemon
    and exits here, before the script imports GTK."""
    if sys.argv[1:] == ["toggle"]:
        sys.exit(main(["toggle", name]))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
