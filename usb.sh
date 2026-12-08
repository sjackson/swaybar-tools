#!/usr/bin/env bash
# USB block for the swaybar: how many devices are plugged into the USB
# sockets. Hubs are not counted, nor devices on hard-wired ports (built-in
# camera, Bluetooth). Reads sysfs only, so sleeping devices stay asleep.

n=0
for d in /sys/bus/usb/devices/[0-9]*-*; do
    name=${d##*/}
    [[ $name == *:* ]] && continue                 # an interface, not a device
    [[ $(<"$d/bDeviceClass") == 09 ]] && continue  # hub
    root=${name%%.*}                               # the device on the root port
    type=$(<"/sys/bus/usb/devices/$root/port/connect_type") 2>/dev/null
    [[ $type == hardwired ]] && continue
    n=$((n + 1))
done
printf '\357\202\207 %s\n' "$n"  # U+F287, Font Awesome's USB icon, as UTF-8
