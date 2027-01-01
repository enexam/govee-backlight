"""Single-monitor KDE ScreenCast to Govee H6609. No frame storage or cloud API."""

import argparse
import base64
import errno
import ipaddress
import json
import operator
import os
import signal
import socket
import sys
import tempfile
import threading
import time
import uuid
from contextlib import ExitStack, suppress
from dataclasses import replace
from functools import reduce
from importlib import import_module
from pathlib import Path

from .processing import HEIGHT, WIDTH, AdaptiveColors, Profile

FIELDS_2 = frozenset((6, 17, 22))
PORTAL = 'org.freedesktop.portal.Desktop'
DESKTOP = '/org/freedesktop/portal/desktop'
SCREENCAST = 'org.freedesktop.portal.ScreenCast'
LOCKER = 'org.freedesktop.ScreenSaver'
LOCKER_PATH = '/ScreenSaver'
STATE_DIR = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state') / 'govee-backlight'
TOKEN_PATH = STATE_DIR / 'portal-token'
STRIP_PATH = STATE_DIR / 'strip.json'
DEFAULT_CONFIG = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config') / 'govee-backlight/profile.toml'
SCAN_QUERY = b'{"msg":{"cmd":"scan","data":{"account_topic":"reserve"}}}'
SCAN_GROUP = '239.255.255.250'
STATUS_QUERY = b'{"msg":{"cmd":"devStatus","data":{}}}'
STATUS_INTERVAL = 2.0
STATUS_TIMEOUT = .75
STATUS_SILENCE_LIMIT = 300.0
STATUS_MAX_MISSES = 3
OFFLINE_MAX_REPLIES = 2
# A firewall reload can reject a live flow briefly. That is transient for this
# app, like an unreachable host, so keep the stream instead of exiting.
NETWORK_ERRORS = frozenset((errno.EADDRNOTAVAIL, errno.ENETDOWN, errno.ENETUNREACH,
                            errno.EHOSTDOWN, errno.EHOSTUNREACH, errno.ECONNREFUSED,
                            errno.ECONNRESET, errno.ENOBUFS, errno.EACCES, errno.EPERM))


def read_token():
    with suppress(FileNotFoundError):
        value = TOKEN_PATH.read_text().strip()
        if value:
            return value
    return None


def save_token(token):
    STATE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=STATE_DIR, prefix='.portal-token-', mode='w', delete=False) as output:
        tmp = Path(output.name)
        try:
            output.write(token + '\n')
            output.close()
            tmp.replace(TOKEN_PATH)
        finally:
            tmp.unlink(missing_ok=True)

def command(opcode, body):
    frame = b'\xbb' + len(body).to_bytes(2, 'big') + bytes((opcode,)) + body
    frame += bytes((reduce(operator.xor, frame),))
    data = {'msg': {'cmd': 'razer', 'data': {'pt': base64.b64encode(frame).decode('ascii')}}}
    return json.dumps(data, separators=(',', ':')).encode('ascii')


def b4(colors):
    if len(colors) != 33:
        raise ValueError('expected 33 RGB records')
    body = bytearray((0, 33))
    for index, color in enumerate(colors, 1):
        body.extend((*color, 2 if index in FIELDS_2 else 1))
    return command(0xB4, body)


def status_power(payload):
    try:
        msg = json.loads(payload)['msg']
        power = msg['data']['onOff']
        return bool(power) if msg['cmd'] == 'devStatus' and type(power) is int and power in (0, 1) else None
    except (ValueError, KeyError, TypeError):
        return None


def stream_action(present, off, misses, paused):
    """What a probe result means for a running stream.

    Missed replies are never a reason to stop or pause colors. Only an explicit
    power-off reply pauses them, and it never ends the capture session, because
    tearing the stream down is what the owner saw as a blink.
    """
    if present:
        return 'resume' if paused else 'on'
    if off >= OFFLINE_MAX_REPLIES:
        return 'paused' if paused else 'pause'
    return 'unreachable'


def scan_device(payload, device=None):
    try:
        msg = json.loads(payload)['msg']
        data = msg['data']
        if msg['cmd'] != 'scan' or data['sku'] != 'H6609':
            return None
        identifier = data['device']
        if not isinstance(identifier, str) or not identifier or (device and identifier != device):
            return None
        return identifier, private_ip(data['ip'])
    except (ValueError, KeyError, TypeError, argparse.ArgumentTypeError):
        return None


def select_device(devices):
    return min(devices) if devices else None


def status_silent(now, last_reply):
    return now - last_reply >= STATUS_SILENCE_LIMIT


class Strip:
    def __init__(self, host, device=None):
        self.address = (host, 4003) if host else None
        self.discovering = host is None
        self.device = device
        self.scan_deadline = None
        self.scan_next = 0.0
        self.scan_active = self.discovering
        self.scan_count = 0
        self.cached = None
        if self.discovering:
            try:
                self.cached = scan_device(STRIP_PATH.read_text(), device)
            except OSError:
                pass
        self.candidates = set()
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            # Allow the LAN interface/address to come up or change while waiting.
            self.status = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.status.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.status.bind(('', 4002))
            if self.discovering:
                self.status.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                                       socket.inet_aton(SCAN_GROUP) + socket.inet_aton('0.0.0.0'))
            if self.discovering:
                self.sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
            self.status.setblocking(False)
        except OSError:
            if hasattr(self, 'status'):
                self.status.close()
            self.sock.close()
            raise
        self.enabled = False
        self.next_query = 0.0
        self.deadline = None
        self.misses = self.off = 0
        self.lost = None
        self.last_reply = time.monotonic()

    def reset(self):
        # Ask immediately after a release so reconnect gaps stay short.
        self.next_query = 0.0
        self.deadline = None
        self.misses = self.off = 0
        self.lost = None

    def poll(self, now):
        """Nonblocking probe: report one on/off/missed result per query."""
        for _ in range(16):
            try:
                payload, sender = self.status.recvfrom(2048)
            except BlockingIOError:
                break
            except OSError as error:
                if error.errno not in NETWORK_ERRORS:
                    raise
                break
            if self.scan_deadline is not None:
                candidate = scan_device(payload, self.device)
                if candidate:
                    self.candidates.add(candidate)
            if self.address and self.deadline is not None and sender[0] == self.address[0]:
                power = status_power(payload)
                if power is not None:
                    self.deadline = None
                    return 'on' if power else 'off'
        if self.scan_deadline is not None and now >= self.scan_deadline:
            self.scan_deadline = None
            selected = select_device(self.candidates)
            if selected:
                if len(self.candidates) > 1:
                    print(f'Found {len(self.candidates)} matching strips; selecting device {selected[0]} deterministically.')
                if self.address is None or self.address[0] != selected[1]:
                    self.address = (selected[1], 4003)
                    self.deadline = None
                    self.next_query = 0
                    print(f'Discovered H6609 device {selected[0]} at {selected[1]}.')
                STATE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=STATE_DIR, mode='w', delete=False) as cache:
                    json.dump({'msg': {'cmd': 'scan', 'data': {'sku': 'H6609', 'device': selected[0], 'ip': selected[1]}}}, cache)
                    cache_path = Path(cache.name)
                cache_path.replace(STRIP_PATH)
                self.scan_active = False
            self.candidates.clear()
        if self.scan_active and now >= self.scan_next:
            self.scan_next = now + STATUS_INTERVAL
            try:
                self.sock.sendto(SCAN_QUERY, (SCAN_GROUP, 4001))
                self.scan_count += 1
                self.scan_deadline = now + STATUS_TIMEOUT
            except OSError as error:
                if error.errno not in NETWORK_ERRORS:
                    raise
        if self.scan_active and self.scan_count >= 4 and self.scan_deadline is None and self.cached:
            self.address = (self.cached[1], 4003)
            self.scan_active = False
            print(f'Using last discovered H6609 address {self.address[0]}.')
        if self.address is None or self.scan_active:
            return None
        if self.deadline is not None and now >= self.deadline:
            self.deadline = None
            return 'missed'
        if now >= self.next_query:
            self.next_query = now + STATUS_INTERVAL
            try:
                self.status.sendto(STATUS_QUERY, self.address)
            except OSError as error:
                if error.errno not in NETWORK_ERRORS:
                    raise
                return 'missed'
            self.deadline = now + STATUS_TIMEOUT
        return None

    def still_online(self, now):
        """Keep the stream unless the evidence repeats; one reply is not proof.

        A single stray off reply or a slow Wi-Fi round trip used to release
        capture, which the owner saw as a black blink. Record which path lost
        the strip so the release message names it.
        """
        status = self.poll(now)
        if status in ('on', 'off'):
            self.last_reply = now
        if status == 'on':
            self.misses = self.off = 0
        elif status == 'off':
            self.off, self.misses = self.off + 1, 0
        elif status == 'missed':
            self.misses, self.off = self.misses + 1, 0
        if self.off >= OFFLINE_MAX_REPLIES:
            self.lost = f'{self.off} consecutive devStatus replies reported power off'
        elif self.misses >= STATUS_MAX_MISSES:
            self.lost = f'{self.misses} consecutive devStatus replies missed'
        else:
            self.lost = None
        return self.lost is None

    def check(self, run, wait=False):
        self.reset()
        started = time.monotonic()
        ready = False
        failure = None

        def tick():
            nonlocal ready, failure
            now = time.monotonic()
            try:
                ready = self.poll(now) == 'on'
            except OSError as error:
                failure = error
                run.loop.quit()
                return False
            if ready:
                self.last_reply = now
            if ready or (not wait and now - started >= (8.0 if self.discovering else 5.0)):
                run.loop.quit()
                return False
            return not run.stopped

        run.dispatch()
        if run.stopped:
            return
        if wait:
            print('Waiting for strip discovery and power on; no screen capture while waiting.' if self.address is None else
                  f'Waiting for strip {self.address[0]} to report power on; no screen capture while waiting.')
        if tick():
            timer = GLib.timeout_add(250, tick)
            try:
                run.loop.run()
            finally:
                if source := GLib.MainContext.default().find_source_by_id(timer):
                    source.destroy()
        if failure is not None:
            raise failure
        if run.stopped:
            return
        if not ready or self.address is None:
            raise RuntimeError(f'strip {self.address[0] if self.address else "not discovered"} is off or unreachable; '
                               'check power, Wi-Fi, the address and inbound UDP 4002')
        print(f'Strip {self.address[0]} reports power on.')

    def send(self, colors):
        if self.address is None:
            raise RuntimeError('Cannot send colors before discovering the strip.')
        self.sock.sendto(b4(colors), self.address)

    def enable(self):
        if self.address is None:
            raise RuntimeError('Cannot enable streaming before discovering the strip.')
        self.sock.sendto(command(0xB1, b'\x01'), self.address)
        self.enabled = True

    def close(self):
        try:
            if self.enabled and self.address is not None:
                self.sock.sendto(command(0xB1, b'\x00'), self.address)
                print('Sent streaming-mode disable; no Govee Home settings were overwritten.')
        except OSError as error:
            print(f'Could not send streaming-mode disable: {error}')
        finally:
            self.status.close()
            self.sock.close()


class Run:
    def __init__(self):
        self.loop = GLib.MainLoop()
        self.stopped = False
        self.locked = False
        self.strip_lost = False
        self.error = None
        self.signals = [GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, sig, self.on_signal)
                        for sig in (signal.SIGINT, signal.SIGTERM)]

    def on_signal(self):
        self.stop('Stop requested.')
        return True

    def close(self):
        for source in self.signals:
            GLib.source_remove(source)

    def stop(self, reason):
        if not self.stopped:
            print(reason)
            self.stopped = True
            self.loop.quit()

    def fail(self, reason):
        self.error = reason
        self.stop('Stopping after an error.')

    @staticmethod
    def dispatch():
        context = GLib.MainContext.default()
        while context.pending():
            context.iteration(False)


class Portal:
    def __init__(self, run):
        self.run = run
        self.connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.sender = self.connection.get_unique_name()[1:].replace('.', '_')
        self.session = None
        self.subscriptions = []

    def call(self, name, path, interface, method, args=None, reply=None):
        return self.connection.call_sync(name, path, interface, method, args,
                                         GLib.VariantType.new(reply) if reply else None,
                                         Gio.DBusCallFlags.NONE, 5000, None)

    def subscribe(self, name, interface, signal_name, path, handler):
        return self.connection.signal_subscribe(name, interface, signal_name, path,
                                                None, Gio.DBusSignalFlags.NONE, handler)

    def locker_active(self):
        return self.call(LOCKER, LOCKER_PATH, LOCKER, 'GetActive', reply='(b)').unpack()[0]

    def watch_lock(self, wait):
        waiting = wait

        def active_changed(_conn, _sender, _path, _iface, _signal, args):
            active = args.unpack()[0]
            if waiting:
                if not active:
                    self.run.loop.quit()
            elif active and not self.run.stopped:
                self.run.locked = True
                self.run.stop('Screen locked; releasing capture.')

        self.subscriptions.append(self.subscribe(LOCKER, LOCKER, 'ActiveChanged', LOCKER_PATH, active_changed))
        while not self.run.stopped and self.locker_active():
            if not wait:
                self.run.stop('Screen is locked; no capture started.')
                break
            print('Screen locked; waiting for unlock without capturing.')
            self.run.loop.run()
        waiting = False

    def session_closed(self, *_):
        # The compositor may close the stream before the locker notification.
        # Only a confirmed screen lock permits automatic resume.
        if not self.run.stopped:
            with suppress(GLib.Error):
                self.run.locked = self.locker_active()
            self.run.stop('Portal closed screen sharing.')

    def request(self, name, signature, args, options, timeout=10):
        token = 'govee_' + uuid.uuid4().hex
        options['handle_token'] = GLib.Variant('s', token)
        path = f'/org/freedesktop/portal/desktop/request/{self.sender}/{token}'
        responses = []

        def on_response(_conn, _sender, _path, _iface, _signal, response):
            responses.append(response.unpack())
            self.run.loop.quit()

        subscription = self.subscribe(PORTAL, 'org.freedesktop.portal.Request', 'Response', path, on_response)
        try:
            returned = self.call(PORTAL, DESKTOP, SCREENCAST, name,
                                 GLib.Variant(signature, (*args, options)), '(o)').unpack()[0]
            if returned != path:
                raise RuntimeError(f'portal {name} returned an unexpected request handle')
            timed_out = False

            def on_timeout():
                nonlocal timed_out
                timed_out = True
                self.run.loop.quit()
                return False

            timer = GLib.timeout_add_seconds(timeout, on_timeout)
            try:
                if not self.run.stopped:
                    self.run.loop.run()
            finally:
                if not timed_out:
                    GLib.source_remove(timer)
            if not responses:
                with suppress(GLib.Error):
                    self.call(PORTAL, path, 'org.freedesktop.portal.Request', 'Close')
                if self.run.stopped:
                    return None
                raise RuntimeError(f'portal {name} timed out')
            code, values = responses[0]
            if code == 1:
                self.run.stop('Screen sharing canceled; no further capture.')
                return None
            if code != 0:
                raise RuntimeError(f'portal {name} failed (response {code})')
            return values
        finally:
            self.connection.signal_unsubscribe(subscription)

    def open(self, remember=False, previous=None):
        info = self.request('CreateSession', '(a{sv})', (), {
            'session_handle_token': GLib.Variant('s', 'govee_' + uuid.uuid4().hex)})
        if info is None:
            return None
        self.session = info['session_handle']
        self.subscriptions.append(self.subscribe(PORTAL, 'org.freedesktop.portal.Session', 'Closed',
                                                  self.session, self.session_closed))
        options = {'types': GLib.Variant('u', 1), 'multiple': GLib.Variant('b', False),
                   'cursor_mode': GLib.Variant('u', 1), 'persist_mode': GLib.Variant('u', 2 if remember else 0)}
        if previous:
            options['restore_token'] = GLib.Variant('s', previous)
        info = self.request('SelectSources', '(oa{sv})', (self.session,), options)
        if info is None or self.run.stopped:
            return None
        if previous:
            print('Restoring the approved monitor through KDE.')
        elif remember:
            print('Choose one monitor and enable “Allow restoring on future sessions” in the chooser.')
        else:
            print('Select the monitor to share in KDE. The choice is not saved.')
        try:
            info = self.request('Start', '(osa{sv})', (self.session, ''), {}, timeout=5 if previous else 90)
        except RuntimeError as error:
            if previous:
                raise GrantError('could not resume the saved monitor; run Choose Monitor for Automatic Start') from error
            raise
        if info is None or self.run.stopped:
            return None
        streams = info.get('streams', [])
        if len(streams) != 1:
            raise RuntimeError('expected exactly one PipeWire monitor stream')
        if remember:
            token = info.get('restore_token')
            if not token:
                raise RuntimeError('KDE did not grant restoration; choose the monitor with restoration allowed')
            save_token(token)
            print('KDE granted future use of this monitor.')
        node, props = streams[0]
        reply, fds = self.connection.call_with_unix_fd_list_sync(
            PORTAL, DESKTOP, SCREENCAST, 'OpenPipeWireRemote', GLib.Variant('(oa{sv})', (self.session, {})),
            GLib.VariantType.new('(h)'), Gio.DBusCallFlags.NONE, 5000, None, None)
        fd = fds.get(reply.unpack()[0])
        if 'pipewire-serial' in props:
            target = f"target-object={int(props['pipewire-serial'])}"
        else:
            target = f'path={int(node)}'
        return fd, target

    def close(self):
        for sub in self.subscriptions:
            self.connection.signal_unsubscribe(sub)
        if self.session is not None:
            # Can already be closed by user, lock, or compositor.
            with suppress(GLib.Error):
                self.call(PORTAL, self.session, 'org.freedesktop.portal.Session', 'Close')


class GrantError(RuntimeError):
    """KDE did not restore the saved monitor without asking."""


def make_pipeline(remote, profile):
    if remote is None:
        source = (f'videotestsrc is-live=true pattern=red ! video/x-raw,format=BGRx,'
                  f'width=2560,height=1440,framerate={profile.fps}/1')
    else:
        fd, target = remote
        source = f'pipewiresrc fd={fd} {target} keepalive-time=500 client-name=GoveeBacklight'
    cap = ''
    if remote is not None and profile.limit_source_fps:
        cap = (f' ! video/x-raw,framerate=(fraction)[0/1,{profile.fps}/1],'
               f'max-framerate=(fraction){profile.fps}/1')
    return Gst.parse_launch(f'{source}{cap} ! queue name=input max-size-buffers=1 max-size-bytes=0 '
                            'max-size-time=0 leaky=downstream ! videoscale add-borders=false ! videoconvert '
                            f'! video/x-raw,format=RGBx,width={WIDTH},height={HEIGHT},pixel-aspect-ratio=1/1 '
                            '! appsink name=colors sync=false emit-signals=true max-buffers=1 '
                            'leaky-type=downstream wait-on-eos=false')


def read_sample(sample, processor, now):
    buf = sample.get_buffer()
    meta = GstVideo.buffer_get_video_meta(buf)
    info = meta if meta else GstVideo.VideoInfo.new_from_caps(sample.get_caps())
    ok, mapped = buf.map(Gst.MapFlags.READ)
    if not ok:
        raise RuntimeError('could not read downscaled video buffer')
    try:
        return processor.apply(mapped.data, int(info.stride[0]), int(info.offset[0]), now)
    finally:
        buf.unmap(mapped)


class SourceNegotiationError(RuntimeError):
    """The source could not negotiate the requested framerate."""


def capture(run, remote, strip, seconds, profile, *, on_ready=None, on_colors=None, processor=None):
    pipeline = make_pipeline(remote, profile)
    sink = pipeline.get_by_name('colors')
    bus = pipeline.get_bus()
    started = seen = time.monotonic()
    frames = packets = 0
    negotiation_failure = None
    pending = timer = pump_timer = 0
    latest = None
    last_sent = 0.0
    paused = warned = False
    warned_at = 0.0
    interval = 1 / profile.fps
    lock = threading.Lock()
    processor = processor or AdaptiveColors(profile)

    def strip_lost(active_strip, detail):
        # Do not send mode commands to a device that just turned off or left.
        active_strip.enabled = False
        run.strip_lost = True
        run.stop(f'Strip is off or unreachable ({detail}); releasing capture.')

    def flush(now):
        nonlocal packets, last_sent
        if latest is None or strip is None or not strip.enabled or paused:
            return True
        try:
            strip.send(latest)
        except OSError as error:
            if error.errno in NETWORK_ERRORS:
                strip_lost(strip, f'color send failed: {errno.errorcode.get(error.errno, error.errno)}')
            else:
                run.fail(str(error))
            return False
        packets += 1
        last_sent = now
        return True

    def pump():
        """Hold the stream open at the profile rate when frames are sparse.

        Fresh colors are sent as soon as they are sampled; this timer only tops
        the rate back up, because gating packets on screen change starves the
        strip's streaming mode on a quiet desktop and it blinks. Both paths send
        the newest colors, so a slow source never delays a change.
        """
        if latest is None or strip is None or not strip.enabled or paused:
            return True
        now = time.monotonic()
        if now - last_sent < interval:
            return True
        return flush(now)

    def deliver():
        nonlocal seen, frames, latest, pending
        with lock:
            pending = 0
        if run.stopped:
            return False
        try:
            sample = sink.emit('try-pull-sample', 0)
            if sample is None:
                return False
            seen = time.monotonic()
            colors = read_sample(sample, processor, seen)
            if not frames:
                if remote is None and any(r <= max(g, b) or g > 15 or b > 15 for r, g, b in colors):
                    raise RuntimeError('synthetic red frame did not sample as red')
                caps = pipeline.get_by_name('input').get_static_pad('sink').get_current_caps()
                print(f'First frame processed ({WIDTH}×{HEIGHT}; up to {profile.fps} updates/s). '
                      f'Source caps: {caps.to_string() if caps else "unknown"}')
                if strip is not None:
                    strip.enable()
            frames += 1
            latest = colors
            if on_colors is not None:
                on_colors(colors)
            if flush(seen) and frames == 1 and on_ready is not None:
                on_ready(profile)
        except OSError as error:
            if strip is not None and error.errno in NETWORK_ERRORS:
                strip_lost(strip, f'color send failed: {errno.errorcode.get(error.errno, error.errno)}')
            else:
                run.fail(str(error))
        except (RuntimeError, GLib.Error) as error:
            run.fail(str(error))
        return False

    def new_sample(_sink):
        nonlocal pending
        # Streaming thread: queue exactly one callback; the app sink holds only
        # the latest frame. No pixel access or network I/O on this thread.
        with lock:
            if not pending:
                pending = GLib.idle_add(deliver)
        return Gst.FlowReturn.OK

    def tick():
        # A callback that raises is not rescheduled, which would leave a live
        # session unwatched. Report it and let the unit restart instead.
        try:
            return monitor()
        except Exception as error:  # noqa: BLE001 - never hang on a bad callback
            run.fail(f'monitor loop: {error}')
            return False

    def monitor():
        nonlocal negotiation_failure, paused, warned, warned_at
        message = bus.pop_filtered(Gst.MessageType.ERROR | Gst.MessageType.EOS)
        now = time.monotonic()
        if message is not None and message.type == Gst.MessageType.ERROR:
            error, debug = message.parse_error()
            if not frames and profile.limit_source_fps and 'not-negotiated' in (debug or '').lower():
                negotiation_failure = error.message
                run.loop.quit()
                return False
            run.fail(f'capture pipeline: {error.message}')
        elif message is not None:
            run.stop('Capture stream ended.')
        elif seconds and now - started >= seconds:
            if frames:
                run.stop('Test duration elapsed.')
            else:
                run.fail('no frame received during the test')
        elif now - seen > (5 if frames else 12):
            run.fail('PipeWire delivered no recent frames; not sending stale colors')
        elif strip is not None:
            try:
                present = strip.still_online(now)
            except OSError as error:
                if error.errno in NETWORK_ERRORS:
                    strip_lost(strip, f'status probe failed: {errno.errorcode.get(error.errno, error.errno)}')
                else:
                    run.fail(str(error))
            else:
                if status_silent(now, strip.last_reply):
                    with suppress(OSError):
                        strip.sock.sendto(command(0xB1, b'\x00'), strip.address)
                    strip_lost(strip, 'no status reply for 300 seconds; rediscovering')
                    return False
                action = stream_action(present, strip.off, strip.misses, paused)
                if action == 'pause':
                    paused = True
                    strip.enabled = False
                    print(f'Strip {strip.address[0]} reports power off; pausing colors, capture stays open.')
                elif action == 'resume':
                    paused = False
                    print(f'Strip {strip.address[0]} is back; resuming colors.')
                    strip.enable()
                if action in ('on', 'resume'):
                    warned = False
                elif not warned and strip.misses >= STATUS_MAX_MISSES and now - warned_at >= 60:
                    # Device status replies come and go while streaming; report
                    # at most once a minute and never act on them.
                    warned, warned_at = True, now
                    print(f'Status replies stopped ({strip.misses} missed); keeping colors flowing.')
        return not run.stopped

    # KWin may negotiate variable-rate video and ignore the upstream limit.
    # Enforce a wall-clock budget before expensive scaling and RGB conversion.
    earliest = 0.0

    def frame_budget(_pad, _probe):
        nonlocal earliest
        now = time.monotonic()
        if now + .003 < earliest:
            return Gst.PadProbeReturn.DROP
        earliest = max(now - .003, earliest) + 1 / profile.fps
        return Gst.PadProbeReturn.OK

    source_pad = pipeline.get_by_name('input').get_static_pad('src')
    rate_probe = source_pad.add_probe(Gst.PadProbeType.BUFFER, frame_budget)
    handler = sink.connect('new-sample', new_sample)
    try:
        if pipeline.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
            raise RuntimeError('could not start GStreamer pipeline')
        timer = GLib.timeout_add(250, tick)
        pump_timer = GLib.timeout_add(max(1, round(1000 / profile.fps)), pump)
        run.loop.run()
    finally:
        sink.disconnect(handler)
        pipeline.set_state(Gst.State.NULL)
        source_pad.remove_probe(rate_probe)
        for source_id in (pending, timer, pump_timer):
            if source_id and (source := GLib.MainContext.default().find_source_by_id(source_id)):
                source.destroy()
        if frames:
            print(f'Capture closed: {frames} frames, {packets} color packets, '
                  f'{processor.black_holds} near-black frames held, {time.monotonic() - started:.1f} s.')
    if negotiation_failure is not None:
        raise SourceNegotiationError(negotiation_failure)


def capture_with_fallback(run, remote, strip, seconds, profile, *, on_ready=None, on_colors=None, processor=None):
    try:
        capture(run, remote, strip, seconds, profile, on_ready=on_ready, on_colors=on_colors,
                processor=processor)
    except SourceNegotiationError:
        if not run.stopped:
            print('PipeWire did not negotiate the source cap. Falling back to downstream rate limiting.')
            capture(run, remote, strip, seconds, replace(profile, limit_source_fps=False),
                    on_ready=on_ready, on_colors=on_colors, processor=processor)


def private_ip(text):
    try:
        ip = ipaddress.IPv4Address(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error
    lan = ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')
    if not any(ip in ipaddress.IPv4Network(net) for net in lan):
        raise argparse.ArgumentTypeError('strip IP must be a private LAN address')
    return str(ip)


def get_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--strip', type=private_ip, default=os.environ.get('GOVEE_STRIP_IP'),
                        help='strip IPv4 address (default: $GOVEE_STRIP_IP)')
    parser.add_argument('--device', default=os.environ.get('GOVEE_STRIP_DEVICE'), help='pin discovery to a device ID')
    parser.add_argument('--discover', action='store_true', help='scan once without capture')
    parser.add_argument('--dry-run', action='store_true', help='process screen frames but send no LAN packets')
    parser.add_argument('--test-source', action='store_true', help='process generated red video with no screen access or LAN packets')
    permission = parser.add_mutually_exclusive_group()
    permission.add_argument('--remember-monitor', action='store_true', help='choose a monitor and save the portal grant, without sending UDP')
    permission.add_argument('--resume', action='store_true', help='use a saved monitor grant; never start without one')
    parser.add_argument('--seconds', type=int, help='stop after this many seconds of capture')
    parser.add_argument('--config', type=Path, default=DEFAULT_CONFIG, help='path to the TOML processing profile')
    args = parser.parse_args()
    if args.seconds is not None and not 1 <= args.seconds <= 600:
        parser.error('--seconds must be 1–600')
    if args.test_source and (args.remember_monitor or args.resume):
        parser.error('--test-source does not need a monitor grant')
    if (args.test_source or args.remember_monitor) and args.seconds is None:
        args.seconds = 2
    return args


def initialize_gstreamer():
    global Gio, GLib, GLibUnix, Gst, GstVideo
    import gi
    gi.require_version('GLibUnix', '2.0')
    gi.require_version('Gst', '1.0')
    gi.require_version('GstVideo', '1.0')
    # GI namespaces are loaded at runtime; leave the pure frame/transport
    # helpers importable on test hosts without desktop libraries.
    Gio = import_module('gi.repository.Gio')
    GLib = import_module('gi.repository.GLib')
    GLibUnix = import_module('gi.repository.GLibUnix')
    Gst = import_module('gi.repository.Gst')
    GstVideo = import_module('gi.repository.GstVideo')
    GLib.set_prgname('govee-backlight')
    Gst.init(None)


def run_session(args, profile, previous):
    with ExitStack() as cleanup:
        run = Run()
        cleanup.callback(run.close)
        portal = strip = remote = None
        if not args.test_source:
            portal = Portal(run)
            cleanup.callback(portal.close)
            portal.watch_lock(wait=args.resume)
        if not run.stopped and not (args.dry_run or args.test_source or args.remember_monitor):
            strip = Strip(args.strip, args.device)
            cleanup.callback(strip.close)
            strip.check(run, wait=args.resume and args.seconds is None)
        if not run.stopped and portal is not None:
            remote = portal.open(args.remember_monitor or args.resume, previous)
            if remote is not None:
                cleanup.callback(os.close, remote[0])
            elif args.remember_monitor and not run.locked:
                raise RuntimeError('monitor enrollment was not completed')
        if not run.stopped and (args.test_source or remote is not None):
            capture_with_fallback(run, remote, strip, args.seconds, profile)
        if run.error is not None:
            raise RuntimeError(run.error)
        return run.locked or run.strip_lost


def main():
    args = get_args()
    if args.discover:
        strip = Strip(None, args.device)
        try:
            strip.cached = None
            end = time.monotonic() + 8.0
            while time.monotonic() < end:
                strip.poll(time.monotonic())
                time.sleep(.05)
            if not strip.address:
                raise RuntimeError('no H6609 discovered')
        finally:
            strip.close()
        return
    profile = Profile.load(args.config)
    initialize_gstreamer()
    try:
        while True:
            previous = read_token() if args.resume else None
            if args.resume and not previous:
                print('No saved monitor. Run Choose Monitor for Automatic Start first.')
                return
            if not run_session(args, profile, previous) or not args.resume or args.seconds:
                return
    except GLib.Error as exc:
        raise RuntimeError(exc.message) from exc


if __name__ == '__main__':
    try:
        main()
    except (ImportError, OSError, RuntimeError) as exc:
        print(f'Govee Backlight: {exc}', file=sys.stderr, flush=True)
        sys.exit(1)
