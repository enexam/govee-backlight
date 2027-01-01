"""Switch the live colour preset, then restart the service so it applies.

Presets change only brightness, saturation and gamma. Every other setting in
the current profile is kept, so layout offsets and rates survive a switch.
"""

import argparse
import subprocess
import time
from pathlib import Path

from .lighting import CONTROLLER_UNIT
from .processing import Profile

CONFIG = Path.home() / '.config' / 'govee-backlight' / 'profile.toml'
UNIT = 'govee-backlight.service'
FIELDS = ('fps', 'brightness', 'saturation', 'gamma', 'smoothing_ms', 'black_hold_ms', 'fast_delta',
          'black_bars', 'limit_source_fps', 'left_y_offset', 'right_y_offset', 'top_x_offset',
          'bottom_x_offset')

PRESETS = {
    'previous': (0.85, 1.08, 1.00,
                 'Look before the dimmer defaults. Bright ambient, near-white for mixed content.'),
    'balanced': (0.65, 1.30, 1.20,
                 'Built-in default. Dimmer ambient, deeper hues, midtones below the LED wash-out range.'),
    'deep': (0.55, 1.45, 1.35,
             'Darkest ambient, strongest chroma. Best for a dim room.'),
}


def render(profile, name):
    """Full profile text for one preset, with every setting written out."""
    brightness, saturation, gamma, note = PRESETS[name]
    lines = [
        f'# Written by govee-backlight-preset: preset {name}. Re-run it to change the preset.',
        f'# {note}',
        '# brightness 0.05-1.0, saturation 0-2, gamma 0.5-2; the rest keep their values.',
    ]
    values = {field: getattr(profile, field) for field in FIELDS}
    values.update(brightness=brightness, saturation=saturation, gamma=gamma)
    for field in FIELDS:
        value = values[field]
        if type(value) is bool:
            text = 'true' if value else 'false'
        elif type(value) is int:
            text = str(value)
        else:
            text = f'{value:.2f}'
        lines.append(f'{field} = {text}')
    return '\n'.join(lines) + '\n'


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'.{path.name}.tmp')
    try:
        tmp.write_text(text)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def is_active(unit):
    return not subprocess.run(['systemctl', '--user', 'is-active', '--quiet', unit], check=False).returncode


def restart():
    # Starting the screen-only unit would stop the room controller, so restart whichever one owns the strip.
    unit = CONTROLLER_UNIT if is_active(CONTROLLER_UNIT) else UNIT
    subprocess.run(['systemctl', '--user', 'restart', unit], check=True)
    return is_active(unit)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('preset', nargs='?', choices=(*PRESETS, 'show'),
                        help='preset to write; omit it when using --cycle')
    parser.add_argument('--config', type=Path, default=CONFIG)
    parser.add_argument('--no-restart', action='store_true', help='write the profile only')
    parser.add_argument('--cycle', type=float, metavar='SECONDS',
                        help='show each preset for this long, in order, until interrupted')
    parser.add_argument('--rounds', type=int, default=0,
                        help='stop after this many full cycles; 0 cycles until interrupted')
    args = parser.parse_args(argv)
    if (args.preset is None) == (args.cycle is None):
        parser.error('give one preset, or --cycle SECONDS')
    if args.cycle is not None and not 3 <= args.cycle <= 600:
        parser.error('--cycle must be 3–600 seconds')
    if args.rounds and (args.cycle is None or args.rounds < 1):
        parser.error('--rounds needs --cycle and a positive count')
    return args


def apply(name, config):
    """Write one preset and restart the unit so it takes effect."""
    write(config, render(Profile.load(config), name))
    brightness, saturation, gamma, note = PRESETS[name]
    print(f'Preset {name}: brightness {brightness:.2f}, saturation {saturation:.2f}, '
          f'gamma {gamma:.2f}. {note}', flush=True)
    if not restart():
        print(f'{UNIT} is not active; start it to apply the preset.', flush=True)
        return False
    return True


def cycle(seconds, rounds, config):
    order = tuple(PRESETS)
    print(f'Cycling {" → ".join(order)} every {seconds:g} s. Ctrl-C keeps the last preset; '
          f'run govee-backlight-preset <name> to fix one.', flush=True)
    done = 0
    try:
        while not rounds or done < rounds:
            done += 1
            for name in order:
                print(f'[{done}]', end=' ', flush=True)
                if not apply(name, config):
                    return 1
                time.sleep(seconds)
    except KeyboardInterrupt:
        print('\nStopped cycling. The last written preset is still active.')
    return 0


def main(argv=None):
    args = parse_args(argv)
    if args.cycle is not None:
        return cycle(args.cycle, args.rounds, args.config)
    if args.preset == 'show':
        current = Profile.load(args.config)
        for name, (brightness, saturation, gamma, _note) in PRESETS.items():
            match = (current.brightness, current.saturation, current.gamma) == (brightness, saturation, gamma)
            print(f'{"*" if match else " "} {name:9s} brightness {brightness:.2f}  '
                  f'saturation {saturation:.2f}  gamma {gamma:.2f}')
        return 0
    if not args.no_restart:
        return 0 if apply(args.preset, args.config) else 1
    write(args.config, render(Profile.load(args.config), args.preset))
    brightness, saturation, gamma, note = PRESETS[args.preset]
    print(f'Preset {args.preset}: brightness {brightness:.2f}, saturation {saturation:.2f}, '
          f'gamma {gamma:.2f}. {note}')
    print(f'Wrote {args.config}. Restart {UNIT} to apply it.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
