"""H6609 slot check; no screen sharing. Stop other controllers first."""

import argparse
import os
import time
from contextlib import ExitStack

from govee_backlight.backlight import Run, Strip, initialize_gstreamer, private_ip


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--strip', type=private_ip, default=os.environ.get('GOVEE_STRIP_IP'),
                        help='strip IPv4 address (default: $GOVEE_STRIP_IP)')
    duration = parser.add_mutually_exclusive_group()
    duration.add_argument('--seconds', type=int, default=15)
    duration.add_argument('--hold', action='store_true', help='hold the pattern until explicitly stopped')
    parser.add_argument('--slot', type=int, help='show only this 1-based slot in green')
    args = parser.parse_args()
    if args.strip is None:
        parser.error('set the strip address with --strip or GOVEE_STRIP_IP')
    if not 1 <= args.seconds <= 30:
        parser.error('--seconds must be 1–30')
    if args.slot is not None and not 1 <= args.slot <= 33:
        parser.error('--slot must be 1–33')
    green, blue, red = (0, 160, 0), (0, 0, 160), (160, 0, 0)
    if args.slot is None:
        colors = (green, blue, red) * 11
    else:
        colors = [(0, 0, 0)] * 33
        colors[args.slot - 1] = green
    initialize_gstreamer()
    with ExitStack() as cleanup:
        run = Run()
        cleanup.callback(run.close)
        strip = Strip(args.strip)
        cleanup.callback(strip.close)
        strip.check(run)
        if run.stopped:
            return
        strip.enable()
        time.sleep(.2)
        label = 'green, blue, red repeated' if args.slot is None else f'slot {args.slot}'
        duration_label = 'until stopped' if args.hold else f'for {args.seconds}s'
        print(f'Showing {label} {duration_label}.')
        deadline = None if args.hold else time.monotonic() + args.seconds
        while not run.stopped:
            left = .25 if deadline is None else deadline - time.monotonic()
            if left <= 0:
                break
            strip.send(colors)
            time.sleep(min(.25, left))
            run.dispatch()


if __name__ == '__main__':
    main()
