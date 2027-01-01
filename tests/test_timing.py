import json
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from govee_backlight import backlight, timing


class TimingTests(unittest.TestCase):
    def run_pass(self, mode):
        now = 100.0
        log = Mock()
        writes = []

        def sender(name):
            def send(color):
                nonlocal now
                writes.append((name, color, now))
                now += .001  # Demonstrate dispatch times are measured per call, not copied from the cue.

            return send

        direct = ('govee', 'gpu', 'motherboard') if mode == 'direct' else ()
        sequence = timing.TimingPass(mode, sender('display_request'), tuple((n, sender(n)) for n in direct),
                                     clock=lambda: now, log=log)
        sequence.tick()
        self.assertEqual(writes, [])
        sequence.start()
        for at in timing.EDGES:
            now = 100 + at - .001
            count = len(writes)
            sequence.tick()
            self.assertEqual(len(writes), count)
            now = 100 + at + .005
            sequence.tick()
        now = 100 + timing.DURATION
        sequence.tick()
        sequence.tick()
        records = [json.loads(c.args[0]) for c in log.call_args_list]
        self.assertEqual(records[0]['trial_delay_ms'], 0)
        self.assertEqual(records[-1], {'type': 'complete', 'mode': mode, 'events': 8})
        records = [r for r in records if r['type'] == 'dispatch']
        self.assertEqual(len(records), len(timing.EDGES) * (1 + len(direct)))
        for index, (entry, (name, color, sent)) in enumerate(zip(records, writes, strict=True)):
            event = index // (1 + len(direct))
            self.assertEqual(entry['event'], event)
            self.assertEqual(entry['scheduled'], 100 + timing.EDGES[event])
            self.assertEqual(entry['monotonic'], sent)
            self.assertEqual(entry['output'], name)
            self.assertEqual(color, timing.ON if event % 2 else timing.BLACK)
        return [r['scheduled'] for r in records if r['output'] == 'display_request']

    def test_comparable_passes_and_no_hardware_cues_in_capture(self):
        self.assertEqual(self.run_pass('direct'), self.run_pass('capture'))

    def test_late_event_is_not_replayed_as_a_burst(self):
        clock, output = Mock(side_effect=[0, 0, 0, 5]), Mock()
        sequence = timing.TimingPass('sample', output, clock=clock, log=Mock())
        sequence.start()
        sequence.tick()
        with self.assertRaisesRegex(RuntimeError, 'event 1'):
            sequence.tick()
        output.assert_called_once_with(timing.BLACK)

    @patch.object(timing.time, 'monotonic', side_effect=[1, 1.02, 1.045, 1.05, 2, 3, 4])
    def test_strip_keepalive_and_off_switch(self, clock):
        strip = Mock()
        strip.poll.side_effect = [None, None, 'off', 'missed', 'off', 'off']
        stream = timing.DirectStrip(strip)
        stream.edge(timing.ON)
        for _ in range(4):
            stream.tick()
        self.assertEqual(strip.send.call_args_list, [call([timing.ON] * 33)] * 3)
        stream.tick()
        with self.assertRaisesRegex(RuntimeError, 'switched off'):
            stream.tick()

    def test_capture_does_not_prepare_openrgb_and_releases_portal_before_service_restart(self):
        run = Mock(stopped=False)
        portal = Mock()
        portal.open.return_value = (123, 'target-object=456')
        events = []
        profile = backlight.Profile(fps=16, black_hold_ms=225)
        with (patch.object(backlight.Profile, 'load', return_value=profile),
              patch.object(backlight, 'Portal', return_value=portal),
              patch.object(timing.os, 'close', side_effect=lambda _: events.append('fd closed')),
              patch.object(timing.preview, 'acquire_preview_lock'),
              patch.object(timing.preview, 'pause_service') as pause,
              patch.object(timing.preview, 'open_strip') as strip,
              patch.object(timing, 'setup_direct') as direct,
              patch.object(timing, 'run_window', side_effect=RuntimeError('test interruption')) as window):
            pause.side_effect = lambda stack, _: stack.callback(events.append, 'service restarted')
            def open_strip(stack):
                stack.callback(events.append, 'strip released')
                return Mock()

            strip.side_effect = open_strip
            portal.close.side_effect = lambda: events.append('portal closed')
            with self.assertRaisesRegex(RuntimeError, 'test interruption'), ExitStack() as stack:
                timing.run_hardware_pass(stack, run, 'capture', None, None, None)
        portal.open.assert_called_once_with(False, None)
        direct.assert_not_called()
        self.assertEqual(window.call_args.kwargs['outputs'], ())
        self.assertIs(window.call_args.kwargs['profile'], profile)
        self.assertEqual(events, ['strip released', 'fd closed', 'portal closed', 'service restarted'])

    @patch.object(backlight, 'capture')
    def test_capture_fallback_forwards_readiness_callback_and_effective_profile(self, capture):
        ready = Mock()
        profile = backlight.Profile()

        def capture_or_fallback(_run, _remote, _strip, _seconds, active, on_ready, on_colors=None, processor=None):
            if active.limit_source_fps:
                raise backlight.SourceNegotiationError('not-negotiated')
            on_ready(active)

        capture.side_effect = capture_or_fallback
        backlight.capture_with_fallback(SimpleNamespace(stopped=False), (1, 'test'), Mock(), 120, profile, on_ready=ready)
        self.assertEqual(capture.call_count, 2)
        self.assertFalse(ready.call_args.args[0].limit_source_fps)
        self.assertEqual(ready.call_args.args[0].fps, profile.fps)
