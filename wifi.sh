#!/usr/bin/env bash
# Wifi helpers for the sway bar.
#   wifi.sh toggle   - turn the wifi radio on/off
#   wifi.sh menu     - pick an access point (by BSSID) from a wofi list

notify() { notify-send -a wifi -t 3000 "Wifi" "$1"; }

toggle() {
    if [ "$(nmcli radio wifi)" = enabled ]; then
        nmcli radio wifi off && notify "Radio off"
    else
        nmcli radio wifi on && notify "Radio on"
    fi
}

menu() {
    if [ "$(nmcli radio wifi)" != enabled ]; then
        nmcli radio wifi on
        sleep 3
    fi

    local -a lines bssids ssids secs
    local line inuse bssid ssid signal chan sec mark
    while IFS= read -r line; do
        # nmcli escapes ':' inside fields as '\:'
        line="${line//\\:/§}"
        IFS=: read -r inuse bssid ssid signal chan sec <<<"$line"
        bssid="${bssid//§/:}"
        ssid="${ssid//§/:}"
        [ -z "$ssid" ] && continue
        mark=" "; [ "$inuse" = "*" ] && mark="●"
        lines+=("$(printf '%s %-24s %s  %3s%%  ch %-3s %s' "$mark" "$ssid" "$bssid" "$signal" "$chan" "${sec:-open}")")
        bssids+=("$bssid"); ssids+=("$ssid"); secs+=("$sec")
    done < <(nmcli -t -f IN-USE,BSSID,SSID,SIGNAL,CHAN,SECURITY dev wifi list --rescan auto | sort -t: -k4 -nr)

    [ ${#lines[@]} -eq 0 ] && { notify "No access points found"; return; }

    local choice i
    choice=$(printf '%s\n' "${lines[@]}" | wofi --dmenu -i -p "Access point" --width 700) || return
    for i in "${!lines[@]}"; do
        [ "${lines[$i]}" = "$choice" ] && break
    done
    [ "${lines[$i]}" = "$choice" ] || return

    bssid="${bssids[$i]}"; ssid="${ssids[$i]}"
    notify "Connecting to $ssid ($bssid)..."
    if out=$(nmcli dev wifi connect "$bssid" 2>&1); then
        notify "Connected to $ssid ($bssid)"
        return
    fi

    # Saved profile missing or wrong secret: ask for the password
    if [ -n "${secs[$i]}" ]; then
        local pw
        pw=$(wofi --dmenu --password -p "Password for $ssid" --lines 1) || return
        [ -z "$pw" ] && return
        # --ask reads the secret from stdin, keeping it out of nmcli's argv
        # (which is otherwise visible to same-user processes via /proc).
        if out=$(printf '%s\n' "$pw" | nmcli --ask dev wifi connect "$bssid" 2>&1); then
            notify "Connected to $ssid ($bssid)"
            return
        fi
    fi
    notify "Failed: ${out##*Error: }"
}

case "$1" in
    toggle) toggle ;;
    menu) menu ;;
    *) echo "usage: $0 toggle|menu" >&2; exit 1 ;;
esac
