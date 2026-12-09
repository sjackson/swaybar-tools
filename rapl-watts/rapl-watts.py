#!/usr/bin/python3 -I
"""rapl-watts: publish RAPL power draw averaged over at least one second.

The kernel keeps the RAPL energy counters (/sys/class/powercap/intel-rapl:*)
readable by root only: at full resolution they are a power side channel that
leaks secrets from other processes and the kernel (PLATYPUS, CVE-2020-8694).
This daemon runs as root, reads them at least one second apart and writes one
line per domain, "<name> <watts>" with 0.1 W resolution, to /run/rapl-watts/watts.

The installer copies the service to root-owned system paths.
"""
import os
import sys
import time
from pathlib import Path

POWERCAP = Path("/sys/class/powercap")
OUT = Path("/run/rapl-watts/watts")
INTERVAL = 1.0  # seconds; do not shorten, see above


def domains():
    """name -> (energy_uj path, wrap-around value). MSR interface only:
    intel-rapl-mmio duplicates package and dram."""
    found = {}
    for d in sorted(POWERCAP.glob("intel-rapl:*")):
        try:
            name = (d / "name").read_text().strip()
            wrap = int((d / "max_energy_range_uj").read_text())
        except (OSError, ValueError):
            continue
        if name.isprintable() and " " not in name:
            found.setdefault(name, (d / "energy_uj", wrap))
    return found


def energy(path):
    try:
        return int(path.read_text())
    except (OSError, ValueError):
        return None


def sample(path):
    value = energy(path)
    return value, time.monotonic()


def publish(text):
    tmp = OUT.with_name(OUT.name + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, OUT)  # readers never see a half-written file


def main():
    meters = domains()
    if not meters:  # at boot intel_rapl_msr may not have loaded yet
        print("rapl-watts: no RAPL domains yet, waiting", file=sys.stderr, flush=True)
        while not meters:
            time.sleep(5)
            meters = domains()
    last = {name: sample(path) for name, (path, _) in meters.items()}
    while True:
        # Wait after finishing the previous sweep, even after a delayed read.
        time.sleep(INTERVAL)
        lines = []
        for name, (path, wrap) in meters.items():
            prev, then = last[name]
            value, now = last[name] = sample(path)
            elapsed = now - then
            if value is None or prev is None or elapsed < INTERVAL:
                continue
            delta = value - prev
            if delta < 0:
                delta += wrap
            lines.append(f"{name} {delta / elapsed / 1e6:.1f}\n")
        publish("".join(lines))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
