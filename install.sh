#!/usr/bin/env bash
# Install the swaybar popups for the current user:
#   1. the packages they need, with this distro's package manager
#   2. a link from ~/.config/swaybar to this clone
#   3. gammad, built in place
#   4. optionally, the rapl-watts service and the battery udev rule (sudo)
# Safe to run again. Run as yourself, not with sudo: it asks for sudo itself.

set -euo pipefail

usage() {
    cat <<EOF
Usage: ./install.sh [options]

  --no-packages   skip installing packages
  --yes           install rapl-watts and the battery rule without asking
  --dry-run       print the commands instead of running them
  -h, --help      show this help

OS_RELEASE=<file> reads that file instead of /etc/os-release (for testing).
EOF
}

DRY_RUN=false
PACKAGES=true
YES=false
for arg in "$@"; do
    case $arg in
        --dry-run) DRY_RUN=true ;;
        --no-packages) PACKAGES=false ;;
        --yes) YES=true ;;
        -h|--help) usage; exit 0 ;;
        *) usage >&2; exit 2 ;;
    esac
done

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
DEST=$HOME/.config/swaybar   # the scripts and config.toml use this path
OS_RELEASE=${OS_RELEASE:-/etc/os-release}

say()  { printf '\033[1m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[33mwarning:\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[31merror:\033[0m %s\n' "$*" >&2; exit 1; }

run() {
    if $DRY_RUN; then
        printf '+'; printf ' %q' "$@"; printf '\n'
    else
        "$@"
    fi
}

ask() {
    $YES && return 0
    [[ -t 0 ]] || return 1
    local reply
    read -rp "$1 [y/N] " reply
    [[ $reply == [yY]* ]]
}

[[ $EUID -ne 0 ]] || die "run as your own user, not root: it uses sudo where needed"

# ---------------------------------------------------------------- packages
# One list per package-manager family. "a|b" means the first of a, b that the
# repositories have. Names are checked before installing, so a name a distro
# lacks is reported instead of failing the whole install.

PKGS_PACMAN=(
    sway i3status-rust python python-gobject gtk3 gtk-layer-shell glib2
    "otf-font-awesome|ttf-font-awesome" networkmanager iw bluez libpulse
    playerctl brightnessctl libnotify iproute2 iputils xdg-utils
    base-devel wayland
)
PKGS_APT=(
    sway "i3status-rust|i3status-rs" python3 python3-gi gir1.2-gtk-3.0
    gir1.2-gtklayershell-0.1 libglib2.0-bin fonts-font-awesome network-manager
    iw bluez pulseaudio-utils playerctl brightnessctl libnotify-bin iproute2
    iputils-ping xdg-utils
    build-essential libwayland-dev libwayland-bin
)
PKGS_DNF=(
    sway "i3status-rs|i3status-rust" python3 python3-gobject gtk3
    gtk-layer-shell glib2
    "fontawesome-6-free-fonts|fontawesome-fonts-all|fontawesome4-fonts"
    NetworkManager iw bluez pulseaudio-utils playerctl brightnessctl libnotify
    iproute iputils xdg-utils
    gcc make wayland-devel
)
PKGS_ZYPPER=(
    sway i3status-rust python3 python3-gobject python3-gobject-Gdk
    typelib-1_0-Gtk-3_0 typelib-1_0-GtkLayerShell-0_1 glib2-tools
    fontawesome-fonts NetworkManager iw bluez pulseaudio-utils playerctl
    brightnessctl libnotify-tools iproute2 iputils xdg-utils
    gcc make wayland-devel
)
OPTIONAL="pavucontrol (sound popup mixer button), wofi (wifi.sh menu),
gammastep (display popup night-light schedule), docker (network popup's
Docker section), qt5ct (Qt half of theme-toggle.sh)"

detect_family() {
    [[ -r $OS_RELEASE ]] || return 0
    local id
    # shellcheck disable=SC1090  # a file chosen at run time
    for id in $(. "$OS_RELEASE"; echo "${ID:-} ${ID_LIKE:-}"); do
        case $id in
            arch) echo pacman; return ;;
            debian|ubuntu) echo apt; return ;;
            fedora|rhel) echo dnf; return ;;
            opensuse*|suse|sles) echo zypper; return ;;
        esac
    done
}

# Does the package manager's repository have this package?
available() {
    local mgr=$1 pkg=$2 tool
    case $mgr in
        pacman) tool=pacman ;; apt) tool=apt-cache ;;
        dnf) tool=dnf ;; zypper) tool=zypper ;;
    esac
    # A dry run on another distro has no package manager to ask.
    if ! command -v "$tool" >/dev/null; then $DRY_RUN; return; fi
    case $mgr in
        pacman) pacman -Si "$pkg" ;;
        apt)    [[ $(apt-cache policy "$pkg" 2>/dev/null) =~ Candidate:\ [^\(] ]] ;;
        dnf)    dnf -q info "$pkg" ;;
        zypper) zypper -q search -x "$pkg" ;;
    esac >/dev/null 2>&1
}

install_packages() {
    local mgr list choice name
    mgr=$(detect_family)
    case $mgr in
        pacman) list=("${PKGS_PACMAN[@]}") ;;
        apt)    list=("${PKGS_APT[@]}") ;;
        dnf)    list=("${PKGS_DNF[@]}") ;;
        zypper) list=("${PKGS_ZYPPER[@]}") ;;
        *)
            warn "unknown distro: install these yourself, then run ./install.sh --no-packages:"
            warn "  sway, i3status-rust, Python 3 with PyGObject, GTK 3 and gtk-layer-shell"
            warn "  typelibs, Font Awesome, NetworkManager (nmcli), iw, BlueZ, pactl/parec/paplay,"
            warn "  playerctl, brightnessctl, notify-send, ip/ss, ping, gsettings, xdg-open,"
            warn "  a C compiler, make, wayland-scanner and the wayland-client library"
            return
            ;;
    esac

    say "Checking packages ($mgr)"
    [[ $mgr == apt ]] && run sudo apt-get update
    local want=() missing=()
    for choice in "${list[@]}"; do
        local found=
        IFS='|' read -ra names <<<"$choice"
        for name in "${names[@]}"; do
            if available "$mgr" "$name"; then found=$name; break; fi
        done
        if [[ -n $found ]]; then want+=("$found"); else missing+=("${choice//|/ or }"); fi
    done

    say "Installing packages"
    case $mgr in
        pacman) run sudo pacman -S --needed "${want[@]}" ;;
        apt)    run sudo apt-get install "${want[@]}" ;;
        dnf)    run sudo dnf install "${want[@]}" ;;
        zypper) run sudo zypper install "${want[@]}" ;;
    esac

    if ((${#missing[@]})); then
        warn "not in this distro's repositories, install another way:"
        printf '  %s\n' "${missing[@]}" >&2
        if [[ " ${missing[*]} " == *i3status* ]]; then
            warn "i3status-rust: see https://github.com/greshake/i3status-rust (cargo install or a release build)"
        fi
    fi
    if [[ $mgr == apt ]]; then
        warn "Debian and Ubuntu ship Font Awesome 4; the bar's icons need 5 or later"
        warn "(https://fontawesome.com/download, \"Free for Desktop\", into ~/.local/share/fonts)"
    fi
}

$PACKAGES && install_packages

# ------------------------------------------------------- ~/.config/swaybar
say "Linking $DEST"
if [[ -e $DEST || -L $DEST ]]; then
    if [[ $(readlink -f "$DEST") == "$REPO" ]]; then
        echo "already points here"
    else
        die "$DEST exists and is not this clone ($REPO): move it away and run again"
    fi
else
    run mkdir -p "$HOME/.config"
    run ln -s "$REPO" "$DEST"
fi

# ------------------------------------------------------------------ gammad
say "Building gammad"
run make -C "$REPO/gammad" ||
    warn "gammad did not build: the display popup's picture settings will not work"

# -------------------------------------------------------------- rapl-watts
rapl=(/sys/class/powercap/intel-rapl*)
if [[ ! -e ${rapl[0]} ]]; then
    echo "No RAPL power meters: skipping rapl-watts"
elif [[ ! -d /run/systemd/system ]]; then
    warn "rapl-watts needs systemd: skipping it (power on AC will show ?W)"
elif ask "Install the rapl-watts root service for the power block and popup?"; then
    say "Installing rapl-watts"
    run sudo install -D -T -m 0755 -- "$REPO/rapl-watts/rapl-watts.py" /usr/local/libexec/rapl-watts
    run sudo install -D -T -m 0644 -- "$REPO/rapl-watts/rapl-watts.service" /etc/systemd/system/rapl-watts.service
    run sudo systemctl daemon-reload
    run sudo systemctl enable rapl-watts.service
    run sudo systemctl restart rapl-watts.service
fi

# ---------------------------------------------------- battery charge rule
battery=
for b in /sys/class/power_supply/BAT*; do
    [[ -e $b ]] && { battery=${b##*/}; break; }
done
files=()
for f in charge_types charge_control_start_threshold charge_control_end_threshold; do
    [[ -n $battery && -e /sys/class/power_supply/$battery/$f ]] && files+=("$f")
done
group=
for g in wheel sudo; do
    [[ " $(id -nG) " == *" $g "* ]] && { group=$g; break; }
done

if ((${#files[@]} == 0)); then
    echo "No battery charge controls: skipping the udev rule"
elif [[ -z $group ]]; then
    warn "you are not in wheel or sudo: skipping the battery rule (charge controls stay read-only)"
elif ask "Let members of $group change $battery's charge mode and limits (udev rule)?"; then
    say "Installing the battery udev rule"
    rule="# Let members of \"$group\" change the battery charge mode and charge
# limits (used by the swaybar battery popup). Written by install.sh.
SUBSYSTEM==\"power_supply\", KERNEL==\"$battery\", RUN+=\"/bin/sh -c 'cd /sys%p && chgrp $group ${files[*]} && chmod g+w ${files[*]}'\""
    if $DRY_RUN; then
        echo "+ sudo tee /etc/udev/rules.d/99-battery-charge-control.rules <<<"
        echo "$rule"
    else
        echo "$rule" | sudo tee /etc/udev/rules.d/99-battery-charge-control.rules >/dev/null
    fi
    run sudo udevadm control --reload
    run sudo udevadm trigger --subsystem-match=power_supply
fi

# ------------------------------------------------------------- next steps
wifi=
for w in /sys/class/net/*/wireless; do
    [[ -e $w ]] && { wifi=$(basename "$(dirname "$w")"); break; }
done

cat <<EOF

$(say "Done. Still to do by hand:")

1. Add the bar to ~/.config/sway/config, then run: swaymsg reload

    bar {
        position top
        font pango:DejaVu Sans Mono, Font Awesome 7 Free Solid, Font Awesome 7 Brands, 10
        status_command i3status-rs ~/.config/swaybar/config.toml
    }

    # Restore picture settings from the display popup.
    exec [ -f ~/.config/swaybar/display-state ] && ~/.config/swaybar/gammad/gammad

   For independent brightness on multiple screens, use the per-output bar
   example in README.md (step 4). The shared bar above follows focus.

   The font names are for Font Awesome 7. If you have another version, list
   its names with: fc-list : family | grep -i awesome

2. Set the values in the repo that belong to the author's laptop:
   - config.toml: the Bluetooth device MAC, and the WiFi interface "wlo1"${wifi:+ (yours is $wifi)}
   - clock-popup.py: HOME (sunrise/sunset location) and the WORLD clocks
   - power.sh: the AC and BAT0 power-supply names${battery:+ (your battery is $battery)}

If you upgraded an existing installation, start a new Sway session to load the updated daemons.

Optional packages: $OPTIONAL
EOF
