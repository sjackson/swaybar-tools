# swaybar popups

Click a block on the sway bar and a card drops down under it with the detail
behind the number: graphs, device lists, controls. The bar itself is
[i3status-rust](https://github.com/greshake/i3status-rust); the popups are
small GTK3 layer-shell windows written in Python.

## The popups

| Bar block | Popup | What it shows |
|---|---|---|
| net | `network-popup.py` | Live traffic graphs and totals, busiest apps, connection details, public IP on demand, health checks (gateway and internet ping, DNS, NetworkManager connectivity), VPNs, saved WiFi networks, Docker networks |
| AP | `wifi-popup.py` | Every access point by BSSID, sorted by signal. Click one to connect; a password field appears if needed |
| bluetooth | `bluetooth-popup.py` | Radio switch, paired devices (connect, battery, trust, forget), scan and pair with PIN/passkey prompts. Talks to BlueZ over D-Bus |
| USB | `usb-popup.py` | Each USB socket and what is plugged into it (kind, maker, link speed, driver, power draw, sleeping or awake, mounted drives), the charger on the USB-C port and how much power it offers, and the built-in USB devices (camera, Bluetooth) |
| battery | `battery-popup.py` | Charge, time left, health against design capacity, rate/charge/voltage graphs, charge mode and charge limits |
| power | `power-popup.py` | Power draw from every meter the laptop exposes (RAPL platform, package, cores, graphics, memory, battery), with history graphs |
| sound | `sound-popup.py` | Volume with a live level meter, output device and port, balance, per-app volume, now-playing controls, microphone |
| memory | `memory-popup.py` | Used / cache / free, graphs for used, cache and swap, the programs using the most memory |
| temperature | `temps-popup.py` | CPU package and per-core temperatures, NVMe, WiFi, fan speed, with history graphs |
| cpu | `cpu-popup.py` | Overall usage graph, a small graph per thread with its clock speed, the busiest processes |
| time | `clock-popup.py` | Time and date, month calendar with week numbers, world clocks, sunrise/sunset, time sync status, timer and stopwatch |
| brightness | `display-popup.py` | Per-screen brightness, contrast, gamma, colour temperature, extra dimming, invert and night light |

Other scripts the bar uses:

- `usb.sh`: the USB block, the number of devices plugged into the USB sockets.
- `power.sh`: the power-draw block (RAPL platform power on AC, battery current × voltage unplugged).
- `wifi.sh`: `toggle` turns the WiFi radio on or off (right-click on net/AP); `menu` picks an access point from a wofi list.
- `theme-toggle.sh`: the light/dark block. Flips GTK, Qt (qt5ct) and the bar colours; open popups follow live.

### Using them

- **Open / close:** click the bar block. Esc or ✕ also closes. The CPU, memory, temps, power and USB cards close when you click anywhere on them.
- **Sound:** right-click the sound block to mute or unmute audio output.
- **Brightness:** scroll over the sun to adjust that screen in 5% steps, or click for a slider. The laptop uses `brightnessctl`. External screens use software dimming from 10% to 100% through `gammad`, leaving the monitor's own backlight setting unchanged. See [Display settings](#display-settings) for per-screen overrides.
- **Several at once:** open popups sit side by side under the bar in the same order as their blocks.
- **Workspaces:** a popup belongs to the workspace you opened it on. It hides when you switch away and comes back when you return. Click its bar block on another workspace to bring it there.
- **Pin:** the pin button in each popup's header keeps it on every workspace. The icon stands upright when pinned, tilted when not.
- **Clock timer:** while a timer or stopwatch runs, closing the clock only hides it, so the timer keeps going.
- **Light/dark:** popups follow `org.gnome.desktop.interface color-scheme`, which `theme-toggle.sh` sets.
- **Busiest apps (network):** the list adds up to the card's total traffic.
  - Each app's TCP traffic, read with `ss`. Connections over loopback (localhost) are left out, since they never reach the network.
  - **System / other users:** connections of root and other users, such as snapd downloading snap updates. Without root, `ss` shows their traffic but not which program owns them.
  - **Other traffic:** what the card moved beyond the listed apps: UDP (including QUIC, which browsers use a lot), connections that open and close between samples, and packet headers. Hidden below 1 KB/s.
- **USB:** one entry per physical socket. Linux sees each USB-A 3 socket as two ports (a USB 2 and a USB 3 half), and a USB-C socket on two buses; the popup merges them. Built-in devices sit on hard-wired ports and are listed apart; the bar block and the headline count only what is plugged into a socket. A USB 3 device that came up at USB 2 speed gets a warning: usually a USB 2 cable. Everything comes from sysfs, so opening the popup does not wake sleeping devices.

### Display settings

Click the sun on the screen you want to change. The laptop panel supplies
the defaults. On a desktop, the primary output or first active output by
Sway ID supplies them. Changing focus leaves the defaults alone.

- Each control follows the main screen until you adjust it on that output.
  For example, change HDMI contrast and it will still follow laptop brightness,
  including brightness keys, down to the external minimum of 10%.
- Click **↶ Main** beside an override to follow the main screen again for
  that control. **Use main** clears all overrides for that connector, including
  brightness. Overrides survive disconnects and restarts.
- Presets set contrast, gamma, warmth, extra dim and invert together. **Normal**
  sets neutral picture values. **Reset** on the main screen does the same.
  Presets leave brightness and the night-light settings alone.
- **Follow gammastep schedule** replaces manual warmth with the scheduled
  temperature for that screen. The location and timing are shared. The switch,
  Day and Night temperatures can each be overridden separately.

### How it works

All popups run in one resident process, `popupd.py`, so a click opens a popup
in milliseconds instead of waiting for Python and GTK to start. The bar runs
`<name>-popup.py toggle`, which hands the click to the daemon over a Unix socket
(`popupctl.py`) without loading GTK and starts the daemon on demand. The daemon
and `gammad` require a user-owned `XDG_RUNTIME_DIR` with mode `0700`, as normally
provided by the login session.

Shared look and plumbing (cards, graphs, stacking, theming, workspace
tracking over sway IPC) is in `popup_common.py`.

The sound popup downloads remote artwork directly from public addresses on
standard HTTP or HTTPS ports. Local artwork from media players is also supported.

`gammad/` is a small C daemon that holds a gamma ramp on every output through
`wlr-gamma-control`, for the display popup's picture settings. It keeps
running after the popup closes. Existing `display-state` picture values are
the defaults. Overrides use keys such as `contrast.HDMI-A-1`. Existing
per-connector brightness values are preserved. The main Day and Night
temperatures still come from `~/.config/gammastep/config.ini`.

`rapl-watts/` is a small root service for the power block and power popup.
The RAPL energy counters are root-only, because read at full speed they leak
secrets from other programs and the kernel through power use (PLATYPUS,
CVE-2020-8694). The service waits at least one second between readings and
publishes coarse averages in `/run/rapl-watts/watts`.

## Install

Clone the repo anywhere and run the installer as yourself (it uses `sudo`
where it needs root):

```sh
git clone <this repo> ~/develop/swaybar-tools
~/develop/swaybar-tools/install.sh
```

It does steps 1, 2, 3 and 5 below:

- Installs the packages with pacman (Arch and derivatives), apt (Debian, Ubuntu), dnf (Fedora) or zypper (openSUSE). It checks each name first and lists any the repositories lack, rather than failing. On other distros it lists what to install.
- Links `~/.config/swaybar` to the clone and builds `gammad`.
- Offers the `rapl-watts` service and a battery udev rule, for your battery and your admin group (`wheel` or `sudo`).
- Prints the sway config to add (step 4) and the values to adjust (step 6).

Run it again at any time. Options: `--no-packages`, `--yes` (accept the optional
root steps), `--dry-run` (print commands only). Only the Arch path has been run
for real. Debian and Ubuntu ship Font Awesome 4 and may lack i3status-rust: the
installer says so and where to get them.

For an existing installation, rerun `~/.config/swaybar/install.sh --no-packages`
after updating the checkout. Accept the `rapl-watts` prompt if you use the
service, then start a new Sway session to load the updated desktop daemons.

The steps below are what it does, for doing it by hand. They use Arch package
names.

### 1. Dependencies

Required:

```sh
sudo pacman -S sway i3status-rust python-gobject gtk3 gtk-layer-shell \
    otf-font-awesome networkmanager iw bluez libpulse playerctl \
    brightnessctl libnotify iproute2 iputils xdg-utils
```

Optional:

| Package | Used for |
|---|---|
| `pavucontrol` | mixer button in the sound popup |
| `wofi` | `wifi.sh menu` |
| `gammastep` | night-light schedule in the display popup (gammastep itself must not run: only one program can own the screen colours) |
| `docker` | Docker networks section of the network popup |
| `qt5ct` | Qt half of `theme-toggle.sh` |

To build `gammad`: `base-devel` and `wayland` (for `wayland-scanner`).

### 2. Put the files in place

The scripts and `config.toml` expect to live at `~/.config/swaybar`. Clone
there, or symlink a clone:

```sh
git clone <this repo> ~/develop/swaybar-tools
ln -s ~/develop/swaybar-tools ~/.config/swaybar
```

### 3. Build gammad

```sh
make -C ~/.config/swaybar/gammad
```

### 4. Sway config

For separate display controls and brightness readings, use one bar per output in
`~/.config/sway/config`. Match both `output` and `SWAYBAR_OUTPUT` to the name
from `swaymsg -t get_outputs`. For example, on a laptop with an HDMI monitor:

```
bar {
    id bar-0
    output eDP-1
    position top
    font pango:DejaVu Sans Mono, Font Awesome 7 Free Solid, Font Awesome 7 Brands, 10
    status_command env SWAYBAR_OUTPUT=eDP-1 i3status-rs ~/.config/swaybar/config.toml
}

bar {
    id bar-hdmi
    output HDMI-A-1
    position top
    font pango:DejaVu Sans Mono, Font Awesome 7 Free Solid, Font Awesome 7 Brands, 10
    status_command env SWAYBAR_OUTPUT=HDMI-A-1 i3status-rs ~/.config/swaybar/config.toml
}

# Follow the main backlight and restore saved display settings.
exec ~/.config/swaybar/gammad/gammad
```

Add a matching bar for any further output. A single shared bar without
`SWAYBAR_OUTPUT` follows the focused screen. `theme-toggle.sh` updates bars
whose IDs start with `bar-`.

Then `swaymsg reload`.

### 5. Power meters and battery controls (optional)

The power block and power popup need the `rapl-watts` service. Install the
reviewed script and service unit into root-owned directories.

```sh
sudo install -D -T -m 0755 -- ~/.config/swaybar/rapl-watts/rapl-watts.py /usr/local/libexec/rapl-watts &&
sudo install -D -T -m 0644 -- ~/.config/swaybar/rapl-watts/rapl-watts.service /etc/systemd/system/rapl-watts.service &&
sudo systemctl daemon-reload &&
sudo systemctl enable rapl-watts.service &&
sudo systemctl restart rapl-watts.service
```

To update the service, repeat the installation commands. To remove it, run the
following commands.

```sh
sudo systemctl disable --now rapl-watts.service &&
sudo rm -f -- /usr/local/libexec/rapl-watts /etc/systemd/system/rapl-watts.service &&
sudo systemctl daemon-reload
```

Without the service, power on AC shows `?W` and the RAPL meters in the popup
say `rapl-watts not running`.

The battery charge mode and charge limits are root-only too.
`udev/99-battery-charge-control.rules` lets members of `wheel` change them:

```sh
sudo cp ~/.config/swaybar/udev/99-battery-charge-control.rules /etc/udev/rules.d/
sudo udevadm control --reload && sudo udevadm trigger
```

Without it the battery controls are read-only.

Do not make the RAPL counters world-readable with a udev rule or `chmod`: that
re-opens the PLATYPUS side channel. If you did so before, delete the rule and
reboot to restore the kernel's root-only default.

### 6. Adjust for your machine

Some values are specific to this laptop:

- `config.toml`: the Bluetooth device MAC, and the `wlo1` WiFi interface in the AP block.
- `clock-popup.py`: `HOME` (sunrise/sunset location) and the `WORLD` clocks.
- `power.sh` and `udev/99-battery-charge-control.rules`: `AC` and `BAT0` power-supply names.

## Developing

- Run `python3 -m unittest` and `make -C gammad check` to check display inheritance and gamma ramps without touching the displays.
- After updating the display controls, rebuild with `make -C gammad` and restart both `gammad` and the popup daemon. Logging out and back in also picks up the rebuilt daemon with the Sway configuration above.

- After editing popup code, run `~/.config/swaybar/popupctl.py quit`. The next click starts the daemon with the new code. Quitting closes open popups, including a running clock timer.
- Run a popup in its own process for debugging: `./cpu-popup.py` (no argument). Errors go to the terminal.
- The daemon logs to `$XDG_RUNTIME_DIR/swaybar-popupd.log`.
- `pkill -x gammad` restores normal screen colours.
