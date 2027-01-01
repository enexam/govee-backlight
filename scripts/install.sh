#!/bin/sh
# Install for the current KDE user. Never requests elevation or screen sharing.
# Discovery is the default. GOVEE_STRIP_IP optionally pins an address.
set -eu
cd -- "$(dirname -- "$0")/.."
config=${XDG_CONFIG_HOME:-$HOME/.config}
data=${XDG_DATA_HOME:-$HOME/.local/share}
lib=$HOME/.local/lib/govee-backlight
device_env=$config/govee-backlight/device.env

if [ -e "${XDG_STATE_HOME:-$HOME/.local/state}/govee-backlight/previous-services" ]; then
    printf '%s\n' 'Run scripts/room-service disable before updating, then enable it again.' >&2
    exit 1
fi
if systemctl --user is-active --quiet govee-backlight.service govee-backlight-configure.service; then
    printf '%s\n' 'Stop Govee Backlight or finish choosing the monitor before updating.' >&2
    exit 1
fi
if [ ! -e "$device_env" ] && [ -n "${GOVEE_STRIP_IP:-}" ]; then
    python3 -c 'import ipaddress, sys; ip = ipaddress.IPv4Address(sys.argv[1]); sys.exit(not ip.is_private)' "$GOVEE_STRIP_IP" ||
        { printf '%s\n' 'GOVEE_STRIP_IP must be a private IPv4 address.' >&2; exit 1; }
    install -Dm600 /dev/null "$device_env"
    printf 'GOVEE_STRIP_IP=%s\n' "$GOVEE_STRIP_IP" > "$device_env"
fi

# Remove the flat layout used before the package directory existed.
rm -f -- "$lib/backlight.py" "$lib/processing.py"
rm -rf -- "$lib/__pycache__" "$lib/govee_backlight"
for module in src/govee_backlight/*.py; do
    install -Dm644 "$module" "$lib/govee_backlight/${module##*/}"
done
install -Dm755 scripts/govee-backlight-preset "$HOME/.local/bin/govee-backlight-preset"
install -Dm644 packaging/systemd/govee-backlight.service "$config/systemd/user/govee-backlight.service"
install -Dm644 packaging/systemd/govee-backlight-configure.service "$config/systemd/user/govee-backlight-configure.service"
install -Dm644 packaging/applications/govee-backlight.desktop "$data/applications/govee-backlight.desktop"
install -Dm644 packaging/applications/govee-backlight-autostart.desktop "$config/autostart/govee-backlight-autostart.desktop"
systemctl --user daemon-reload
if command -v kbuildsycoca6 >/dev/null 2>&1; then
    kbuildsycoca6
fi
printf '%s\n' 'Installed. Automatic startup skips capture until you approve a monitor in KDE.'
