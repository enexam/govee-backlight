import unittest
from contextlib import ExitStack
from unittest.mock import Mock, call, patch

from govee_backlight import preview
from govee_backlight.lighting import WARM


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.strip = Mock()
        self.pc, self.fans = Mock(), Mock()
        self.session = self.uniform(0)

    @staticmethod
    def uniform(delay_ms):
        return preview.Preview(dict.fromkeys(preview.DEVICES, delay_ms))

    def write(self, name, color):
        {preview.GPU: self.pc, preview.BOARD: self.fans}[name](color)

    def tick(self, now, status=None):
        self.strip.poll.return_value = status
        self.session.tick(self.strip, self.write, now)

    def test_wait_for_power_then_keep_strip_streaming_without_rewriting_pc(self):
        self.tick(0)
        self.strip.send.assert_not_called()
        self.pc.assert_not_called()
        self.tick(1, 'on')
        self.tick(2, 'on')
        self.strip.enable.assert_called_once()
        self.assertEqual(self.strip.send.call_args_list, [call([WARM] * 33)] * 2)
        self.pc.assert_called_once_with((255, 255, 255))
        self.session.select('2', 3)
        self.tick(3)
        self.strip.send.assert_called_with([WARM] * 33)
        self.pc.assert_called_with((255, 171, 104))

    def test_confirm_power_switch_but_ignore_misses(self):
        self.tick(0, 'on')
        self.tick(2, 'off')
        self.tick(4, 'missed')
        self.tick(6, 'off')
        self.assertTrue(self.session.power)
        self.tick(8, 'off')
        self.pc.assert_called_with(preview.BLACK)
        self.assertEqual(self.strip.send.call_count, 4)
        self.session.select('3', 9)
        self.tick(10, 'missed')
        self.assertEqual(self.pc.call_count, 2)
        self.tick(12, 'on')
        self.assertEqual(self.strip.enable.call_count, 2)
        self.pc.assert_called_with(preview.scene('3', 3)[1])

    def test_alarm_returns_to_previous_scene_and_blackout_interrupts(self):
        self.session.select('4', 0)
        self.session.select('5', 1)
        self.tick(2, 'on')
        self.pc.assert_called_with((86, 0, 0))
        self.tick(4)
        self.assertEqual(self.session.key, '4')
        self.session.select('5', 8)
        self.tick(9)
        self.session.select('0', 9.01)
        self.tick(9.01)
        self.pc.assert_called_with(preview.BLACK)
        self.strip.send.assert_called_with([preview.BLACK] * 33)

    def test_three_synchronized_blinks_without_intermediate_frames(self):
        self.session.select('5', 0)
        for index in range(72):
            self.tick(index / 24, 'on')
            expected = (172, 0, 0) if index % 24 < 12 else preview.BLACK
            self.strip.send.assert_called_with([expected] * 33)
        self.assertEqual(self.strip.send.call_count, 72)
        self.assertEqual(self.pc.call_args_list, [call((86, 0, 0)), call(preview.BLACK)] * 3)
        self.tick(3)
        self.assertEqual(self.session.key, '1')

    def test_delayed_alarm_edges_including_return(self):
        self.session = self.uniform(150)
        self.tick(0, 'on')
        self.session.select('5', 1)
        self.session.adjust_delay('+')  # Applies only to the next alarm.
        self.assertEqual(set(self.session.delays_ms.values()), {175})
        for index in range(7):
            at = 1 + index / 2
            self.tick(at)
            self.session.flush_pc(self.write, at + .149)
            self.assertEqual(self.pc.call_count, index + 1)
            self.session.flush_pc(self.write, at + .150)
            self.assertEqual(self.pc.call_count, index + 2)
        self.assertEqual(self.pc.call_args_list, [call((255, 255, 255))]
                         + [call((86, 0, 0)), call(preview.BLACK)] * 3 + [call((255, 255, 255))])

    def test_calibrated_gpu_and_fan_delays_are_independent(self):
        self.session = preview.Preview()
        writes = []
        self.session.select('5', 0)
        self.strip.poll.return_value = 'on'
        for ms in range(3400):
            self.session.flush_pc(lambda name, color, ms=ms: writes.append((name, color, ms)), ms / 1000)
            if ms % 50 == 0:
                self.session.tick(self.strip, lambda name, color, ms=ms: writes.append((name, color, ms)), ms / 1000)
        for name, delay in ((preview.GPU, 302), (preview.BOARD, 273)):
            times = [ms for output, _, ms in writes if output == name]
            self.assertEqual(len(times), 7)
            for index, at in enumerate(times):
                self.assertAlmostEqual(at, index * 500 + delay, delta=1)

    def test_adjustment_keeps_the_gap_at_the_limits(self):
        self.session = preview.Preview()
        for key in '-' * 40 + '+' * 80:
            self.session.adjust_delay(key)
            self.assertEqual(self.session.delays_ms[preview.GPU] - self.session.delays_ms[preview.BOARD], 29)
            self.assertTrue(all(0 <= delay <= 750 for delay in self.session.delays_ms.values()))

    def test_switch_and_blackout_cancel_pending_blinks(self):
        for switch in (False, True):
            self.session = self.uniform(750)
            self.pc.reset_mock()
            self.tick(0, 'on')
            self.session.select('5', 1)
            self.tick(1, 'off' if switch else None)
            if not switch:
                self.session.select('0', 1.5)
            self.tick(1.5, 'off' if switch else None)
            self.session.flush_pc(self.write, 3)
            self.assertEqual(self.pc.call_args_list, [call((255, 255, 255)), call(preview.BLACK)])

    @patch('govee_backlight.preview.select.select', return_value=([], [], []))
    @patch('govee_backlight.preview.time.monotonic', side_effect=[1, 1.025, 1.025, 1.042])
    def test_pc_wakes_between_strip_frames(self, clock, wait):
        self.session.adjust_delay('+')
        self.session.select('5', 1)
        self.tick(1, 'on')
        self.pc.assert_not_called()
        self.assertFalse(self.session.wait_for_key(0, self.write, 1 + 1 / 24))
        self.assertAlmostEqual(wait.call_args_list[0].args[3], .025)
        self.pc.assert_called_once_with((86, 0, 0))
        self.strip.send.assert_called_once()

    def test_wall_brightness_applies_to_both_work_scenes_only(self):
        self.tick(0, 'on')
        for _ in range(3):
            self.session.adjust_wall('d')
        for now, key in ((1, '1'), (2, '2')):
            self.session.select(key, now)
            self.tick(now)
            self.strip.send.assert_called_with([(108, 72, 44)] * 33)
            self.pc.assert_called_with(preview.SCENES[key][2])
        self.session.select('4', 3)
        self.tick(3)
        self.strip.send.assert_called_with([(78, 6, 104)] * 33)

    def test_wall_brightness_stays_in_range(self):
        for key, percent in (('d', 10), ('b', 160)):
            for _ in range(30):
                self.session.adjust_wall(key)
            self.assertEqual(self.session.wall_percent, percent)
            self.assertTrue(all(0 < channel <= 255 for channel in preview.scale(WARM, percent)))

    def test_neon_is_steady_and_cuts_are_immediate(self):
        self.tick(0, 'on')
        self.session.select('4', .01)
        self.tick(.01)
        self.pc.assert_called_with((12, 1, 16))
        for now in (1, 4, 8, 12, 16):
            self.tick(now)
            self.strip.send.assert_called_with([(78, 6, 104)] * 33)
        self.assertEqual(self.pc.call_count, 2)

    def test_direct_mode_compensation_is_board_only(self):
        for rgb in [(86, 0, 0), (0, 86, 0), (12, 1, 16), preview.BLACK]:
            r, g, b = rgb
            self.assertEqual(preview.direct_color('ASRock X870 Pro RS', rgb), (g, r, b))
            self.assertEqual(preview.direct_color('ASRock Radeon RX 9070 XT Steel Legend', rgb), rgb)

    @patch('govee_backlight.preview.subprocess.run')
    @patch('govee_backlight.preview.subprocess.check_output', side_effect=['active', 'inactive'])
    def test_restore_only_active_services_after_error(self, show, run):
        with self.assertRaises(RuntimeError), ExitStack() as stack:
            preview.pause_service(stack, 'active.service')
            preview.pause_service(stack, 'inactive.service')
            raise RuntimeError('No hardware')
        self.assertEqual(run.call_args_list, [
            call(['systemctl', '--user', action, 'active.service'], check=True) for action in ('stop', 'start')
        ])


class DiscoveryTests(unittest.TestCase):
    @patch('govee_backlight.preview.time.sleep')
    def test_sdk_accepts_connections_before_controllers_appear(self, sleep):
        server = Mock()
        server.poll.return_value = None
        client = Mock(devices=[])
        gpu, board = Mock(), Mock()
        gpu.name, board.name = preview.DEVICES
        client.update.side_effect = lambda: client.devices.append((gpu, board)[len(client.devices)])
        self.assertEqual(preview.wait_for_devices(client, server, float('inf')), [gpu, board])
        self.assertEqual(sleep.call_count, 2)
        gpu.set_mode.assert_not_called()

    def test_detection_timeout_reports_empty_list(self):
        server = Mock()
        server.poll.return_value = None
        with self.assertRaisesRegex(RuntimeError, 'Found: no devices'):
            preview.wait_for_devices(Mock(devices=[]), server, 0)

    def test_server_exit_during_scan(self):
        server = Mock()
        server.poll.return_value = 1
        with self.assertRaisesRegex(RuntimeError, 'exited'):
            preview.wait_for_devices(Mock(devices=[]), server, float('inf'))
