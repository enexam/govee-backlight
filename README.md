# Govee Backlight

Govee Backlight syncs a Govee H6609 LED strip to one monitor on KDE Plasma (Wayland). It captures the monitor through the KDE ScreenCast portal and sends colors to the strip over the local network with the Govee LAN protocol. It uses no cloud service.

## Layout

| Path | Contents |
| --- | --- |
| `src/govee_backlight/` | The application: `backlight.py` (capture, portal, strip protocol), `processing.py` (sampling and filters), `preset.py` (color presets). |
| `tests/` | Unit tests. They need no screen, strip or desktop libraries. |
| `tools/` | `benchmark.py` (offline pipeline benchmark) and `slot_pattern.py` (strip slot diagnostic). |
| `test-pages/` | Fullscreen pages for live checks: `calibrate.html` (layout) and `tune.html` (color). |
| `packaging/` | systemd user units and KDE desktop entries. |
| `examples/profile.example.toml` | Processing profile with every setting and its range. |
| `scripts/` | `install.sh` and the `govee-backlight-preset` launcher. |

## Requirements

- KDE Plasma on Wayland with the ScreenCast portal and PipeWire.
- System Python 3.11 or later with PyGObject and GStreamer (`pipewiresrc`, base video plugins, `appsink`).
- A Govee H6609 with **LAN Control** enabled in Govee Home, on a stable private IPv4 address. Reserve the address on the router.
- A firewall rule that accepts UDP 4002 from the strip. See [Firewall](#firewall).

## Install

The installer copies the application to `~/.local/lib/govee-backlight`, installs the user units and desktop entries, and installs `~/.local/bin/govee-backlight-preset`. It needs no root access and does not start capture. Stop the service before an update.

```sh
GOVEE_STRIP_IP=<strip-ipv4> sh scripts/install.sh
```

The first install writes the address to `~/.config/govee-backlight/device.env` with mode `0600`. Later installs keep that file, so `GOVEE_STRIP_IP` is optional. To change the address, edit `device.env` and update the firewall rule.

## Use

1. Right-click **Govee Backlight** in the launcher and choose **Choose Monitor for Automatic Start**. In the KDE dialog, select the monitor and allow restoring it. The portal grant is saved in `~/.local/state/govee-backlight/portal-token` with mode `0600`.
2. Open **Govee Backlight** to start syncing. The service also starts at KDE login with the saved monitor. It never chooses a monitor itself.
3. Stop with **Stop Screen Backlight**, KDE's screen-sharing indicator, or `systemctl --user stop govee-backlight.service`.

To disable start at login, turn off **Govee Backlight on Login** in KDE Autostart. If the monitor or permission changes, choose the monitor again. The app does not restore Govee scenes when it stops; use Govee Home for that.

## Behavior

- **Pipeline:** portal → PipeWire → newest-frame queue → GStreamer downscale to 96×54 → 33 strip colors. Each color is the mean of a 5×5 patch at its LED group. The app stores no frames and sends sampled RGB values only to the configured strip.
- **Streaming:** colors stream continuously at the profile rate (24/s by default), whether or not the screen changes. A sparse stream makes the strip blink.
- **Strip state:** the service polls the strip every two seconds and opens capture only after the strip reports power on. Two consecutive power-off replies pause colors. Missed status replies are logged and do not interrupt the stream. A failed color send closes capture and reconnects. The app never powers on the strip.
- **Filters:** small changes are smoothed (85 ms); large changes bypass smoothing. An isolated near-black frame is held for up to 150 ms; sustained black passes through. Stable symmetric black bars are ignored.
- **Failures:** the unit restarts after 15 s if the process exits unexpectedly.

## Strip layout

The H6609 has 36 groups of three LEDs: 12 on each long edge and six on each short edge. Three corners share one color, so the strip takes 33 colors.

| Edge, walking from bottom-left | Slots |
| --- | --- |
| Bottom, left → right | 33 to 22 |
| Right, bottom → top | 22 to 17 |
| Top, right → left | 17 to 6 |
| Left, top → bottom | 6 to 1 |

Slots 22, 17 and 6 are the shared corners. The map was derived from a repeated color pattern, not from a one-slot-at-a-time test.

## Protocol

The protocol was decoded from Govee Desktop's DreamView traffic and confirmed against the strip. Firmware tested: Wi-Fi `1.06.24`, BLE `3.00.05`.

- **Transport:** JSON over UDP to the strip's port 4003. Status replies arrive on local port 4002. Color and mode commands use `{"msg":{"cmd":"razer","data":{"pt":"<base64>"}}}`.
- **Mode:** `B1 01` (`bb0001b1010a`) enables streaming and `B1 00` (`bb0001b1000b`) disables it. `B4` frames alone do nothing until streaming is enabled.
- **Colors:** `BB 00 86 B4 00 21` followed by 33 records of `R G B flag` and a checksum. The XOR of the whole frame is zero. The flag is `02` for records 6, 17 and 22 and `01` otherwise; its meaning is unknown, so it is preserved.
- **Status:** `{"msg":{"cmd":"devStatus","data":{}}}` returns `onOff` and the color temperature. The strip drops some status replies while it streams.

The community [Govee LAN protocol notes](https://github.com/damient/govee-toolkit/blob/main/docs/protocol/lan.md) also document `B4`.

## Tuning

### Presets

```sh
govee-backlight-preset balanced        # write a preset and restart the service
govee-backlight-preset show            # mark the active preset
govee-backlight-preset --cycle 15      # rotate presets every 15 s; Ctrl-C stops
```

| Preset | Brightness | Saturation | Gamma | Appearance |
| --- | --- | --- | --- | --- |
| `previous` | 0.85 | 1.08 | 1.00 | Bright; mixed content reads as white. |
| `balanced` | 0.65 | 1.30 | 1.20 | Default. Dimmer, deeper hues. |
| `deep` | 0.55 | 1.45 | 1.35 | Darkest, strongest color; for a dim room. |

A preset changes only brightness, saturation and gamma. A restart drops the stream for a few seconds.

### Profile

Copy `examples/profile.example.toml` to `~/.config/govee-backlight/profile.toml`, edit it, and restart the service. Each setting lists its range.

- For lower game overhead, set `fps = 16`.
- For faster response, set `smoothing_ms = 50`. Rates above 24/s caused visible blinks on one H6609.
- If dark content looks wrong, set `black_bars = false`.
- If a cut to black looks late, lower `black_hold_ms`.
- Keep the edge offsets at zero unless the strip is mounted differently.

## Firewall

The strip answers status queries on UDP 4002. With firewalld, allow only the strip's address. Do not open the port zone-wide.

```sh
rule='rule family="ipv4" source address="<strip-ipv4>/32" port port="4002" protocol="udp" accept'
sudo firewall-cmd --permanent --zone=public --add-rich-rule="$rule"
sudo firewall-cmd --zone=public --add-rich-rule="$rule"
```

To roll back, run the same commands with `--remove-rich-rule`.

## Development

Run these from the repository root:

```sh
PYTHONPATH=src python3 -m unittest discover -s tests          # unit tests
PYTHONPATH=src python3 -m govee_backlight.backlight --test-source   # synthetic video, no screen or network
PYTHONPATH=src python3 tools/benchmark.py                      # offline pipeline timing
PYTHONPATH=src python3 -m govee_backlight.backlight --dry-run --seconds 4   # real capture, no UDP
```

### Live checks

- **Layout:** start the service, open `test-pages/calibrate.html` fullscreen on the synced monitor, and press `1` red, `2` blue, `3` left red/right blue, `4` top green/bottom magenta, `5` black.
- **Color:** open `test-pages/tune.html` fullscreen and switch scenes with `1`–`7`. Compare presets on the same scene.
- **Slots:** stop the service, then run `PYTHONPATH=src python3 tools/slot_pattern.py --strip <strip-ipv4>`. Add `--slot N` to light one slot or `--hold` to keep the pattern.
- **Reconnect:** turn the strip off, wait until the journal reports waiting, then turn it on. Colors return without a picker or restart.

Check the journal with `journalctl --user -u govee-backlight.service -b -n 20`. Each capture release names its cause, and the `Capture closed:` line counts held near-black frames.

## Uninstall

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
