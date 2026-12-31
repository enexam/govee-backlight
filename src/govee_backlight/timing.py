"""Phone timing passes for the existing lighting preview."""

import json
import os
import signal
import time
from contextlib import ExitStack
from dataclasses import asdict

from . import backlight, preview

BLACK = preview.BLACK
ON = (160, 48, 30)
# ID 0 is an unscored black lead-in; 1–8 are the same alternating edges in both passes.
EDGES = (0, 4, 6.2, 9.1, 11.5, 14.5, 16.6, 19.3, 21.65)
DURATION = 25
IDLE_LIMIT = 120


class TimingPass:
    def __init__(self, mode, display, outputs=(), *, clock=time.monotonic, log=print):
        self.mode, self.display, self.outputs = mode, display, outputs
        self.clock, self.log = clock, log
        self.started = None
        self.event = 0
        self.complete = False

    def record(self, **fields):
        self.log(json.dumps({'mode': self.mode, **fields}), flush=True)

    def start(self):
        self.started = self.clock()
        self.record(type='start', monotonic=self.started, trial_delay_ms=0)

    def tick(self):
        if self.started is None or self.complete:
            return
        elapsed = self.clock() - self.started
        if self.event < len(EDGES) and elapsed >= EDGES[self.event]:
            at = self.started + EDGES[self.event]
            if elapsed - EDGES[self.event] > .25:
                raise RuntimeError(f'Missed timing deadline for event {self.event}. Repeat the pass.')
            color = ON if self.event % 2 else BLACK
            records = []
            # Record each call's start before doing any log I/O on this edge.
            try:
                for name, send in (('display_request', self.display), *self.outputs):
                    sent = self.clock()
                    send(color)
                    records.append((name, sent))
            finally:
                for name, sent in records:
                    self.record(type='dispatch', event=self.event, edge='on' if color == ON else 'off',
                                output=name, scheduled=at, monotonic=sent)
            self.event += 1
        if elapsed >= DURATION:
            self.complete = True
            self.record(type='complete', events=self.event - 1)


class DirectStrip:
    def __init__(self, strip):
        self.strip = strip
        self.color = BLACK
        self.next_send = None
        self.off = 0

    def edge(self, color):
        self.strip.send([color] * 33)
        self.color = color
        self.next_send = time.monotonic() + 1 / preview.FPS

    def tick(self):
        now = time.monotonic()
        status = self.strip.poll(now)
        if status == 'off':
            self.off += 1
            if self.off >= backlight.OFFLINE_MAX_REPLIES:
                raise RuntimeError('The strip switched off. Repeat the direct pass with the strip on.')
        elif status in ('on', 'missed'):
            self.off = 0
        if self.next_send is not None and now >= self.next_send:
            self.strip.send([self.color] * 33)
            self.next_send = max(now, self.next_send + 1 / preview.FPS)


class TimingWindow:
    def __init__(self, Gtk, Gdk, run, mode, outputs, *, stream=None):
        self.run = run
        self.mode = mode
        self.stream = stream
        self.ready = mode != 'capture'
        self.color = BLACK
        self.sequence = TimingPass(mode, self.show_edge, outputs)
        self.window = Gtk.Window(title=f'Lighting timing test · {mode.capitalize()}')
        self.window.set_default_size(420, 230)
        self.window.connect('close-request', self.close)
        keys = Gtk.EventControllerKey()
        keys.connect('key-pressed', self.key_pressed, Gdk)
        self.window.add_controller(keys)

        overlay = Gtk.Overlay()
        self.canvas = Gtk.DrawingArea()
        self.canvas.set_draw_func(self.draw)
        overlay.set_child(self.canvas)
        controls = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        controls.set_halign(Gtk.Align.CENTER)
        controls.set_valign(Gtk.Align.CENTER)
        controls.add_css_class('timing-controls')
        self.label = Gtk.Label()
        controls.append(self.label)
        self.button = Gtk.Button(label='Enter fullscreen')
        self.button.connect('clicked', self.activate)
        controls.append(self.button)
        stop = Gtk.Button(label='Stop and restore' if mode != 'sample' else 'Stop sample')
        stop.connect('clicked', self.close)
        controls.append(stop)
        overlay.add_overlay(controls)
        css = Gtk.CssProvider()
        css.load_from_data(b'.timing-controls { background: #171717; color: white; padding: 10px; }')
        Gtk.StyleContext.add_provider_for_display(self.window.get_display(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.window.set_child(overlay)
        self.window.connect('notify::fullscreened', self.fullscreen_changed)
        self.update_status()

    def update_status(self):
        if self.sequence.started is not None:
            self.label.set_text(f'{self.mode.capitalize()} · Recording steps')
            self.button.set_visible(False)
        elif not self.window.is_fullscreen():
            self.button.set_visible(True)
            self.label.set_text('Move this window to the test monitor')
            self.button.set_label('Enter fullscreen')
        elif not self.ready:
            self.label.set_text('Waiting for the first capture frame…')
            self.button.set_visible(False)
        else:
            self.label.set_text('Start your phone recording first')
            self.button.set_label('Start timing pass (25 s)')
            self.button.set_visible(True)

    def fullscreen_changed(self, *_):
        self.update_status()
        if self.sequence.started is not None and not self.window.is_fullscreen():
            self.run.stop('Fullscreen ended; timing pass interrupted.')

    def activate(self, *_):
        if not self.window.is_fullscreen():
            self.window.fullscreen()
        elif self.ready and self.sequence.started is None:
            try:
                if self.stream is not None:
                    self.stream.strip.enable()
                self.sequence.start()
                self.update_status()
            except Exception as error:
                self.run.fail(str(error))

    def capture_ready(self, profile):
        self.sequence.record(type='capture_profile', outputs=['govee'], processing=asdict(profile))
        self.ready = True
        self.update_status()

    def key_pressed(self, _controller, key, _code, _state, Gdk):
        if key in (Gdk.KEY_Escape, Gdk.KEY_q, Gdk.KEY_Q):
            self.close()
            return True
        return False

    def close(self, *_):
        self.run.stop('Stopped from the timing window.')
        return True

    def show_edge(self, color):
        self.color = color
        self.canvas.queue_draw()

    def draw(self, _canvas, ctx, width, height):
        r, g, b = (c / 255 for c in self.color)
        ctx.set_source_rgb(r, g, b)
        ctx.paint()
        if not self.window.is_fullscreen():
            return
        ctx.rectangle(.70 * width, .44 * height, .14 * width, .12 * height)
        ctx.set_source_rgb(*((.9, .76, .68) if self.color == ON else BLACK))
        ctx.fill_preserve()
        ctx.set_source_rgb(.4, .4, .4)
        ctx.set_line_width(2)
        ctx.stroke()

    def tick(self, expires, captured_strip):
        try:
            if self.sequence.started is None and time.monotonic() >= expires:
                self.run.stop('No timing pass started within two minutes.')
            if captured_strip is not None and captured_strip.off >= backlight.OFFLINE_MAX_REPLIES:
                raise RuntimeError('The strip switched off. Repeat the capture pass with the strip on.')
            if not self.run.stopped:
                self.sequence.tick()
                if self.sequence.complete:
                    self.run.stop('Timing pass complete.')
                elif self.stream is not None:
                    self.stream.tick()
        except Exception as error:  # Keep a callback error from leaving lights in test mode.
            self.run.fail(str(error))
        return not self.run.stopped


def initialize_display():
    import gi
    gi.require_version('Gtk', '4.0')
    gi.require_version('Gdk', '4.0')
    gi.require_foreign('cairo')
    from gi.repository import Gdk, Gtk

    if not Gtk.init_check():
        raise RuntimeError('No graphical display. Run the timing test on the KDE desktop.')
    return Gtk, Gdk


def setup_direct(stack, strip):
    from openrgb.utils import RGBColor

    preview.prepare_pc(stack)
    targets = {device.name: device for device in preview.discover_desktop(stack)}
    for device in targets.values():
        device.set_mode('Direct')
    stream = DirectStrip(strip)

    def writer(name):
        def send(color):
            targets[name].set_color(RGBColor(*preview.direct_color(name, color)), fast=True)

        return send

    gpu, board = preview.DEVICES
    return stream, (('govee', stream.edge), ('gpu', writer(gpu)), ('motherboard', writer(board)))


def run_timing(mode, config=None):
    Gtk, Gdk = initialize_display()
    backlight.initialize_gstreamer()
    try:
        with ExitStack() as stack:
            run = backlight.Run()
            stack.callback(run.close)
            hangup = backlight.GLibUnix.signal_add(backlight.GLib.PRIORITY_DEFAULT, signal.SIGHUP, run.on_signal)
            stack.callback(backlight.GLib.source_remove, hangup)
            if mode != 'sample':
                run_hardware_pass(stack, run, mode, config, Gtk, Gdk)
            else:
                run_window(stack, run, mode, Gtk, Gdk)
    except backlight.GLib.Error as error:
        raise RuntimeError(error.message) from error
    print('Timing test closed.' if mode == 'sample' else 'Timing test closed; normal lighting controls released.')


def run_hardware_pass(stack, run, mode, config, Gtk, Gdk):
    profile = backlight.Profile.load(config or backlight.DEFAULT_CONFIG) if mode == 'capture' else None
    preview.acquire_preview_lock(stack)
    # Close the capture and strip before the outer stack restores services.
    with ExitStack() as session:
        portal = backlight.Portal(run)
        session.callback(portal.close)
        portal.watch_lock(wait=False)
        if run.stopped:
            return
        remote = None
        if mode == 'capture':
            remote = portal.open(False, None)
            if remote is None:
                if not run.stopped:
                    run.stop('Monitor selection cancelled.')
                return
            session.callback(os.close, remote[0])
        preview.pause_service(stack, 'govee-backlight.service')
        strip = preview.open_strip(session)
        print('Checking strip power and LAN connectivity…', flush=True)
        strip.check(run)
        if run.stopped:
            return
        stream, outputs = setup_direct(stack, strip) if mode == 'direct' else (None, ())
        run_window(session, run, mode, Gtk, Gdk, stream=stream, outputs=outputs, remote=remote, strip=strip,
                   profile=profile)


def run_window(stack, run, mode, Gtk, Gdk, *, stream=None, outputs=(), remote=None, strip=None, profile=None):
    ui = TimingWindow(Gtk, Gdk, run, mode, outputs, stream=stream)
    stack.callback(ui.window.destroy)
    ui.window.present()
    expires = time.monotonic() + IDLE_LIMIT
    timer = backlight.GLib.timeout_add(5, ui.tick, expires, strip if remote is not None else None)

    def finish_window():
        if source := backlight.GLib.MainContext.default().find_source_by_id(timer):
            source.destroy()
        if ui.sequence.started is not None and not ui.sequence.complete:
            ui.sequence.record(type='incomplete', events=max(0, ui.sequence.event - 1))

    stack.callback(finish_window)
    if remote is not None:
        backlight.capture_with_fallback(run, remote, strip, IDLE_LIMIT + DURATION, profile, on_ready=ui.capture_ready)
    else:
        run.loop.run()
    if run.error is not None:
        raise RuntimeError(run.error)
