# Lighting preview

`scripts/lighting-preview` compares manual scenes on the H6609, ASRock X870 Pro RS and RX 9070 XT Steel Legend. It uses `uv`, a temporary local OpenRGB SDK server and the existing strip transport. The manual preview captures no screen or audio. The strip stays in its current power state.

| Key | Comparison |
| --- | --- |
| 1 / 2 | Same warm wall, white PC versus matching warm PC |
| 3 / 4 | Cool test chamber versus steady violet neon, with the PC nearly dark |
| 5 | Three red blinks (0.5 s on, 0.5 s off), then the previous scene |
| + / - | Adjust the PC delay for the next alarm by 25 ms (0–750 ms) |
| 0 | Both outputs black |
| Q | End the preview and restore normal control |

The backlight visibly lags the PC during blinks. Start at the trial delay of 150 ms. Increase it if the PC blinks first. Decrease it if the wall blinks first. Press 5 to repeat. The delay resets on exit. Manual cuts and the physical switch bypass the delay.

Scenes cut directly. Use blinks instead of fades for alarms. The preview swaps red and green on the X870 motherboard output only. The owner confirmed matching colours after this correction.

Two consecutive off replies from the strip darken the PC. A missed reply does not count. Power on resumes the selection. The preview ends after ten minutes. It restores the TrueWhite profile and restarts only the services it paused. It does not install a service or change login settings.

## Target behaviour beyond the preview

One controller owns both outputs. Work uses a warm, steady wall and a visible white PC by default. Compare matching warmth before changing the PC default. All games need automatic scene-aware ambience, including games without a custom profile. Keep the PC mostly dark. Allow total darkness. Use the PC to reinforce the room lighting rather than display telemetry. Preserve the strip switch as the master switch.

Prioritize Among Us, Portal 2 and Cyberpunk 2077. Minecraft and Reentry can use environmental integrations. Defer KSP. Music from system audio has low priority.

## Phone timing test

Run from the existing checkout on the KDE desktop. The timing window uses system GTK 4 and PyGObject with Cairo. The direct pass also uses the existing preview’s OpenRGB and `uv` setup. Turn on the strip and close any OpenRGB window before the direct pass. Capture uses the normal GStreamer and PipeWire dependencies.

1. Fix the phone in one position. Frame the reference rectangle on the right half of the monitor, a wall halo area shielded from direct screen spill, the GPU logo, and the case fans. Keep those regions separate. Set 120 or 240 fps and lock focus and exposure. Check that the lit reference and the LEDs do not clip. Keep the same framing, monitor brightness, and camera settings for both passes.
2. In a terminal at the repository root, run the direct pass:

   ```sh
   (umask 077; ./scripts/lighting-preview --timing direct | tee "$HOME/govee-timing-direct.log")
   ```

3. Move the window to the test monitor and select **Enter fullscreen**. Start recording, then select **Start timing pass (25 s)**. The clip should show a four-second dark lead-in, four on/off pairs with 2.1–3.0 second holds, and a final dark hold. Film until the window closes. Press **Esc**, **Q**, or **Stop and restore** to cancel. A cancelled clip is not a complete pass.
4. Run the capture pass. Select the same **monitor** in the KDE chooser, then repeat step 3. Keep the phone fixed. The GPU and fans should stay steady. Only the monitor and wall halo should follow the steps.

   ```sh
   (umask 077; ./scripts/lighting-preview --timing capture | tee "$HOME/govee-timing-capture.log")
   ```

5. Keep the original clips and logs private. Note the original camera capture rate, not the slow-motion playback rate. Keep the two passes separate. Report the terminal error if a pass stops before event 8 rather than scoring the partial clip as complete.

The direct pass disables the trial delay. Its JSON log identifies the unscored baseline as event 0 and the measured edges as events 1–8. `scheduled` and `monotonic` are seconds on the same monotonic clock. The latter records the start of each display redraw request, strip write, GPU SDK call, or motherboard SDK call, not scanout or light emission. Strip keepalive packets are not additional events.

The capture pass uses the displayed field, not direct timing cues, to drive the strip through the normal monitor capture, 96 × 54 edge sampling, filters, and LAN stream. It reads the [normal profile](configuration.md#profile). The `capture_profile` log entry records all effective settings, including the source rate limit after any negotiation fallback. The capture log marks display requests only; use the phone frames to identify strip edges. No PC service is paused during capture. Both hardware passes release the strip stream and restart the backlight service if they paused it. The direct pass also reapplies TrueWhite and restores the OpenRGB resume watcher if it paused it.

To check the window and eight-edge sequence without touching lights, services, screen sharing, or the OpenRGB SDK, run `./scripts/lighting-preview --timing sample` and repeat step 3. This sample measures no hardware latency.
