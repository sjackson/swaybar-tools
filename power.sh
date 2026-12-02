#!/usr/bin/env bash
# Power draw for the swaybar.
# On AC: platform power from the Intel RAPL "psys" counter (needs the
#   /etc/udev/rules.d/99-rapl-psys.rules permission rule).
# On battery: battery voltage x current.

if [ "$(cat /sys/class/power_supply/AC/online)" = 1 ]; then
    dir=$(grep -lx psys /sys/class/powercap/intel-rapl:*/name | head -1)
    dir=${dir%/name}
    [ -r "$dir/energy_uj" ] || { echo "AC ?W"; exit; }
    e1=$(<"$dir/energy_uj"); t1=$(date +%s%N)
    sleep 0.5
    e2=$(<"$dir/energy_uj"); t2=$(date +%s%N)
    # The counter wraps around at max_energy_range_uj.
    (( e2 < e1 )) && e2=$(( e2 + $(<"$dir/max_energy_range_uj") ))
    uw=$(( (e2 - e1) * 1000000000 / (t2 - t1) ))   # microjoules per second = microwatts
else
    bat=/sys/class/power_supply/BAT0
    uw=$(( $(<"$bat/current_now") * $(<"$bat/voltage_now") / 1000000 ))
fi
printf '%d.%dW\n' $(( uw / 1000000 )) $(( uw % 1000000 / 100000 ))
