"""Temporary lighting comparison on the H6609 and ASRock desktop."""

import argparse
import fcntl
import os
import select
import signal
import socket
import subprocess
import sys
import termios
import time
import tty
from collections import deque
from contextlib import ExitStack
from pathlib import Path

from .backlight import OFFLINE_MAX_REPLIES, STATE_DIR, Strip, private_ip

BLACK = (0, 0, 0)
WARM = (154, 103, 63)
# Name, wall, PC. Compare white and warm without changing the wall or peak PC channel.
SCENES = {
    '1': ('Work · white PC', WARM, (255, 255, 255)),
    '2': ('Work · warm PC', WARM, (255, 171, 104)),
    '3': ('Portal 2 · test chamber', (91, 112, 124), (6, 8, 10)),
    '4': ('Cyberpunk · steady violet neon', (78, 6, 104), (12, 1, 16)),
    '5': ('Among Us · emergency (three red blinks)', (172, 0, 0), (86, 0, 0)),
    '0': ('Blackout', BLACK, BLACK),
}
GPU = 'ASRock Radeon RX 9070 XT Steel Legend'
BOARD = 'ASRock X870 Pro RS'
DEVICES = (GPU, BOARD)
ALARM_BLINKS = 3
BLINK_SECONDS = 1.0
PORT = 16742
FPS = 24
# Median lag of the strip behind each output, from 12 blink edges filmed at 240 fps.
DELAYS_MS = {GPU: 302, BOARD: 273}


def scene(key, elapsed):
    if key == '5' and elapsed % BLINK_SECONDS >= BLINK_SECONDS / 2:
        return BLACK, BLACK
    return SCENES[key][1:]


def direct_color(name, rgb):
    # On this X870 setup a Direct-mode red write lit the fans and PCB green.
    # Compensate only at the motherboard output, not in the shared scene.
    r, g, b = rgb
    return (g, r, b) if name == BOARD else rgb


def delay_text(delays_ms):
    return f'GPU {delays_ms[GPU]} ms, fans {delays_ms[BOARD]} ms'


class Preview:
    def __init__(self, delays_ms=DELAYS_MS):
        self.delays_ms = dict(delays_ms)
        self.alarm_delays: dict[str, float] = dict.fromkeys(DEVICES, 0)
        self.pending: dict[str, deque] = {name: deque() for name in DEVICES}
        self.key = '1'
        self.previous = '1'
        self.since = 0
        self.power = None
        self.off = 0
        self.last_pc: dict[str, tuple | None] = dict.fromkeys(DEVICES)

    def adjust_delay(self, key):
        step = -25 if key == '-' else 25
        # Shift both outputs together, and keep the calibrated gap between them.
        if all(0 <= delay + step <= 750 for delay in self.delays_ms.values()):
            self.delays_ms = {name: delay + step for name, delay in self.delays_ms.items()}

    def clear_pending(self):
        for queue in self.pending.values():
            queue.clear()

    def select(self, key, now):
        self.clear_pending()
        self.alarm_delays = {name: ms / 1000 if key == '5' else 0 for name, ms in self.delays_ms.items()}
        if self.key != '5':
            self.previous = self.key
        self.key, self.since = key, now

    def flush_pc(self, write_pc, now):
        for name, queue in self.pending.items():
            while queue and queue[0][0] <= now:
                _, color = queue.popleft()
                if color != self.last_pc[name]:
                    write_pc(name, color)
                    self.last_pc[name] = color

    def tick(self, strip, write_pc, now):
        status = strip.poll(now)
        if status == 'on':
            self.off = 0
            if not self.power:
                strip.enable()
                self.power = True
        elif status == 'off':
            self.off += 1
            if self.off >= OFFLINE_MAX_REPLIES:
                self.power = False
        elif status == 'missed':
            self.off = 0  # Silence is not a switch press.
        if self.power is None:
            return
        alarm = self.key == '5'
        if alarm and now - self.since >= ALARM_BLINKS * BLINK_SECONDS:
            # The return to the original scene is also a timed edge.
            self.key = self.previous
        wall, pc = scene(self.key, now - self.since)
        if self.power:
            strip.send([wall] * 33)
        else:
            self.clear_pending()
            pc = BLACK
        for name, queue in self.pending.items():
            requested = queue[-1][1] if queue else self.last_pc[name]
            if pc != requested:
                delay = self.alarm_delays[name] if alarm and self.power else 0
                queue.append((now + delay, pc))
        self.flush_pc(write_pc, now)

    def wait_for_key(self, fd, write_pc, next_frame):
        # Wake between 24 Hz strip frames, so PC delays are not rounded to a frame.
        while True:
            wake = min([next_frame, *(queue[0][0] for queue in self.pending.values() if queue)])
            if select.select([fd], [], [], max(0, wake - time.monotonic()))[0]:
                return True
            now = time.monotonic()
            if now >= next_frame:
                return False
            self.flush_pc(write_pc, now)


def stop_server(server):
    server.stdin.close()
    server.terminate()
    try:
        server.wait(timeout=4)
    except subprocess.TimeoutExpired:
        server.kill()
        server.wait()


def wait_for_devices(client, server, deadline):
    # The SDK accepts connections before the I2C and USB scans finish.
    while True:
        targets = [d for d in client.devices if d.name in DEVICES]
        if sorted(d.name for d in targets) == sorted(DEVICES):
            return targets
        if server.poll() is not None:
            raise RuntimeError('OpenRGB exited during device detection.')
        if time.monotonic() >= deadline:
            found = ', '.join(d.name for d in client.devices) or 'no devices'
            raise RuntimeError(f'OpenRGB did not detect both ASRock controllers within 30 seconds. Found: {found}.')
        time.sleep(.25)
        client.update()


def discover_desktop(stack):
    from openrgb import OpenRGBClient

    # Keep a time limit even if the terminal or preview process disappears.
    server = subprocess.Popen(
        ['timeout', '--kill-after=2s', '12m', 'openrgb', '--noautoconnect', '--server',
         '--server-host', '127.0.0.1', '--server-port', str(PORT)],
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, start_new_session=True,
    )
    stack.callback(stop_server, server)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise RuntimeError('OpenRGB exited during startup.')
        try:
            # Protocol 3 skips plugin queries unsupported by some headless servers.
            client = OpenRGBClient(port=PORT, name='Lighting preview', protocol_version=3)
        except ConnectionRefusedError:
            time.sleep(.25)
            continue
        stack.callback(client.disconnect)
        break
    else:
        raise RuntimeError('OpenRGB did not start within 30 seconds.')
    targets = wait_for_devices(client, server, deadline)
    for device in targets:
        if not device.leds or not any(m.name == 'Direct' and m.color_mode.name == 'PER_LED' for m in device.modes):
            raise RuntimeError(f'{device.name} needs LEDs and Direct mode.')
    return targets


def desktop(stack):
    from openrgb.utils import RGBColor

    targets = {device.name: device for device in discover_desktop(stack)}
    for device in targets.values():
        device.set_mode('Direct')

    def write_pc(name, rgb):
        targets[name].set_color(RGBColor(*direct_color(name, rgb)), fast=True)

    return write_pc


def pause_service(stack, unit):
    command = ['systemctl', '--user']
    state = subprocess.check_output([*command, 'show', '-p', 'ActiveState', '--value', unit], text=True).strip()
    if state in ('active', 'activating', 'reloading'):
        stack.callback(subprocess.run, [*command, 'start', unit], check=True)
        subprocess.run([*command, 'stop', unit], check=True)


def acquire_preview_lock(stack):
    STATE_DIR.mkdir(exist_ok=True, parents=True, mode=0o700)
    lock = stack.enter_context((STATE_DIR / 'preview.lock').open('a'))
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def prepare_pc(stack):
    if subprocess.run(['pgrep', '-x', 'openrgb'], check=False, stdout=subprocess.DEVNULL).returncode != 1:
        raise RuntimeError('Close OpenRGB before starting this preview.')
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(('127.0.0.1', PORT))
    print('Connecting to OpenRGB and the strip…', flush=True)
    pause_service(stack, 'openrgb-resume-watch.service')
    stack.callback(subprocess.run, ['openrgb', '--noautoconnect', '--profile', 'TrueWhite'],
                   stdout=subprocess.DEVNULL, check=True, timeout=60)


def open_strip(stack):
    host = os.getenv('GOVEE_STRIP_IP')
    strip = Strip(private_ip(host) if host else None, os.getenv('GOVEE_STRIP_DEVICE'))
    stack.callback(strip.close)
    return strip


def run(stack):
    acquire_preview_lock(stack)
    pause_service(stack, 'govee-backlight.service')
    prepare_pc(stack)
    write_pc = desktop(stack)
    strip = open_strip(stack)
    for key, (name, _, _) in SCENES.items():
        print(f'  {key}  {name}')
    print(f'  +/-  PC delay for next alarm: {delay_text(DELAYS_MS)} (+ if PC blinks first, - if wall blinks first)')
    print('  Q  Restore and quit (automatic after 10 minutes)')
    fd = sys.stdin.fileno()
    stack.callback(termios.tcsetattr, fd, termios.TCSANOW, termios.tcgetattr(fd))
    tty.setcbreak(fd)
    preview = Preview()
    started = time.monotonic()
    last = None
    while (now := time.monotonic()) - started < 600:
        preview.tick(strip, write_pc, now)
        if preview.power is None and now - started > 15:
            raise RuntimeError('No strip status reply. Check strip power and LAN connectivity.')
        label = SCENES[preview.key][0] if preview.power else 'Strip switch off · PC dark'
        if preview.power is None:
            label = 'Waiting for strip'
        if label != last:
            print('→', label, flush=True)
            last = label
        if preview.wait_for_key(fd, write_pc, now + 1 / FPS):
            key = os.read(fd, 1).decode('ascii', 'ignore').lower()
            if key in ('', 'q', '\x04'):
                return
            if key in ('+', '=', '-'):
                preview.adjust_delay(key)
                print(f'Next alarm: PC delay {delay_text(preview.delays_ms)} · Press 5 to test', flush=True)
            elif key in SCENES:
                preview.select(key, time.monotonic())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--timing', choices=('direct', 'capture', 'sample'),
                        help='record a timing pass, or run a display-only sample without touching lights')
    parser.add_argument('--config', type=Path, help='processing profile for the capture timing pass')
    args = parser.parse_args()
    if args.config is not None and args.timing != 'capture':
        parser.error('--config requires --timing capture')
    if args.timing:
        from .timing import run_timing

        try:
            run_timing(args.timing, args.config)
        except KeyboardInterrupt:
            sys.exit(130)
        except (ImportError, RuntimeError, OSError, subprocess.SubprocessError) as error:
            sys.exit(f'Lighting timing test: {error}')
        return
    if not sys.stdin.isatty():
        sys.exit('Run the preview in a terminal.')
    for sig in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(sig, signal.default_int_handler)
    try:
        with ExitStack() as stack:
            run(stack)
    except KeyboardInterrupt:
        pass
    except (RuntimeError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f'Lighting preview: {error}')


if __name__ == '__main__':
    main()
