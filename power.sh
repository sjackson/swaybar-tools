#!/usr/bin/env bash
# Power draw for the swaybar.
# On AC: platform power ("psys"), from the rapl-watts root helper
#   (rapl-watts/), which publishes one-second averages in /run/rapl-watts/watts.
# On battery: battery voltage x current.

if [ "$(cat /sys/class/power_supply/AC/online)" = 1 ]; then
    f=/run/rapl-watts/watts
    w=
    # Ignore a stale file: the helper rewrites it every second.
    if [ -r "$f" ] && (( $(date +%s) - $(stat -c %Y "$f") < 5 )); then
        w=$(awk '$1 == "psys" { print $2 }' "$f")
    fi
    echo "${w:-AC ?}W"
else
    bat=/sys/class/power_supply/BAT0
    uw=$(( $(<"$bat/current_now") * $(<"$bat/voltage_now") / 1000000 ))
    printf '%d.%dW\n' $(( uw / 1000000 )) $(( uw % 1000000 / 100000 ))
fi
