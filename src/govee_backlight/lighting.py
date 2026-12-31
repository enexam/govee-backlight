"""Scenes and hardware facts shared by the room controller and the preview."""

import fcntl
import subprocess

from .backlight import STATE_DIR

CONTROLLER_UNIT = 'govee-room.service'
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


def stop_server(server):
    server.stdin.close()
    server.terminate()
    try:
        server.wait(timeout=4)
    except subprocess.TimeoutExpired:
        server.kill()
        server.wait()


def pause_service(stack, unit):
    command = ['systemctl', '--user']
    state = subprocess.check_output([*command, 'show', '-p', 'ActiveState', '--value', unit], text=True).strip()
    if state in ('active', 'activating', 'reloading'):
        stack.callback(subprocess.run, [*command, 'start', unit], check=True)
        subprocess.run([*command, 'stop', unit], check=True)


def restore_profile():
    subprocess.run(['openrgb', '--noautoconnect', '--profile', 'TrueWhite'],
                   stdout=subprocess.DEVNULL, check=True, timeout=60)


def acquire_lights_lock(stack):
    """Hold the only permission to write to the lights, or fail at once."""
    STATE_DIR.mkdir(exist_ok=True, parents=True, mode=0o700)
    lock = stack.enter_context((STATE_DIR / 'lights.lock').open('a'))
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as error:
        raise RuntimeError('Another program controls the lights. Stop the room controller or the preview.') from error
