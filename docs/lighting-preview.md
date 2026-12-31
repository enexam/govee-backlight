# Lighting preview

`scripts/lighting-preview` compares manual scenes on the H6609, ASRock X870 Pro RS and RX 9070 XT Steel Legend. It uses `uv`, a temporary local OpenRGB SDK server and the existing strip transport. It captures no screen or audio. The strip stays in its current power state.

| Key | Comparison |
| --- | --- |
| 1 / 2 | Same warm wall, white PC versus matching warm PC |
| 3 / 4 | Cool test chamber versus slowly changing neon, with the PC nearly dark |
| 5 | Three slow red emergency pulses, then the previous scene |
| 0 | Both outputs black |
| Q | End the preview and restore normal control |

Two consecutive off replies from the strip darken the PC. A missed reply does not count. Power on resumes the selection. The preview ends after ten minutes. It restores the TrueWhite profile and restarts only the services it paused. It does not install a service or change login settings.

## Target behaviour beyond the preview

One controller owns both outputs. Work uses a warm, steady wall and a visible white PC by default. Compare matching warmth before changing the PC default. All games need automatic scene-aware ambience, including games without a custom profile. Keep the PC mostly dark. Allow total darkness. Use the PC to reinforce the room lighting rather than display telemetry. Preserve the strip switch as the master switch.

Prioritize Among Us, Portal 2 and Cyberpunk 2077. Minecraft and Reentry can use environmental integrations. Defer KSP. Music from system audio has low priority.
