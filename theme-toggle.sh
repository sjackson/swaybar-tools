#!/usr/bin/env bash
# Light/dark theme toggle for the swaybar (i3status-rs custom block).
#   theme-toggle.sh          print current mode icon
#   theme-toggle.sh toggle   switch mode

scheme=$(gsettings get org.gnome.desktop.interface color-scheme)

# qt5ct picks up config changes live; restart Qt apps if one doesn't.
qt5ct_set() {
    local conf=~/.config/qt5ct/qt5ct.conf
    sed -i -e "s|^color_scheme_path=.*|color_scheme_path=/usr/share/qt5ct/colors/$1|" \
           -e "s|^icon_theme=.*|icon_theme=$2|" "$conf"
}

# $1 = background, $2 = text, $3 = inactive workspace text
bar_set() {
    # Each output can have its own bar. Keep their live colours in sync.
    local bar
    while read -r bar; do
        swaymsg -q bar "$bar" colors background "$1"
        swaymsg -q bar "$bar" colors statusline "$2"
        swaymsg -q bar "$bar" colors inactive_workspace "${1}00" "${1}00" "$3"
    done < <(swaymsg -rt get_bar_config | python3 -c '
import json, re, sys
for name in json.load(sys.stdin):
    if re.fullmatch(r"bar-[A-Za-z0-9_-]+", name):
        print(name)')
    # Persist in sway config so `swaymsg reload` keeps the mode.
    sed -i -e "s|^\(\s*\)background #.*|\1background $1|" \
           -e "s|^\(\s*\)statusline #.*|\1statusline $2|" \
           -e "s|^\(\s*\)inactive_workspace #.*|\1inactive_workspace ${1}00 ${1}00 $3|" \
           ~/.config/sway/config
    # i3status-rs block colours; SIGUSR2 makes it restart and reread its config.
    sed -i -e "s|^idle_bg = .*|idle_bg = \"$1\"|" \
           -e "s|^idle_fg = .*|idle_fg = \"$2\"|" \
           ~/.config/swaybar/config.toml
    pkill -USR2 -x i3status-rs
}

# New foot windows start in this theme; running ones are switched by signal.
foot_set() {
    sed -i "s|^initial-color-theme=.*|initial-color-theme=$1|" ~/.config/foot/foot.ini
}

# makoctl fails quietly if mako is not running; it reads config on next start.
mako_set() {
    cp ~/.config/mako/config-$1 ~/.config/mako/config
    makoctl reload 2>/dev/null
}

if [ "$1" = "toggle" ]; then
    if [ "$scheme" = "'prefer-dark'" ]; then
        gsettings set org.gnome.desktop.interface color-scheme 'prefer-light'
        gsettings set org.gnome.desktop.interface gtk-theme 'Adwaita'
        pkill -USR2 -x foot   # foot: switch to [colors-light]
        foot_set light
        mako_set light
        cp ~/.config/swaylock/config-light ~/.config/swaylock/config
        qt5ct_set airy.conf breeze
        bar_set '#e8e8e8' '#202020' '#707070'
        cp ~/.config/wofi/style-dark.css ~/.config/wofi/style.css
    else
        gsettings set org.gnome.desktop.interface color-scheme 'prefer-dark'
        gsettings set org.gnome.desktop.interface gtk-theme 'Adwaita-dark'
        pkill -USR1 -x foot   # foot: switch to [colors-dark]
        foot_set dark
        mako_set dark
        cp ~/.config/swaylock/config-dark ~/.config/swaylock/config
        qt5ct_set darker.conf breeze-dark
        bar_set '#323232' '#ffffff' '#5c5c5c'
        cp ~/.config/wofi/style-light.css ~/.config/wofi/style.css
    fi
    exit 0
fi

# wofi is deliberately inverted (light menu in dark mode).
# Shows the current mode: moon (f186) when dark, sun (f185) when light.
if [ "$scheme" = "'prefer-dark'" ]; then printf '  \n'; else printf '  \n'; fi
