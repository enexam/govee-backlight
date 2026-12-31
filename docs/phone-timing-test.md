# Record the lighting timing test

On the KDE desktop, open a terminal in `repo/`. Turn on the strip and close OpenRGB.

1. Fix the phone so the screen’s right-side rectangle, wall halo, GPU logo, and case fans are all visible. Avoid screen spill on the wall sample. Set 120 or 240 fps and lock focus and exposure.
2. Run the direct pass:

   ```sh
   (umask 077; ./scripts/lighting-preview --timing direct | tee ~/govee-direct.log)
   ```

   Select **Enter fullscreen**, start filming, then click **Start timing pass (25 s)**. Film until the window closes. The screen and all three lights should cycle on and off four times.
3. Run the capture pass without moving the phone or changing its settings:

   ```sh
   (umask 077; ./scripts/lighting-preview --timing capture | tee ~/govee-capture.log)
   ```

   Choose the test monitor in KDE and repeat the recording. Only the screen and wall halo should cycle.

Press **Esc** to stop and restore lighting. Keep both original clips and logs private. If a pass stops early, save the terminal error.
