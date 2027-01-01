# Room controller

`govee-room` runs one process that controls the H6609 strip, the RX 9070 XT Steel Legend and the X870 Pro RS. The strip uses the LAN transport. The PC uses a private OpenRGB server on `127.0.0.1:16742`.

## Commands

| Command | Wall | PC |
| --- | --- | --- |
| `auto` | Clear the manual choice: game ambience during a game, otherwise `warm` | |
| `work` / `warm` | Steady warm light | White / matching warm |
| `screen` | Match the approved monitor | White |
| `portal` / `neon` | Preview scenes 3 and 4 | Nearly dark |
| `blackout` | Black | Black |
| `alarm` | Three red blinks, then the previous light | The same blinks, delayed to match the strip |
| `status` | Show the light, the strip, the PC and screen matching | |

A manual choice stays until the next command or restart. A choice made during a game also ends with that game. The commands use the session D-Bus name `io.github.enexam.GoveeRoom`, so KDE shortcuts can run them.

## Behaviour

- **Strip switch:** two consecutive off replies darken the PC. A missed reply changes nothing. Power on restores the selected light. A reconnect keeps the last known switch position.
- **Strip unavailable:** if the strip never answers, the PC takes the selected light after 15 seconds. The controller searches for the strip until it answers.
- **PC unavailable:** the strip continues at its normal rate. The controller reconnects to OpenRGB after 5, 15, then every 60 seconds. If one PC device is missing after 30 seconds, the other one still works.
- **Timing:** PC writes run on their own thread. Alarms delay the GPU by 302 ms and the motherboard by 273 ms. All other changes are immediate.
- **Games:** see [game ambience](#game-ambience).
- **Screen capture:** capture uses only the saved monitor grant and starts only when the strip is on. While the screen is locked, the wall shows the default light. If you stop sharing in KDE, capture stays closed until you select `screen` or `auto`. A grant that KDE does not restore, or three failed starts, have the same effect.
- **Sleep:** after resume, the controller reconnects to the strip and starts a new OpenRGB server, because the GPU loses its colors during sleep.
- **Exit:** the controller releases the strip, stops OpenRGB, applies the TrueWhite profile and restarts any service it paused.
- **One writer:** the controller and the [preview](lighting-preview.md) share a lock. The controller refuses to start while the preview runs. The preview pauses the installed controller and restarts it. If another OpenRGB is open, the controller leaves the PC lights alone until it closes.

## Game ambience

The controller recognizes games without a list of titles. A window is a game when both conditions are true:

- It is the active window and it is full screen, or it is borderless and covers the monitor. A windowed or maximized program is not a game.
- Its process has the game variable of Steam, Heroic or Lutris, or it was started from a desktop entry in the `Game` category, directly or by the launcher of that entry. Launchers and browsers never count.

A small KWin script reports the process ID of the active window and whether the window fills the monitor. It does not read window titles. The controller loads the script at startup and removes it on exit.

The lights use one to three colors of the scene. Their brightness follows the scene, down to black.

- **Scene changes:** the controller checks 5 pictures per second. It changes the color after about 2 seconds of movement in a steady new scene, or about 8 seconds of movement through changing scenes. Time without movement does not count. The lights fade to the new color in 1.5 seconds, also when a game starts or ends. Commands, blinks and the strip switch act at once.
- **Colors:** the colors that cover the most of the picture win, and vivid colors count more. A scene with one color gives one color. The outer border and white or pale highlights do not count, because they are mostly HUD elements and lamps.
- **Wall:** each color takes the side of the wall where it is in the picture, left to right or top to bottom, with a blend between them. It stays there until the scene changes, also when the camera turns.
- **PC:** it shows the second color, or the only one.
- **Menus and maps:** a still picture does not replace the remembered scene. An animated menu can replace it.
- **Darkness:** a dark scene turns both outputs black, even if it contains a white lamp. A fully black screen does so after 6 seconds, so short loading screens keep the scene.
- **Start:** the work light stays until the first scene is known.
- **Focus:** two seconds after you leave the game window, the work light returns. The scene comes back as soon as you return to the game.
- **Exit:** the work light returns about two seconds after the game leaves.

The monitor is captured at 5 frames per second while the game runs, also when it is in the background. Capture stops during a manual choice other than `screen`. The detection assumes that the game runs on the approved monitor.

## Try it from the checkout

```sh
scripts/govee-room run       # keeps running in this terminal; Ctrl-C restores normal lighting
scripts/govee-room blackout  # from a second terminal
```

The messages of the last run stay in `~/.local/state/govee-backlight/trial.log`. This needs `uv`. It runs as the temporary user service `govee-room-trial.service`, because KDE ties the monitor grant to the calling app and would not accept it from a terminal. It pauses `govee-backlight.service` and `openrgb-resume-watch.service` if they are active, and restarts them on exit.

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
