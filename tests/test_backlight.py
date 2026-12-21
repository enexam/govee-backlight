import base64
import errno
import json
import stat
import tempfile
import unittest
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from functools import reduce
from io import StringIO
from operator import xor
from pathlib import Path
from unittest.mock import Mock, patch

from govee_backlight import backlight, preset
from govee_backlight.backlight import Strip, b4, command, private_ip, status_power
from govee_backlight.processing import (
    EDGE_SLOTS,
    HEIGHT,
    WIDTH,
    AdaptiveColors,
    Profile,
    letterbox,
    sample_colors,
)


def packet_data(wire):
    msg = json.loads(wire)['msg']
    if msg['cmd'] != 'razer':
        raise ValueError('unexpected wire command')
    return base64.b64decode(msg['data']['pt'], validate=True)


class TransportTests(unittest.TestCase):
    def test_mode_frames(self):
        self.assertEqual(packet_data(command(0xB1, b'\x01')).hex(), 'bb0001b1010a')
        self.assertEqual(packet_data(command(0xB1, b'\x00')).hex(), 'bb0001b1000b')

    def test_b4_layout(self):
        expected = [(i, 255 - i, 13) for i in range(33)]
        frame = packet_data(b4(expected))
        self.assertEqual(len(frame), 139)
        self.assertEqual(frame[:6], bytes.fromhex('bb0086b40021'))
        self.assertEqual(reduce(xor, frame), 0)
        records = list(zip(*[iter(frame[6:-1])] * 4, strict=True))
        self.assertEqual([record[:3] for record in records], expected)
        self.assertEqual([i for i, record in enumerate(records, 1) if record[3] == 2], [6, 17, 22])

    def test_status_and_local_destination(self):
        self.assertIs(status_power(b'{"msg":{"cmd":"devStatus","data":{"onOff":1}}}'), True)
        self.assertIs(status_power(b'{"msg":{"cmd":"devStatus","data":{"onOff":0}}}'), False)
        self.assertIsNone(status_power(b'{"msg":{"cmd":"devStatus","data":{"onOff":2}}}'))
        self.assertIsNone(status_power(b'{"msg":{"cmd":"scan","data":{"onOff":1}}}'))
        self.assertIsNone(status_power(b'not JSON'))
        self.assertEqual(private_ip('10.0.0.2'), '10.0.0.2')


class DiscoveryTests(unittest.TestCase):
    def test_parse_selection_and_private_address(self):
        def payload(ip, device='b', sku='H6609'):
            return json.dumps({'msg': {'cmd': 'scan', 'data': {'ip': ip, 'sku': sku, 'device': device}}})
        self.assertEqual(backlight.scan_device(payload('10.0.0.2')), ('b', '10.0.0.2'))
        self.assertIsNone(backlight.scan_device(payload('8.8.8.8')))
        self.assertIsNone(backlight.scan_device(payload('10.0.0.2', sku='other')))
        self.assertIsNone(backlight.scan_device(payload('10.0.0.2'), 'a'))
        self.assertIsNone(backlight.scan_device('invalid'))
        self.assertEqual(backlight.select_device({('b', '10.0.0.2'), ('a', '10.0.0.3')}), ('a', '10.0.0.3'))

    def test_address_override_skips_discovery(self):
        with patch.object(backlight.socket, 'socket'):
            strip = Strip('10.0.0.2', 'pinned')
            self.assertFalse(strip.discovering)
            self.assertEqual(strip.address, ('10.0.0.2', 4003))
            strip.close()

    def test_cli_address_overrides_environment_and_discovery(self):
        with patch.dict(backlight.os.environ, {'GOVEE_STRIP_IP': '10.0.0.2'}, clear=True):
            with patch.object(backlight.sys, 'argv', ['backlight', '--strip', '10.0.0.3']):
                self.assertEqual(backlight.get_args().strip, '10.0.0.3')
            with patch.object(backlight.sys, 'argv', ['backlight']):
                self.assertEqual(backlight.get_args().strip, '10.0.0.2')
        with patch.dict(backlight.os.environ, {}, clear=True):
            with patch.object(backlight.sys, 'argv', ['backlight']):
                self.assertIsNone(backlight.get_args().strip)

    def test_five_minute_silence(self):
        self.assertFalse(backlight.status_silent(299.9, 0))
        self.assertTrue(backlight.status_silent(300, 0))


class StripPresenceTests(unittest.TestCase):
    def setUp(self):
        self.control = Mock()
        self.status = Mock()
        self.status.recvfrom.side_effect = BlockingIOError
        with patch.object(backlight.socket, 'socket', side_effect=[self.control, self.status]):
            self.strip = Strip('10.0.0.2')

    def test_probes_only_configured_strip_and_ignores_other_replies(self):
        self.assertIsNone(self.strip.poll(0))
        self.status.bind.assert_called_once_with(('', 4002))
        self.status.sendto.assert_called_once_with(backlight.STATUS_QUERY, self.strip.address)
        off = b'{"msg":{"cmd":"devStatus","data":{"onOff":0}}}'
        self.status.recvfrom.side_effect = [(off, ('10.0.0.8', 4003)), BlockingIOError]
        self.assertIsNone(self.strip.poll(.25))
        self.status.recvfrom.side_effect = [(off, self.strip.address), BlockingIOError]
        self.assertTrue(self.strip.still_online(.5))
        self.assertIsNone(self.strip.lost)
        self.control.sendto.assert_not_called()

    def test_single_reply_never_releases_a_running_stream(self):
        with patch.object(self.strip, 'poll', side_effect=['off', 'off', 'on', 'missed', 'missed', 'missed']):
            self.assertEqual([self.strip.still_online(t) for t in range(6)],
                             [True, False, True, True, True, False])
        self.assertEqual(self.strip.lost, '3 consecutive devStatus replies missed')

    def test_firewall_reject_stays_transient(self):
        for code in (errno.EPERM, errno.EACCES):
            self.assertIn(code, backlight.NETWORK_ERRORS)

    def test_missed_replies_never_pause_or_release_a_stream(self):
        action = backlight.stream_action
        self.assertEqual(action(True, 0, 0, False), 'on')
        self.assertEqual(action(True, 0, 0, True), 'resume')
        self.assertEqual(action(False, 0, 3, False), 'unreachable')
        self.assertEqual(action(False, 0, 40, False), 'unreachable')
        self.assertEqual(action(False, 2, 0, False), 'pause')
        self.assertEqual(action(False, 2, 0, True), 'paused')

    def test_misses_must_be_consecutive(self):
        with patch.object(self.strip, 'poll', side_effect=['missed', None, 'on', 'missed', 'missed', 'missed']):
            self.assertEqual([self.strip.still_online(t) for t in range(6)],
                             [True, True, True, True, True, False])

    def test_late_power_on_starts_a_fresh_silence_timeout(self):
        self.strip.last_reply = 0
        run = Mock(stopped=False)
        glib = Mock()
        tick = None

        def register(_ms, callback):
            nonlocal tick
            tick = callback
            return 1

        def loop():
            assert tick is not None
            for _ in range(5):
                if not tick():
                    break

        glib.timeout_add.side_effect = register
        run.loop.run.side_effect = loop
        with (patch.object(backlight, 'GLib', glib, create=True),
              patch.object(backlight.time, 'monotonic', side_effect=[0, 0, 2, 20, 60, 600]),
              patch.object(self.strip, 'poll', side_effect=['off', 'missed', None, 'off', 'on']) as poll):
            self.strip.check(run, wait=True)
        poll.assert_called_with(600)
        self.assertFalse(backlight.status_silent(600, self.strip.last_reply))
        self.assertFalse(backlight.status_silent(899.9, self.strip.last_reply))
        self.assertTrue(backlight.status_silent(900, self.strip.last_reply))
        run.loop.quit.assert_called_once()
        glib.MainContext.default().find_source_by_id.return_value.destroy.assert_called_once()
        self.control.sendto.assert_not_called()

    def test_manual_readiness_stays_bounded(self):
        run = Mock(stopped=False)
        with (patch.object(backlight.time, 'monotonic', side_effect=[0, 5]),
              patch.object(self.strip, 'poll', return_value='off'),
              self.assertRaisesRegex(RuntimeError, 'off or unreachable')):
            self.strip.check(run)
        self.control.sendto.assert_not_called()

    def test_probe_recovers_after_network_is_unreachable(self):
        self.status.sendto.side_effect = [OSError(errno.ENETUNREACH, 'no route'), None]
        self.assertEqual(self.strip.poll(0), 'missed')
        self.assertIsNone(self.strip.poll(1))
        self.assertIsNone(self.strip.poll(2))
        on = b'{"msg":{"cmd":"devStatus","data":{"onOff":1}}}'
        self.status.recvfrom.side_effect = [(on, self.strip.address)]
        self.assertEqual(self.strip.poll(2.25), 'on')
        self.assertEqual(self.status.sendto.call_count, 2)

    def test_probe_retries_after_response_timeout(self):
        self.assertIsNone(self.strip.poll(0))
        self.assertEqual(self.strip.poll(.75), 'missed')
        self.assertIsNone(self.strip.poll(1))
        self.assertIsNone(self.strip.poll(2))
        self.assertEqual(self.status.sendto.call_count, 2)


class SamplerTests(unittest.TestCase):
    def test_padded_frame_with_offset(self):
        row = bytes((5, 25, 80, 255)) * WIDTH + bytes(24)
        self.assertEqual(sample_colors(bytes(12) + row * HEIGHT, len(row), 12), [(5, 25, 80)] * 33)

    def test_slot_layout_covers_exactly_three_shared_corners(self):
        self.assertEqual([len(edge) for edge in EDGE_SLOTS.values()], [12, 6, 12, 6])
        counts = Counter(slot for edge in EDGE_SLOTS.values() for slot in edge)
        self.assertEqual(set(counts), set(range(1, 34)))
        self.assertEqual({slot: count for slot, count in counts.items() if count > 1}, {6: 2, 17: 2, 22: 2})
        self.assertEqual((EDGE_SLOTS['bottom'][0], EDGE_SLOTS['left'][-1]), (33, 1))

    def test_left_right_and_top_bottom(self):
        lr = bytes((255, 0, 0, 0)) * (WIDTH // 2) + bytes((0, 0, 255, 0)) * (WIDTH // 2)
        colors = sample_colors(lr * HEIGHT, WIDTH * 4)
        self.assertEqual(colors, [(255, 0, 0)] * 11 + [(0, 0, 255)] * 16 + [(255, 0, 0)] * 6)
        tb = bytes((0, 255, 0, 0)) * (WIDTH * HEIGHT // 2) + bytes((255, 0, 255, 0)) * (WIDTH * HEIGHT // 2)
        colors = sample_colors(tb, WIDTH * 4)
        self.assertEqual(colors, [(255, 0, 255)] * 3 + [(0, 255, 0)] * 16 + [(255, 0, 255)] * 14)

    def test_side_offsets_adjust_opposite_edges_independently(self):
        tb = bytes((0, 255, 0, 0)) * (WIDTH * HEIGHT // 2) + bytes((255, 0, 255, 0)) * (WIDTH * HEIGHT // 2)
        base = sample_colors(tb, WIDTH * 4)
        adjusted = sample_colors(tb, WIDTH * 4, left_y=-.12, right_y=.10)
        self.assertGreater(adjusted[2][1], base[2][1])
        self.assertGreater(adjusted[18][0], base[18][0])
        self.assertEqual((adjusted[11], adjusted[26]), (base[11], base[26]))

    def test_top_bottom_offsets_adjust_the_horizontal_center(self):
        lr = bytes((255, 0, 0, 0)) * (WIDTH // 2) + bytes((0, 0, 255, 0)) * (WIDTH // 2)
        base = sample_colors(lr * HEIGHT, WIDTH * 4)
        adjusted = sample_colors(lr * HEIGHT, WIDTH * 4, top_x=.06, bottom_x=.06)
        self.assertLess(adjusted[10][0], base[10][0])
        self.assertLess(adjusted[27][0], base[27][0])
        self.assertEqual((adjusted[4], adjusted[19]), (base[4], base[19]))

    def test_short_frame_refused(self):
        with self.assertRaisesRegex(RuntimeError, 'frame stride or size'):
            sample_colors(bytes(17), WIDTH * 4)


def solid(rgb):
    return bytes((*rgb, 0)) * WIDTH * HEIGHT


class FilterTests(unittest.TestCase):
    def test_fast_cuts_and_black_do_not_lag(self):
        processor = AdaptiveColors(Profile(brightness=1, saturation=1, gamma=1, black_hold_ms=0))
        for i, color in enumerate(((200, 0, 0), (0, 0, 200), (0, 0, 0))):
            self.assertEqual(processor.apply(solid(color), WIDTH * 4, 0, i / 24), (color,) * 33)

    def test_isolated_black_frame_is_held(self):
        processor = AdaptiveColors(Profile(brightness=1, saturation=1, gamma=1, smoothing_ms=0))
        bright = (200, 40, 40)
        self.assertEqual(processor.apply(solid(bright), WIDTH * 4, 0, 0), (bright,) * 33)
        self.assertEqual(processor.apply(solid((0, 0, 0)), WIDTH * 4, 0, .04), (bright,) * 33)
        self.assertEqual(processor.black_holds, 1)
        self.assertEqual(processor.apply(solid(bright), WIDTH * 4, 0, .08), (bright,) * 33)

    def test_real_black_arrives_after_the_hold(self):
        processor = AdaptiveColors(Profile(brightness=1, saturation=1, gamma=1, smoothing_ms=0))
        bright = (200, 40, 40)
        processor.apply(solid(bright), WIDTH * 4, 0, 0)
        self.assertEqual(processor.apply(solid((0, 0, 0)), WIDTH * 4, 0, .1), (bright,) * 33)
        self.assertEqual(processor.apply(solid((0, 0, 0)), WIDTH * 4, 0, .3), ((0, 0, 0),) * 33)
        # An already dark output is never held.
        self.assertEqual(processor.apply(solid((0, 0, 0)), WIDTH * 4, 0, .35), ((0, 0, 0),) * 33)

    def test_small_changes_are_smoothed(self):
        processor = AdaptiveColors(Profile(brightness=1, saturation=1, gamma=1, smoothing_ms=100))
        processor.apply(solid((30, 30, 30)), WIDTH * 4, 0, 0)
        frame = solid((50, 50, 50))
        self.assertEqual(processor.apply(frame, WIDTH * 4, 0, .05)[0], (38, 38, 38))

    def test_letterbox_needs_stable_symmetric_bars(self):
        black = bytes(WIDTH * 4 * 8)
        frame = black + bytes((120, 50, 85, 0)) * WIDTH * (HEIGHT - 16) + black
        self.assertEqual(letterbox(frame, WIDTH * 4, 0), 8)
        self.assertIsNone(letterbox(solid((0, 0, 0)), WIDTH * 4, 0))
        processor = AdaptiveColors(Profile(brightness=1, saturation=1, gamma=1, smoothing_ms=0))
        self.assertEqual(processor.apply(frame, WIDTH * 4, 0, 0)[11], (0, 0, 0))
        for t in (.2, .4, .6):
            out = processor.apply(frame, WIDTH * 4, 0, t)
        self.assertEqual(out[11], (120, 50, 85))

    def test_profile_defaults_and_validation(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'profile.toml'
            self.assertEqual(Profile.load(path), Profile())
            path.write_text('fps = 16\nblack_bars = false\n')
            self.assertEqual(Profile.load(path), Profile(fps=16, black_bars=False))
            path.write_text('fps = 240\n')
            with self.assertRaisesRegex(RuntimeError, 'fps must be 10–60'):
                Profile.load(path)
            path.write_text('black_hold_ms = 2000\n')
            with self.assertRaisesRegex(RuntimeError, 'black_hold_ms must be 0–1000'):
                Profile.load(path)
            # Change gating is gone: colors stream at the profile rate.
            path.write_text('send_threshold = 3\n')
            with self.assertRaisesRegex(RuntimeError, 'unknown settings: send_threshold'):
                Profile.load(path)


class PresetTests(unittest.TestCase):
    def test_written_profile_reloads_with_preset_values(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'profile.toml'
            path.write_text('left_y_offset = 0.1\nblack_bars = false\nsmoothing_ms = 120\n')
            start = Profile.load(path)
            preset.write(path, preset.render(start, 'balanced'))
            loaded = Profile.load(path)
        brightness, saturation, gamma, _note = preset.PRESETS['balanced']
        self.assertEqual((loaded.brightness, loaded.saturation, loaded.gamma),
                         (brightness, saturation, gamma))
        # A preset switch keeps the layout offsets and the other settings.
        self.assertEqual(loaded, replace(start, brightness=brightness, saturation=saturation, gamma=gamma))

    def test_balanced_preset_is_the_built_in_default(self):
        defaults = Profile()
        self.assertEqual(preset.PRESETS['balanced'][:3],
                         (defaults.brightness, defaults.saturation, defaults.gamma))

    def test_every_preset_stays_inside_the_validated_ranges(self):
        for name in preset.PRESETS:
            with self.subTest(preset=name), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / 'profile.toml'
                preset.write(path, preset.render(Profile(), name))
                loaded = Profile.load(path)
                self.assertEqual((loaded.brightness, loaded.saturation, loaded.gamma),
                                 preset.PRESETS[name][:3])

    def test_show_and_unknown_preset(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'profile.toml'
            preset.write(path, preset.render(Profile(), 'deep'))
            with redirect_stdout(StringIO()) as shown:
                self.assertEqual(preset.main(['show', '--config', str(path)]), 0)
        marked = [line for line in shown.getvalue().splitlines() if line.startswith('*')]
        self.assertEqual(len(marked), 1)
        self.assertIn('deep', marked[0])
        with self.assertRaises(SystemExit), redirect_stderr(StringIO()):
            preset.main(['brighter'])

    def test_cycle_writes_each_preset_in_order(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'profile.toml'
            with patch.object(preset, 'restart', return_value=True), \
                    patch.object(preset.time, 'sleep') as pause, \
                    redirect_stdout(StringIO()) as printed:
                self.assertEqual(preset.main(['--cycle', '5', '--rounds', '1',
                                              '--config', str(path)]), 0)
            applied = Profile.load(path)
        text = printed.getvalue()
        positions = [text.index(f'Preset {name}') for name in ('previous', 'balanced', 'deep')]
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(pause.call_count, 3)
        self.assertEqual((applied.brightness, applied.saturation, applied.gamma),
                         preset.PRESETS['deep'][:3])

    def test_cycle_needs_an_interval_and_no_preset(self):
        for argv in (['--cycle', '5', 'balanced'], [], ['--rounds', '2'], ['--cycle', '1']):
            with self.subTest(argv=argv), self.assertRaises(SystemExit), redirect_stderr(StringIO()):
                preset.main(argv)


class PortalStateTests(unittest.TestCase):
    def test_private_restore_token_and_rotation(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder) / 'state'
            token = directory / 'portal-token'
            with patch.multiple(backlight, STATE_DIR=directory, TOKEN_PATH=token):
                self.assertIsNone(backlight.read_token())
                backlight.save_token('initial-token')
                self.assertEqual(backlight.read_token(), 'initial-token')
                backlight.save_token('replacement-token')
                self.assertEqual(backlight.read_token(), 'replacement-token')
                self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(token.stat().st_mode), 0o600)
                self.assertEqual(list(directory.iterdir()), [token])


if __name__ == '__main__':
    unittest.main()
