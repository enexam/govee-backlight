# Configuration

Discovery selects an H6609 automatically. To pin an address, create `~/.config/govee-backlight/device.env` with `GOVEE_STRIP_IP=<private-ipv4>`. Set its mode to `0600`. The installer preserves this file and creates it with mode `0600` if `GOVEE_STRIP_IP` is supplied on first install. `--strip` overrides `GOVEE_STRIP_IP` and discovery. To pin discovery to a device ID, set `GOVEE_STRIP_DEVICE` in that file or pass `--device`. The last discovered device and address are stored in `~/.local/state/govee-backlight/strip.json` as a fallback.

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

### Profile settings

| Setting | Range | Default |
| --- | --- | --- |
| fps | 10–60 | 24 |
| brightness | 0.05–1 | 0.65 |
| saturation | 0–2 | 1.30 |
| gamma | 0.5–2 | 1.20 |
| smoothing_ms | 0–500 | 85 |
| black_hold_ms | 0–1000 | 150 |
| fast_delta | 1–255 | 48 |
| black_bars | boolean | true |
| limit_source_fps | boolean | true |
| left_y_offset, right_y_offset, top_x_offset, bottom_x_offset | -0.25–0.25 | 0 |

See the example profile for each setting's effect.
