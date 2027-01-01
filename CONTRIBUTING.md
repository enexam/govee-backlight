# Contributing

## Layout

| Path | Contents |
| --- | --- |
| `src/govee_backlight/` | The application: `backlight.py` (capture, portal, strip protocol), `processing.py` (sampling and filters), `preset.py` (color presets), `controller.py` (room controller), `games.py` (game detection), `ambience.py` (room color from a game picture), `pc.py` (OpenRGB output), `lighting.py` (shared scenes and locks), `preview.py` and `timing.py` (manual lighting tests). |
| `tests/` | Unit tests. They need no screen, strip or desktop libraries. |
| `tools/` | `benchmark.py` (offline pipeline benchmark) and `slot_pattern.py` (strip slot diagnostic). |
| `test-pages/` | Fullscreen pages for live checks: `calibrate.html` (layout) and `tune.html` (color). |
| `packaging/` | systemd user units and KDE desktop entries. |
| `examples/profile.example.toml` | Processing profile with every setting and its range. |
| `scripts/` | `install.sh`, `room-service` (room controller at login), and the `govee-backlight-preset`, `govee-room` and `lighting-preview` launchers. |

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

Use short, imperative commit subjects that describe the change. Do not commit LAN addresses, MAC addresses, or personal notes.
