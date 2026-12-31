"""Temporary lighting comparison on the H6609 and ASRock desktop. No screen capture."""

import argparse
import fcntl
import math
import os
import select
import signal
import socket
import subprocess
import sys
import termios
import time
import tty
from contextlib import ExitStack

from .backlight import OFFLINE_MAX_REPLIES, STATE_DIR, Strip, private_ip

BLACK = (0, 0, 0)
WARM = (154, 103, 63)
# Name, wall, PC. Compare white and warm without changing the wall or peak PC channel.
SCENES = {
    '1': ('Work · white PC', WARM, (255, 255, 255)),
    '2': ('Work · warm PC', WARM, (255, 171, 104)),
    '3': ('Portal 2 · test chamber', (91, 112, 124), (6, 8, 10)),
    '4': ('Cyberpunk · rainy neon', (19, 8, 68), (7, 0, 4)),
    '5': ('Among Us · emergency (three slow red pulses)', (172, 5, 0), (86, 1, 0)),
    '0': ('Blackout', BLACK, BLACK),
}
DEVICES = ('ASRock Radeon RX 9070 XT Steel Legend', 'ASRock X870 Pro RS')
PORT = 16742
FPS = 24


def mix(a, b, weight):
    return tuple(round(x + weight * (y - x)) for x, y in zip(a, b))


def scene(key, elapsed):
    _, wall, pc = SCENES[key]
    if key == '4':
        # A long crossfade, not a delayed reaction to every passing sign.
        t = (1 - math.cos(elapsed * math.tau / 16)) / 2
        wall = mix(wall, (84, 5, 42), t)
        pc = mix(pc, (0, 3, 8), t)
    if key == '5':
        t = math.sin(math.pi * min(elapsed, 6) / 2) ** 2
        wall, pc = mix(BLACK, wall, t), mix(BLACK, pc, t)
    return wall, pc


class Preview:
    def __init__(self):
        self.key = '1'
        self.previous = '1'
        self.since = 0
        self.power = None
        self.off = 0
        self.last_pc = None
        self.last_write = -1

    def select(self, key, now):
        if self.key != '5':
            self.previous = self.key
        self.key, self.since = key, now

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
        if self.key == '5' and now - self.since >= 6:
            self.select(self.previous, now)
        wall, pc = scene(self.key, now - self.since)
        if self.power:
            strip.send([wall] * 33)
        else:
            pc = BLACK
        # Keep streaming to the strip, but cap changing SDK writes at 8 Hz.
        if pc != self.last_pc and (pc == BLACK or now - self.last_write >= 1 / 8):
            write_pc(pc)
            self.last_write, self.last_pc = now, pc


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

    targets = discover_desktop(stack)
    for device in targets:
        device.set_mode('Direct')

    def write_pc(rgb):
        for device in targets:
            device.set_color(RGBColor(*rgb), fast=True)

    return write_pc


def pause_service(stack, unit):
    command = ['systemctl', '--user']
    state = subprocess.check_output([*command, 'show', '-p', 'ActiveState', '--value', unit], text=True).strip()
    if state in ('active', 'activating', 'reloading'):
        stack.callback(subprocess.run, [*command, 'start', unit], check=True)
        subprocess.run([*command, 'stop', unit], check=True)


def run(stack):
    STATE_DIR.mkdir(exist_ok=True, parents=True, mode=0o700)
    lock = stack.enter_context((STATE_DIR / 'preview.lock').open('a'))
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if subprocess.run(['pgrep', '-x', 'openrgb'], check=False, stdout=subprocess.DEVNULL).returncode != 1:
        raise RuntimeError('Close OpenRGB before starting this preview.')
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(('127.0.0.1', PORT))
    print('Connecting to OpenRGB and the strip…', flush=True)
    pause_service(stack, 'govee-backlight.service')
    pause_service(stack, 'openrgb-resume-watch.service')
    stack.callback(subprocess.run, ['openrgb', '--noautoconnect', '--profile', 'TrueWhite'],
                   stdout=subprocess.DEVNULL, check=True, timeout=60)
    write_pc = desktop(stack)
    host = os.getenv('GOVEE_STRIP_IP')
    strip = Strip(private_ip(host) if host else None, os.getenv('GOVEE_STRIP_DEVICE'))
    stack.callback(strip.close)
    for key, (name, _, _) in SCENES.items():
        print(f'  {key}  {name}')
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
        if select.select([fd], [], [], max(0, now + 1 / FPS - time.monotonic()))[0]:
            key = os.read(fd, 1).decode('ascii', 'ignore').lower()
            if key in ('', 'q', '\x04'):
                return
            if key in SCENES:
                preview.select(key, time.monotonic())


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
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
