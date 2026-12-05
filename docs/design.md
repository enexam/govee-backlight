# Design

```mermaid
flowchart LR
    A[KDE ScreenCast portal] --> B[PipeWire newest frame]
    B --> C[96 x 54 downscale]
    C --> D[Sampling and filters]
    D --> E[33 colors over UDP]
```

```mermaid
stateDiagram-v2
    [*] --> Waiting
    Waiting --> Streaming: discover and power on
    Streaming --> Paused: power off replies
    Paused --> Streaming: power on
    Streaming --> Reconnect: send error or 5 minute silence
    Reconnect --> Waiting: discover or cached address
```

- **Pipeline:** portal → PipeWire → newest-frame queue → GStreamer downscale to 96×54 → 33 strip colors. Each color is the mean of a 5×5 patch at its LED group. The app stores no frames and sends sampled RGB values only to the configured strip.
- **Streaming:** colors stream continuously at the profile rate (24/s by default), whether or not the screen changes. A sparse stream makes the strip blink.
- **Strip state:** the service polls the strip every two seconds and opens capture only after the strip reports power on. Two consecutive power-off replies pause colors. Missed status replies are logged. Five minutes without a reply releases the stream for rediscovery. A failed color send closes capture and reconnects. The app never powers on the strip.
- **Filters:** small changes are smoothed (85 ms); large changes bypass smoothing. An isolated near-black frame is held for up to 150 ms; sustained black passes through. Stable symmetric black bars are ignored.
- **Failures:** the unit restarts after 15 s if the process exits unexpectedly.

A DHCP change during streaming is detected after five minutes without a status reply, or on a send error. Reserve the strip address on the router to avoid this wait. Discovery runs only before streaming or while reconnecting. The application stores no frames. The portal grant is stored in `~/.local/state/govee-backlight/portal-token` with mode `0600`. The discovery cache is private user state.
