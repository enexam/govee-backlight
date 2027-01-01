"""One controller for the Govee strip and the PC lights."""

import argparse
import errno
import os
import subprocess
import sys
import time
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path

from . import ambience, backlight
from .ambience import Ambience
from .backlight import (
    DEFAULT_CONFIG,
    NETWORK_ERRORS,
    OFFLINE_MAX_REPLIES,
    GrantError,
    Portal,
    Run,
    Strip,
    capture_with_fallback,
    private_ip,
    read_token,
    status_silent,
)
from .games import Games, parse_window, watch_windows
from .lighting import (
    ALARM_BLINKS,
    BLACK,
    BLINK_SECONDS,
    DELAYS_MS,
    DEVICES,
    SCENES,
    acquire_lights_lock,
    pause_service,
    restore_profile,
    scene,
)
from .pc import PcLights
from .processing import Profile

BUS_NAME = 'io.github.enexam.GoveeRoom'
BUS_PATH = '/io/github/enexam/GoveeRoom'
INTERFACE = f'''<node><interface name="{BUS_NAME}">
<method name="Select"><arg name="mode" type="s" direction="in"/></method>
<method name="Window"><arg name="report" type="s" direction="in"/></method>
<method name="Status"><arg name="text" type="s" direction="out"/></method>
</interface></node>'''
WORK = 'work'
WARM = 'warm'
DEFAULT = WARM  # The light at login and after `auto`.
SCREEN = 'screen'
GAME = 'game'  # Chosen by a running game, never by a command.
ALARM = 'alarm'
AUTO = 'auto'
SCENE_KEYS = {WORK: '1', WARM: '2', 'portal': '3', 'neon': '4', 'blackout': '0'}
MODES = {
    AUTO: f'clear the manual choice: game ambience in a game, otherwise {DEFAULT}',
    SCREEN: 'match the wall to the approved monitor; white PC',
    **{name: SCENES[key][0] for name, key in SCENE_KEYS.items()},
    ALARM: 'three red blinks, then the previous light',
}
# Leave the PC on its login profile this long while the strip has not answered yet.
STRIP_GRACE = 15.0
FADE_SECONDS = 1.5
STRIP_RETRY = 2.0
CAPTURE_RETRY = 15.0
CAPTURE_ATTEMPTS = 3


def log(text):
    print(text, flush=True)


class Wall:
    """The only writer to the strip. It keeps the last known switch position."""

    def __init__(self, open_strip):
        self.open_strip = open_strip
        self.strip = None
        self.power = None  # None until the strip answers for the first time.
        self.ready = False
        self.off = 0
        self.last_reply = self.last_sent = self.retry_at = 0.0
        self.last_colors = None

    def poll(self, now):
        if self.strip is None:
            if now < self.retry_at:
                return
            try:
                self.strip = self.open_strip()
            except OSError as error:
                self.retry_at = now + CAPTURE_RETRY
                log(f'Strip: cannot open the LAN sockets ({error}); retrying.')
                return
            self.last_reply = now
        try:
            status = self.strip.poll(now)
        except OSError as error:
            self.drop(now, f'status probe failed: {error}')
            return
        if status == 'on':
            self.off, self.last_reply, self.ready = 0, now, True
            self.set_power(True)
        elif status == 'off':
            self.off, self.last_reply = self.off + 1, now
            if self.off >= OFFLINE_MAX_REPLIES:
                # The next power-on needs a fresh streaming-mode command.
                self.ready = self.strip.enabled = False
                self.set_power(False)
        elif status == 'missed':
            self.off = 0  # Silence is not a switch press.
        if status_silent(now, self.last_reply):
            self.drop(now, 'no status reply for 5 minutes')

    def set_power(self, power):
        if power != self.power:
            self.power = power
            log(f'Strip switch: {"on" if power else "off"}.')

    def drop(self, now, reason, send_disable=True):
        """Rediscover the strip. The known switch position stays valid."""
        log(f'Strip: {reason}; reconnecting.')
        self.release(send_disable)
        self.retry_at = now + STRIP_RETRY

    def release(self, send_disable=True):
        strip, self.strip, self.ready, self.off = self.strip, None, False, 0
        if strip is not None:
            strip.enabled = strip.enabled and send_disable
            strip.close()

    def send(self, colors, now, interval=0.0):
        """Send new colors at once. Repeat unchanged colors once per interval."""
        strip = self.strip
        if strip is None or not self.ready or colors is None:
            return
        if colors == self.last_colors and now - self.last_sent < interval - .003:
            return
        try:
            if not strip.enabled:
                strip.enable()
            strip.send(colors)
        except OSError as error:
            code = errno.errorcode.get(error.errno, error.errno) if error.errno in NETWORK_ERRORS else error
            self.drop(now, f'color send failed: {code}', send_disable=False)
            return
        self.last_colors, self.last_sent = colors, now


class Fade:
    """Blend from the colors that are visible now to new ones, at every strip frame."""

    def __init__(self):
        self.goal = None

    def jump(self):
        """Show the next colors at once."""
        self.goal = None

    def step(self, goal, now):
        """Return the colors to show, and whether they still move."""
        if self.goal is None:
            self.start = self.shown = self.goal = goal
            self.at = now - FADE_SECONDS
            return goal, False
        if goal != self.goal:
            self.start, self.goal, self.at = self.shown, goal, now
        moving = self.shown != goal
        done = 1.0 if now - self.at >= FADE_SECONDS else (now - self.at) / FADE_SECONDS
        done *= done * (3 - 2 * done)  # Start and end gently.
        self.shown = tuple(tuple(round(a + done * (b - a)) for a, b in zip(old, new, strict=True))
                           for old, new in zip(self.start, goal, strict=True))
        return self.shown, moving


class Room:
    """Choose one scene for both outputs. Manual choices win until `auto`."""

    def __init__(self, delays_ms=DELAYS_MS):
        self.delays = {name: ms / 1000 for name, ms in delays_ms.items()}
        self.override = None
        self.alarm_since = None
        self.scene = None  # The light of the game in front, if there is one.
        self.fade = Fade()

    @property
    def mode(self):
        return self.override or (GAME if self.scene is not None else DEFAULT)

    def select(self, mode, now):
        if mode not in MODES:
            raise ValueError(f'unknown mode {mode!r}; use one of: {", ".join(MODES)}')
        self.alarm_since = now if mode == ALARM else None
        if mode != ALARM:
            self.override = None if mode == AUTO else mode

    def colors(self, now, power, screen):
        """Return the wall and the PC request. `screen` replaces the wall in screen mode."""
        alarm = self.alarm_since is not None
        if alarm and now - self.alarm_since >= ALARM_BLINKS * BLINK_SECONDS:
            self.alarm_since = None  # The return to the previous scene is also a timed edge.
        if self.alarm_since is not None:
            color, pc = scene('5', now - self.alarm_since)
        else:
            color, pc = scene(SCENE_KEYS.get(self.mode, SCENE_KEYS[WORK]), 0)
        wall = [color] * 33
        fading = False
        if self.alarm_since is not None or self.override is not None:
            self.fade.jump()  # Blinks and commands act at once.
        else:
            goal = (*self.scene.wall, self.scene.pc) if self.mode == GAME else (*wall, pc)
            (*wall, pc), fading = self.fade.step(goal, now)
        if self.alarm_since is None and self.mode == SCREEN:
            wall = screen
        if not power:
            pc = BLACK
        delayed = (alarm or fading) and power
        return wall, {name: (pc, self.delays[name] if delayed else 0) for name in DEVICES}


class Controller:
    def __init__(self, wall, pc, profile, *, room=None, games=None, clock=time.monotonic):
        self.wall, self.pc, self.profile, self.clock = wall, pc, profile, clock
        self.room = room or Room()
        self.games = games or Games()
        self.ambience = Ambience()
        self.game = None
        self.chosen_in_game = False
        self.started = clock()
        self.quitting = False
        self.error = None
        self.idle = self.capture_run = self.capture_kind = None
        self.capture_released = False
        self.screen_colors = None
        self.screen_state = 'off'
        self.screen_blocked = self.screen_refused = False
        self.screen_failures = 0
        self.screen_retry = 0.0

    # Commands

    def select(self, mode):
        self.room.select(mode, self.clock())
        self.pc.clear()
        if mode != ALARM:
            self.chosen_in_game = self.game is not None
        if mode in (SCREEN, AUTO):
            # Asking again is the only way past a closed or refused screen share.
            self.allow_capture()
            if mode == SCREEN and self.capture_kind != SCREEN:
                self.screen_state = 'starting'
        if self.capture_wanted() is None and self.capture_run is None:
            self.screen_state = 'off'
        log(f'Selected: {mode}.')
        self.update()

    def status(self):
        power = {None: 'no reply yet', True: 'on', False: 'off (PC dark)'}[self.wall.power]
        if self.wall.power is not None and not self.wall.ready and self.wall.power:
            power = 'reconnecting'
        mode = f'{self.room.mode} ({"manual" if self.room.override else "automatic"})'
        game = 'none'
        if self.game is not None:
            game = f'{self.game} ({"in front" if self.games.focused else "in the background"})'
        return f'Light: {mode}\nGame: {game}\nStrip: {power}\nPC: {self.pc.state}\nScreen capture: {self.screen_state}'

    def window(self, text):
        self.games.window(*parse_window(text), self.clock())
        self.follow_game()
        self.update()
        self.steer()

    def windows_lost(self):
        """KWin stopped. Without it, no window is known to be in front."""
        self.games.window(0, False, self.clock())

    def follow_game(self):
        """Give the lights to the game in front, and take them back when it leaves."""
        now = self.clock()
        self.games.poll(now)
        if self.games.name != self.game:
            if self.game is not None:
                log(f'Game ended: {self.game}.')
                if self.chosen_in_game:
                    self.room.override, self.chosen_in_game = None, False
            self.game = self.games.name
            self.ambience.reset()
            if self.game is not None:
                log(f'Game started: {self.game}.')
                if not self.screen_refused:
                    self.allow_capture()
        if self.ambience.paused == self.games.focused:
            # Another window is not part of the game scene.
            self.ambience.paused = not self.games.focused
            self.ambience.pause()
        light = self.ambience.light if self.games.active(now) else None
        if light != self.room.scene:
            log('Game light: ' + ('released' if light is None else ' + '.join(map(str, light.colors)) or 'black') + '.')
        self.room.scene = light

    def allow_capture(self):
        self.screen_blocked = self.screen_refused = False
        self.screen_failures, self.screen_retry = 0, 0.0

    def resumed(self):
        log('Resumed from sleep; reconnecting both outputs.')
        self.pc.resumed()
        self.wall.release()
        self.wall.retry_at = self.clock() + STRIP_RETRY

    def quit(self):
        self.quitting = True
        self.steer()
        return True

    def fail(self, error):
        self.error = self.error or str(error) or type(error).__name__
        self.quit()

    # Outputs

    def screen_wall(self):
        if self.screen_state == 'live':
            return self.screen_colors
        if self.screen_state == 'starting':
            return self.wall.last_colors  # Hold the wall until the first frame.
        return [SCENES[SCENE_KEYS[DEFAULT]][1]] * 33

    def update(self):
        now = self.clock()
        wall, pc = self.room.colors(now, self.wall.power is not False, self.screen_wall())
        self.wall.send(wall, now, 1 / self.profile.fps)
        if self.wall.power is not None or now - self.started >= STRIP_GRACE:
            self.pc.request(pc, now)

    def tick(self):
        # An exception in a GLib callback would silently end the timer.
        try:
            self.wall.poll(self.clock())
            self.follow_game()
            self.update()
            self.steer()
        except Exception as error:  # noqa: BLE001 - exit cleanly and let the unit restart
            self.fail(error)
        return not self.quitting

    # Screen capture

    def capture_wanted(self):
        """Return what needs the picture of the monitor: screen matching, a game or nothing."""
        if self.room.mode == SCREEN:
            return SCREEN
        # Keep the capture while the game is in the background, so that it returns at once.
        return GAME if self.game is not None and self.room.override is None else None

    def wants_capture(self):
        if self.quitting or self.screen_blocked:
            return None
        # Open capture only with the strip on, but keep it open when the strip switches off.
        if self.capture_run is None and (self.wall.power is not True or self.clock() < self.screen_retry):
            return None
        return self.capture_wanted()

    def steer(self):
        """Leave the current main loop when it no longer matches the selection."""
        if self.capture_run is not None:
            if self.wants_capture() != self.capture_kind:
                self.capture_released = True
                self.capture_run.stop('Releasing screen capture.')
        elif self.idle is not None and (self.quitting or self.wants_capture()):
            self.idle.quit()

    def on_colors(self, colors):
        if self.capture_kind == SCREEN:
            self.screen_colors = list(colors)
        self.screen_state = 'live'
        self.screen_failures = 0
        self.follow_game()
        self.update()

    def open_capture(self, stack, run):
        """Use only the monitor that the owner approved. Never start the chooser without that grant."""
        token = read_token()
        if token is None:
            run.stop('No approved monitor. Run Choose Monitor for Automatic Start first.')
            return None
        portal = Portal(run)
        stack.callback(portal.close)
        if portal.locker_active():
            self.screen_state = 'waiting for unlock'
        portal.watch_lock(wait=True)
        if run.stopped:
            return None
        remote = portal.open(True, token)
        if remote is not None:
            stack.callback(os.close, remote[0])
        return remote

    def watch_screen(self, kind):
        run = self.capture_run = Run()
        self.capture_kind, self.capture_released = kind, False
        profile, processor = self.profile, None
        if kind == GAME:
            profile, processor = replace(profile, fps=ambience.FPS), self.ambience
        failure = None
        try:
            with ExitStack() as stack:
                stack.callback(run.close)
                remote = self.open_capture(stack, run)
                if not run.stopped:
                    # Capture gets no strip: this controller stays the only writer.
                    capture_with_fallback(run, remote, None, None, profile,
                                          on_colors=self.on_colors, processor=processor)
            failure = run.error
        except GrantError as error:
            # KDE already opened its chooser once. A retry would only open it again.
            self.screen_failures, self.screen_refused = CAPTURE_ATTEMPTS, True
            failure = str(error)
        except (RuntimeError, OSError, backlight.GLib.Error) as error:
            failure = str(error)
        finally:
            self.capture_run = self.capture_kind = None
            self.screen_colors = None
        self.finish_capture(kind, run, failure)

    def finish_capture(self, kind, run, failure):
        wanted = self.capture_wanted()
        if self.quitting or self.capture_released or wanted != kind:
            self.screen_state = 'starting' if wanted and not self.quitting else 'off'
        elif run.locked:
            self.screen_state = 'waiting for unlock'
        elif failure is not None:
            self.screen_failures += 1
            self.ambience.reset()  # Never hold the light of a picture that is gone.
            self.screen_blocked = self.screen_failures >= CAPTURE_ATTEMPTS
            self.screen_retry = self.clock() + CAPTURE_RETRY
            self.screen_state = f'failed ({failure}); ' + (
                'select screen or auto to try again' if self.screen_blocked else 'retrying')
            log(f'Screen capture {self.screen_state}.')
        else:
            # The owner or KDE closed the share. Do not reopen it without a new request.
            self.screen_blocked = self.screen_refused = True
            self.ambience.reset()
            self.screen_state = 'closed; select screen or auto to start it again'

    def run(self):
        GLib = backlight.GLib
        timer = GLib.timeout_add(max(1, round(1000 / self.profile.fps)), self.tick)
        try:
            while not self.quitting:
                if kind := self.wants_capture():
                    self.watch_screen(kind)
                    continue
                self.idle = GLib.MainLoop()
                self.idle.run()
                self.idle = None
        finally:
            if source := GLib.MainContext.default().find_source_by_id(timer):
                source.destroy()
        if self.error is not None:
            raise RuntimeError(self.error)


def serve_bus(stack, controller):
    Gio, GLib = backlight.Gio, backlight.GLib
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)

    def on_call(_bus, _sender, _path, _interface, method, args, invocation):
        try:
            if method == 'Status':
                invocation.return_value(GLib.Variant('(s)', (controller.status(),)))
            elif method == 'Window':
                controller.window(args.unpack()[0])
                invocation.return_value(None)
            else:
                controller.select(args.unpack()[0])
                invocation.return_value(None)
        except ValueError as error:
            invocation.return_dbus_error(f'{BUS_NAME}.Error', str(error))

    interface = Gio.DBusNodeInfo.new_for_xml(INTERFACE).interfaces[0]
    registration = bus.register_object(BUS_PATH, interface, on_call, None, None)
    stack.callback(bus.unregister_object, registration)
    do_not_queue, primary_owner = 4, 1
    reply = bus.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus', 'RequestName',
                          GLib.Variant('(su)', (BUS_NAME, do_not_queue)), None, Gio.DBusCallFlags.NONE, 5000, None)
    if reply.unpack()[0] != primary_owner:
        raise RuntimeError('the room controller already runs')
    return bus


def watch_sleep(stack, controller):
    Gio = backlight.Gio
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
    except backlight.GLib.Error as error:
        log(f'Cannot watch for sleep: {error.message}')
        return

    def on_sleep(_bus, _sender, _path, _interface, _signal, args):
        if not args.unpack()[0]:
            controller.resumed()

    subscription = bus.signal_subscribe(
        'org.freedesktop.login1', 'org.freedesktop.login1.Manager', 'PrepareForSleep',
        '/org/freedesktop/login1', None, Gio.DBusSignalFlags.NONE, on_sleep)
    stack.callback(bus.signal_unsubscribe, subscription)


def close_pc(pc):
    pc.close()
    if pc.touched:
        try:
            restore_profile()
            log('PC lights: TrueWhite restored.')
        except (OSError, subprocess.SubprocessError) as error:
            log(f'PC lights: could not restore TrueWhite: {error}')


def serve(config):
    profile = Profile.load(config)
    backlight.initialize_gstreamer()
    GLib = backlight.GLib
    host, device = os.environ.get('GOVEE_STRIP_IP'), os.environ.get('GOVEE_STRIP_DEVICE')
    host = private_ip(host) if host else None
    with ExitStack() as stack:
        acquire_lights_lock(stack)
        controller = Controller(Wall(lambda: Strip(host, device)), PcLights(), profile)
        bus = serve_bus(stack, controller)
        for sig in (backlight.signal.SIGINT, backlight.signal.SIGTERM, backlight.signal.SIGHUP):
            stack.callback(GLib.source_remove,
                           backlight.GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, sig, controller.quit))
        # Two programs must never write to the same light.
        pause_service(stack, 'govee-backlight.service')
        pause_service(stack, 'openrgb-resume-watch.service')
        watch_sleep(stack, controller)
        stack.callback(close_pc, controller.pc)
        stack.callback(controller.wall.release)
        controller.pc.start()
        stack.callback(controller.games.close)
        watch_windows(stack, bus, BUS_NAME, BUS_PATH, controller.windows_lost, log)
        log('Room controller running.')
        controller.run()


def call(mode):
    from gi.repository import Gio, GLib

    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    method, args = ('Status', None) if mode == 'status' else ('Select', GLib.Variant('(s)', (mode,)))
    try:
        reply = bus.call_sync(BUS_NAME, BUS_PATH, BUS_NAME, method, args, None,
                              Gio.DBusCallFlags.NO_AUTO_START, 10000, None)
    except GLib.Error as error:
        absent = (Gio.DBusError.SERVICE_UNKNOWN, Gio.DBusError.NAME_HAS_NO_OWNER)
        if any(error.matches(Gio.dbus_error_quark(), code) for code in absent):
            raise RuntimeError('the room controller is not running') from error
        raise RuntimeError(error.message) from error
    if mode == 'status':
        print(reply.unpack()[0])


def main():
    choices = {'run': 'run the controller in this terminal', 'status': 'show both outputs', **MODES}
    parser = argparse.ArgumentParser(
        prog='govee-room', description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='\n'.join(f'  {name:9s} {text}' for name, text in choices.items()))
    parser.add_argument('command', choices=choices, metavar='command', help='see the list below')
    parser.add_argument('--config', type=Path, default=DEFAULT_CONFIG, help='processing profile for `run`')
    args = parser.parse_args()
    try:
        if args.command == 'run':
            serve(args.config)
        else:
            call(args.command)
    except (ImportError, OSError, RuntimeError, argparse.ArgumentTypeError, subprocess.SubprocessError) as error:
        sys.exit(f'Room controller: {error}')
    except Exception as error:  # GLib.Error exists only after the desktop libraries load.
        if type(error).__module__.startswith('gi.'):
            sys.exit(f'Room controller: {error}')
        raise


if __name__ == '__main__':
    main()
