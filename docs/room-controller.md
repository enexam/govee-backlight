# Room controller

`govee-room` runs one process that controls the H6609 strip, the RX 9070 XT Steel Legend and the X870 Pro RS. The strip uses the LAN transport. The PC uses a private OpenRGB server on `127.0.0.1:16742`.

## Commands

| Command | Wall | PC |
| --- | --- | --- |
| `auto` | Clear the manual choice and return to the default light, `warm` | |
| `work` / `warm` | Steady warm light | White / matching warm |
| `screen` | Match the approved monitor | White |
| `portal` / `neon` | Preview scenes 3 and 4 | Nearly dark |
| `blackout` | Black | Black |
| `alarm` | Three red blinks, then the previous light | The same blinks, delayed to match the strip |
| `status` | Show the light, the strip, the PC and screen matching | |

A manual choice stays until the next command or restart. The commands use the session D-Bus name `io.github.enexam.GoveeRoom`, so KDE shortcuts can run them.

## Behaviour

- **Strip switch:** two consecutive off replies darken the PC. A missed reply changes nothing. Power on restores the selected light. A reconnect keeps the last known switch position.
- **Strip unavailable:** if the strip never answers, the PC takes the selected light after 15 seconds. The controller searches for the strip until it answers.
- **PC unavailable:** the strip continues at its normal rate. The controller reconnects to OpenRGB after 5, 15, then every 60 seconds. If one PC device is missing after 30 seconds, the other one still works.
- **Timing:** PC writes run on their own thread. Alarms delay the GPU by 302 ms and the motherboard by 273 ms. All other changes are immediate.
- **Screen matching:** capture uses only the saved monitor grant and starts only when the strip is on. While the screen is locked, the wall shows the default light. If you stop sharing in KDE, capture stays closed until you select `screen` or `auto`. A grant that KDE does not restore, or three failed starts, have the same effect.
- **Sleep:** after resume, the controller reconnects to the strip and starts a new OpenRGB server, because the GPU loses its colors during sleep.
- **Exit:** the controller releases the strip, stops OpenRGB, applies the TrueWhite profile and restarts any service it paused.
- **One writer:** the controller and the [preview](lighting-preview.md) share a lock. The controller refuses to start while the preview runs. The preview pauses the installed controller and restarts it. If another OpenRGB is open, the controller leaves the PC lights alone until it closes.

## Try it from the checkout

```sh
scripts/govee-room run       # keeps running in this terminal; Ctrl-C restores normal lighting
scripts/govee-room blackout  # from a second terminal
```

This needs `uv`. It runs as the temporary user service `govee-room-trial.service`, because KDE ties the monitor grant to the calling app and would not accept it from a terminal. It pauses `govee-backlight.service` and `openrgb-resume-watch.service` if they are active, and restarts them on exit.

## Start it at login

```sh
systemctl --user stop govee-backlight.service
sh scripts/install.sh
scripts/room-service enable
```

`enable` records the current services, then replaces the screen-only service and the OpenRGB resume watcher with `govee-room.service`. `openrgb-profile.service` stays enabled and sets the PC lights before the controller starts. If the controller does not start, the script restores the recorded state.

```sh
scripts/room-service disable
```

`disable` restores the recorded services and login settings. If you stopped **Govee Backlight** before the install, open it again from the launcher. Run it before an update or uninstall. While the controller is enabled, do not open **Govee Backlight** from the launcher: it starts the screen-only service, which stops the controller.
