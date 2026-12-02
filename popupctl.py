#!/usr/bin/env python3
"""Talk to the popup daemon (popupd.py), starting it if it is not running.

    popupctl.py toggle <name>   open or close a popup, e.g. toggle wifi-popup
    popupctl.py quit            stop the daemon (do this after editing popup code)

Standard library only, so a click on the bar costs a few milliseconds instead
of a full Python + GTK start-up.
"""
import os
import socket
import sys
import time

# Abstract socket: no file to go stale, and binding it is the single-instance lock.
ADDRESS = f"\0swaybar-popupd-{os.getuid()}"
LOG = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "swaybar-popupd.log")
START_TIMEOUT = 5  # seconds to wait for a freshly started daemon


class Squatted(Exception):
    """Another user holds the daemon's socket name."""


def peer_uid(sock):
    import struct
    creds = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    return struct.unpack("3i", creds)[1]


def send(words):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.connect(ADDRESS)
        # Abstract socket names are not protected by file permissions: make
        # sure the listener is ours before telling it anything.
        if peer_uid(s) != os.getuid():
            raise Squatted
        s.sendall(" ".join(words).encode() + b"\n")


def start_daemon():
    import subprocess  # only needed here; keeps the common path fast
    daemon = os.path.join(os.path.dirname(os.path.realpath(__file__)), "popupd.py")
    # Own session, so the daemon outlives whatever ran us (i3status-rs restarts
    # on theme changes and would take its children with it).
    with open(LOG, "w") as log:
        subprocess.Popen([sys.executable, "-u", daemon],
                         stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                         start_new_session=True)


def main(argv):
    if not (len(argv) == 2 and argv[0] == "toggle" or argv == ["quit"]):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    try:
        return main_unchecked(argv)
    except Squatted:
        print(f"popupd socket {ADDRESS[1:]!r} is held by another user; refusing",
              file=sys.stderr)
        return 1


def main_unchecked(argv):
    try:
        send(argv)
        return 0
    except (ConnectionRefusedError, FileNotFoundError):
        if argv == ["quit"]:
            return 0
    start_daemon()
    deadline = time.monotonic() + START_TIMEOUT
    while time.monotonic() < deadline:
        time.sleep(0.01)
        try:
            send(argv)
            return 0
        except (ConnectionRefusedError, FileNotFoundError):
            pass
    print(f"popupd did not start, see {LOG}", file=sys.stderr)
    return 1


def fast_path(name):
    """Called first thing by each popup script: "toggle" goes to the daemon
    and exits here, before the script imports GTK."""
    if sys.argv[1:] == ["toggle"]:
        sys.exit(main(["toggle", name]))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
