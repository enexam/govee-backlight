# Govee Backlight

Sync a Govee H6609 strip to one KDE Plasma Wayland monitor. The app captures the screen locally and sends colors over the LAN. It uses no cloud service.

## Requirements

- KDE Plasma on Wayland, the ScreenCast portal and PipeWire.
- Python 3.11 or later, PyGObject, GStreamer `pipewiresrc`, base video plugins and `appsink`.
- An H6609 with LAN Control enabled in Govee Home.
- A [firewall rule](docs/network.md) for strip replies on UDP 4002.

## Install

```sh
sh scripts/install.sh
```

The installer requires no root and does not start capture. Stop the service before an update. It installs the app under `~/.local/lib/govee-backlight` and the preset command under `~/.local/bin`.

## First use

1. In the launcher, right-click **Govee Backlight** and choose **Choose Monitor for Automatic Start**. Select the monitor and allow restoring it.
2. Open **Govee Backlight** to start syncing. It also starts at KDE login with the saved monitor. It never chooses a monitor itself.
3. Stop with **Stop Screen Backlight**, KDE's screen-sharing indicator, or `systemctl --user stop govee-backlight.service`.

Disable **Govee Backlight on Login** in KDE Autostart to stop automatic startup. Choose the monitor again if its permission changes. The app does not restore Govee scenes; use Govee Home.

```sh
govee-backlight-preset balanced
govee-backlight-preset show
govee-backlight-preset --cycle 15
```

The optional [room controller](docs/room-controller.md) adds steady scenes, automatic game ambience, blackout and the OpenRGB lights of one specific PC.

See [configuration](docs/configuration.md), [design](docs/design.md), [protocol](docs/protocol.md), [network](docs/network.md), and [contributing](CONTRIBUTING.md).

## Uninstall

If the room controller is enabled, run `scripts/room-service disable` first.

```sh
systemctl --user stop govee-backlight.service govee-backlight-configure.service
rm -rf ~/.local/lib/govee-backlight ~/.local/state/govee-backlight ~/.config/govee-backlight
rm -f ~/.local/bin/govee-backlight-preset \
  ~/.config/systemd/user/govee-backlight.service ~/.config/systemd/user/govee-backlight-configure.service \
  ~/.local/share/applications/govee-backlight.desktop ~/.config/autostart/govee-backlight-autostart.desktop
systemctl --user daemon-reload
```

Remove the firewall rule if nothing else uses it.

## License

MIT. See [LICENSE](LICENSE). Govee and H6609 are trademarks of their owner; this project is not affiliated with Govee.
