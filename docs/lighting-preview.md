# Lighting preview

`scripts/lighting-preview` compares manual scenes on the H6609, ASRock X870 Pro RS and RX 9070 XT Steel Legend. It uses `uv`, a temporary local OpenRGB SDK server and the existing strip transport. The manual preview captures no screen or audio. The strip stays in its current power state.

| Key | Comparison |
| --- | --- |
| 1 / 2 | Same warm wall, white PC versus matching warm PC |
| 3 / 4 | Cool test chamber versus steady violet neon, with the PC nearly dark |
| 5 | Three red blinks (0.5 s on, 0.5 s off), then the previous scene |
| D / B | Dim or brighten the wall for keys 1 and 2 in 10% steps (10–160%). The terminal shows the level and RGB value |
| + / - | Shift both PC delays for the next alarm by 25 ms (0–750 ms) |
| 0 | Both outputs black |
| Q | End the preview and restore normal control |

The strip lags the PC, so blinks delay the GPU by 302 ms and the motherboard lights by 273 ms. These are medians from 12 blink edges filmed at 240 fps. The strip delay varies, so single blinks can still miss by tens of milliseconds. `+`, `-`, `D` and `B` reset on exit. Manual cuts and the physical switch bypass the delay.

Scenes cut directly. Use blinks instead of fades for alarms. The preview swaps red and green on the X870 motherboard output only. The owner confirmed matching colours after this correction.

Two consecutive off replies from the strip darken the PC. A missed reply does not count. Power on resumes the selection. The preview ends after ten minutes. It restores the TrueWhite profile and restarts only the services it paused. It does not install a service or change login settings.

## Target behaviour beyond the preview

The [room controller](room-controller.md) owns both outputs. Work uses a warm, steady wall and a visible white PC by default. Compare matching warmth before changing the PC default. All games need automatic scene-aware ambience, including games without a custom profile. Keep the PC mostly dark. Allow total darkness. Use the PC to reinforce the room lighting rather than display telemetry. Preserve the strip switch as the master switch.

Prioritize Among Us, Portal 2 and Cyberpunk 2077. Minecraft and Reentry can use environmental integrations. Defer KSP. Music from system audio has low priority.

## Phone timing test

[Record the two passes](phone-timing-test.md).

### Dispatch and capture details

The timing window uses system GTK 4 and PyGObject with Cairo. The direct pass uses the manual preview’s OpenRGB and `uv` setup. The capture pass uses the normal GStreamer and PipeWire dependencies.

The direct pass disables the trial delay. Its JSON log identifies the unscored baseline as event 0 and the measured edges as events 1–8. `scheduled` and `monotonic` are seconds on the same monotonic clock. `monotonic` records the start of each display redraw request, strip write, GPU SDK call, or motherboard SDK call, not scanout or light emission. Strip keepalive packets are not additional events.

The capture pass uses the displayed field, not direct timing cues, to drive the strip through the normal monitor capture, 96 × 54 edge sampling, filters, and LAN stream. It reads the [normal profile](configuration.md#profile). The `capture_profile` log entry records all effective settings, including the source rate limit after any negotiation fallback. The capture log marks display requests only; use the phone frames to identify strip edges. No PC service is paused during capture. Both hardware passes release the strip stream and restart the backlight service if they paused it. The direct pass also reapplies TrueWhite and restores the OpenRGB resume watcher if it paused it.

`./scripts/lighting-preview --timing sample` runs the same display steps without touching lights, services, or screen sharing.
