"""OpenRGB output for the GPU and motherboard, on its own thread and clock."""

import socket
import subprocess
import threading
import time
from collections import deque
from typing import Any

from .lighting import DEVICES, PORT, direct_color, stop_server

DETECT_SECONDS = 30
SETTLE_SECONDS = 3
REFRESH_SECONDS = 30
RETRY_SECONDS = (5, 15, 60)
# The GPU i2c adapter needs a moment after resume before writes work.
RESUME_SECONDS = 5


class DelayedOutputs:
    """Requested colors per device, released when their delay has passed."""

    def __init__(self):
        self.pending: dict[str, deque] = {name: deque() for name in DEVICES}
        self.current = {}

    def request(self, name, color, due):
        queue = self.pending[name]
        if color != (queue[-1][1] if queue else self.current.get(name)):
            queue.append((due, color))

    def clear(self):
        for queue in self.pending.values():
            queue.clear()

    def release(self, now):
        for name, queue in self.pending.items():
            while queue and queue[0][0] <= now:
                self.current[name] = queue.popleft()[1]

    def next_due(self):
        return min((queue[0][0] for queue in self.pending.values() if queue), default=None)


class OpenRgbSession:
    """One private OpenRGB server and its SDK client."""

    def __init__(self, stopping):
        from openrgb import OpenRGBClient

        self.server: Any = None
        self.client: Any = None
        self.stopping = stopping
        self.devices = {}
        if subprocess.run(['pgrep', '-x', 'openrgb'], check=False, stdout=subprocess.DEVNULL).returncode != 1:
            raise RuntimeError('another OpenRGB is running')
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind(('127.0.0.1', PORT))
        # The kernel ends the server if this process dies without cleaning up.
        self.server = subprocess.Popen(
            ['setpriv', '--pdeathsig', 'TERM', 'openrgb', '--noautoconnect', '--server',
             '--server-host', '127.0.0.1', '--server-port', str(PORT)],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, start_new_session=True,
        )
        try:
            self.connect(OpenRGBClient, time.monotonic() + DETECT_SECONDS)
        except BaseException:
            self.close()
            raise

    def check(self):
        if self.server.poll() is not None:
            raise RuntimeError('OpenRGB exited')

    def connect(self, open_client, deadline):
        while not self.stopping():
            self.check()
            if self.client is None:
                try:
                    # Protocol 3 skips plugin queries unsupported by some headless servers.
                    self.client = open_client(port=PORT, name='Govee room', protocol_version=3)
                except (ConnectionRefusedError, TimeoutError):
                    pass
            else:
                # The SDK accepts connections before the I2C and USB scans finish.
                self.client.update()
            if self.client is not None:
                self.adopt()
                if not self.missing():
                    return
            if time.monotonic() >= deadline:
                if self.devices:
                    return  # One working controller is better than none.
                raise RuntimeError(f'OpenRGB found no ASRock controller within {DETECT_SECONDS} seconds')
            time.sleep(.25)

    def adopt(self):
        for device in self.client.devices:
            if device is None or device.name not in DEVICES:
                continue
            if not device.leds or not any(m.name == 'Direct' and m.color_mode.name == 'PER_LED' for m in device.modes):
                continue
            known = self.devices.get(device.name)
            self.devices[device.name] = device
            if known is None:
                device.set_mode('Direct')

    def refresh(self):
        self.client.update()
        self.adopt()

    def missing(self):
        return [name for name in DEVICES if name not in self.devices]

    def write(self, name, color):
        from openrgb.utils import RGBColor

        self.devices[name].set_color(RGBColor(*direct_color(name, color)), fast=True)

    def close(self):
        try:
            if self.client is not None:
                self.client.disconnect()
        except Exception as error:  # noqa: BLE001 - the server must still be stopped
            print(f'PC lights: could not disconnect cleanly: {error}', flush=True)
        finally:
            if self.server is not None:
                stop_server(self.server)


class PcLights(threading.Thread):
    """Keep the PC on the requested colors. A failure here never delays the strip."""

    def __init__(self, session=OpenRgbSession):
        super().__init__(name='pc-lights', daemon=True)
        self.session_type = session
        self.changed = threading.Condition()
        self.outputs = DelayedOutputs()
        self.closing = self.restart = False
        self.not_before = 0.0
        self.touched = False
        self.state = 'starting'

    def request(self, colors, now):
        """Take {device: (color, delay in seconds)}. Unchanged colors cost nothing."""
        with self.changed:
            for name, (color, delay) in colors.items():
                self.outputs.request(name, color, now + delay)
            self.changed.notify()

    def clear(self):
        with self.changed:
            self.outputs.clear()

    def resumed(self):
        """Reconnect after sleep: the GPU forgets its colors and USB can re-enumerate."""
        with self.changed:
            self.restart = True
            self.not_before = time.monotonic() + RESUME_SECONDS
            self.changed.notify()

    def close(self):
        with self.changed:
            self.closing = True
            self.changed.notify()
        if self.is_alive():
            self.join()

    def interrupted(self):
        return self.closing or self.restart

    def report(self, state):
        if state != self.state:
            self.state = state
            print(f'PC lights: {state}.', flush=True)

    def run(self):
        failures = 0
        while self.wait_until_allowed():
            session = None
            started = time.monotonic()
            try:
                session = self.session_type(self.interrupted)
                self.serve(session)
            except Exception as error:  # noqa: BLE001 - any SDK failure means reconnect
                if time.monotonic() - started > 120:
                    failures = 0
                delay = RETRY_SECONDS[min(failures, len(RETRY_SECONDS) - 1)]
                failures += 1
                self.report(f'unavailable ({error or type(error).__name__}); retrying')
                with self.changed:
                    self.not_before = max(self.not_before, time.monotonic() + delay)
            finally:
                if session is not None:
                    session.close()

    def wait_until_allowed(self):
        with self.changed:
            while not self.closing and (left := self.not_before - time.monotonic()) > 0:
                self.changed.wait(left)
            self.restart = False
            return not self.closing

    def serve(self, session):
        self.touched = True
        if self.interrupted():
            return
        self.report_devices(session)
        written = {}
        refresh_at = time.monotonic() + SETTLE_SECONDS
        settled = False
        while True:
            with self.changed:
                if self.interrupted():
                    return
                now = time.monotonic()
                self.outputs.release(now)
                todo = self.unwritten(session, written)
                if not todo and now < refresh_at:
                    due = self.outputs.next_due()
                    # Wake at the exact due time, not on a strip frame. Check the server once a second.
                    self.changed.wait(max(0, min(1, refresh_at - now, (due or now + 1) - now)))
                    self.outputs.release(time.monotonic())
                    todo = self.unwritten(session, written)
            session.check()
            for name, color in todo:
                session.write(name, color)
                written[name] = color
            if time.monotonic() >= refresh_at:
                refresh_at = float('inf')
                if not settled:
                    # Late detection can renumber devices, and OpenRGB can apply a startup profile.
                    settled = True
                    session.refresh()
                    written.clear()
                elif session.missing():
                    session.refresh()
                self.report_devices(session)
                if session.missing():
                    refresh_at = time.monotonic() + REFRESH_SECONDS

    def unwritten(self, session, written):
        return [(name, color) for name, color in self.outputs.current.items()
                if name in session.devices and written.get(name) != color]

    def report_devices(self, session):
        missing = session.missing()
        self.report(f'ready, but {" and ".join(missing)} not found' if missing else 'ready')
