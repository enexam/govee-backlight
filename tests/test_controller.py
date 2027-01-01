import errno
import threading
import time
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import Mock, patch

from govee_backlight import backlight, controller, preset
from govee_backlight.controller import Controller, Room, Wall
from govee_backlight.lighting import BLACK, BOARD, DEVICES, GPU, WARM
from govee_backlight.pc import DelayedOutputs, OpenRgbSession, PcLights
from govee_backlight.processing import Profile

WHITE = (255, 255, 255)
WARM_PC = (255, 171, 104)
RED = [(200, 0, 0)] * 33


class FakeStrip:
    def __init__(self):
        self.enabled = False
        self.replies = []
        self.sent = []
        self.enables = 0
        self.closed = False
        self.error = None

    def poll(self, _now):
        return self.replies.pop(0) if self.replies else None

    def enable(self):
        self.enabled = True
        self.enables += 1

    def send(self, colors):
        if self.error:
            raise self.error
        self.sent.append(colors[0])

    def close(self):
        self.closed = True
        self.closed_enabled = self.enabled


class FakePc:
    """Record released PC colors with the real delay rules."""

    state = "ready"

    def __init__(self):
        self.outputs = DelayedOutputs()

    def request(self, colors, now):
        for name, (color, delay) in colors.items():
            self.outputs.request(name, color, now + delay)
        self.outputs.release(now)

    def clear(self):
        self.outputs.clear()

    def resumed(self):
        self.was_resumed = True


class Quiet(unittest.TestCase):
    def setUp(self):
        output = redirect_stdout(StringIO())
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)


class ControllerTests(Quiet):
    def setUp(self):
        super().setUp()
        self.now = 0.0
        self.strips = []
        self.pc = FakePc()
        self.control = Controller(Wall(self.open_strip), self.pc, Profile(), clock=lambda: self.now)

    def open_strip(self):
        self.strips.append(FakeStrip())
        return self.strips[-1]

    @property
    def strip(self):
        return self.strips[-1]

    def tick(self, now, *replies):
        self.now = now
        if replies:
            if not self.strips:
                self.control.wall.poll(now)
            self.strip.replies.extend(replies)
        for _ in range(max(1, len(replies))):
            self.assertTrue(self.control.tick(), self.control.error)

    def pc_colors(self):
        return [self.pc.outputs.current.get(name) for name in DEVICES]

    def test_default_is_steady_warm_light_at_the_stream_rate(self):
        self.tick(0, "on")
        for frame in range(1, 25):
            self.tick(frame / 24 + 0.001)
        self.assertEqual(set(self.strip.sent), {WARM})
        self.assertGreaterEqual(len(self.strip.sent), 24)
        self.assertEqual(self.strip.enables, 1)
        self.assertEqual(self.pc_colors(), [WARM_PC, WARM_PC])

    def test_switch_off_needs_two_replies_and_survives_reconnect(self):
        self.tick(0, "on")
        self.tick(2, "off")
        self.tick(4, "missed")
        self.tick(6, "off")
        self.assertEqual(self.pc_colors(), [WARM_PC, WARM_PC])
        self.tick(8, "off")
        self.assertEqual(self.pc_colors(), [BLACK, BLACK])
        count = len(self.strip.sent)
        self.control.select("portal")
        self.control.resumed()
        self.tick(12)
        self.tick(13, "missed")
        self.assertEqual(self.pc_colors(), [BLACK, BLACK])
        self.assertEqual(len(self.strips), 2)
        self.assertEqual(self.strip.sent, [])
        self.assertEqual(len(self.strips[0].sent), count)
        self.tick(14, "on")
        self.assertEqual(self.strip.enables, 1)
        self.assertEqual(self.strip.sent, [(91, 112, 124)])
        self.assertEqual(self.pc_colors(), [(6, 8, 10)] * 2)

    def test_missed_replies_keep_both_outputs(self):
        self.tick(0, "on")
        self.tick(1, *["missed"] * 40)
        self.tick(2)
        self.assertEqual(self.strip.sent[-1], WARM)
        self.assertEqual(self.pc_colors(), [WARM_PC, WARM_PC])
        self.assertEqual(len(self.strips), 1)

    def test_silence_and_send_errors_rediscover_without_changing_the_pc(self):
        self.tick(0, "on")
        self.tick(300)
        self.assertTrue(self.strips[0].closed and self.strips[0].closed_enabled)
        self.tick(302)
        self.tick(303, "on")
        self.assertEqual(len(self.strips), 2)
        self.strip.error = OSError(errno.EPERM, "firewall reload")
        self.tick(304)
        self.assertTrue(self.strip.closed)
        self.assertFalse(self.strip.closed_enabled)
        self.tick(306)
        self.tick(307, "on")
        self.assertEqual((self.strip.enables, self.strip.sent), (1, [WARM]))
        self.assertEqual(self.pc_colors(), [WARM_PC, WARM_PC])

    def test_pc_works_without_the_strip_after_the_grace_period(self):
        self.tick(0)
        self.tick(14)
        self.assertEqual(self.pc_colors(), [None, None])
        self.tick(15)
        self.assertEqual(self.pc_colors(), [WARM_PC, WARM_PC])
        self.assertEqual(self.strip.sent, [])

    def test_strip_socket_failure_does_not_stop_the_pc(self):
        self.control.wall.open_strip = Mock(side_effect=OSError(errno.EADDRINUSE, "in use"))
        for now in (0, 10, 15, 20):
            self.tick(now)
        self.assertEqual(self.control.wall.open_strip.call_count, 2)
        self.assertEqual(self.pc_colors(), [WARM_PC, WARM_PC])

    def test_blackout_and_auto(self):
        self.tick(0, "on")
        self.control.select("blackout")
        self.assertEqual(self.strip.sent[-1], BLACK)
        self.assertEqual(self.pc_colors(), [BLACK, BLACK])
        self.control.on_colors(RED)  # A late frame cannot break a blackout.
        self.assertEqual(self.strip.sent[-1], BLACK)
        self.control.select("auto")
        self.assertEqual(self.strip.sent[-1], WARM)
        self.assertEqual(self.pc_colors(), [WARM_PC, WARM_PC])
        with self.assertRaises(ValueError):
            self.control.select("disco")

    def test_screen_colors_go_through_the_same_writer(self):
        self.tick(0, "on")
        self.control.select("screen")
        self.assertTrue(self.control.wants_capture())
        self.assertEqual(self.strip.sent[-1], WARM)  # Hold until the first frame.
        run = self.control.capture_run = Mock()
        self.control.capture_kind = 'screen'
        self.control.on_colors(RED)
        self.assertEqual(self.strip.sent[-1], RED[0])
        self.assertEqual(self.pc_colors(), [WHITE, WHITE])
        self.tick(2, "off", "off")
        run.stop.assert_not_called()  # The switch pauses colors, not the capture.
        self.assertEqual(self.pc_colors(), [BLACK, BLACK])
        self.tick(4, "on")
        self.assertEqual(self.strip.sent[-1], RED[0])
        self.control.select("work")
        self.tick(4.1)
        run.stop.assert_called_once()
        self.assertEqual(self.strip.sent[-1], WARM)

    def test_capture_waits_for_power_and_stops_after_the_share_is_closed(self):
        self.control.select("screen")
        self.tick(1)
        self.assertFalse(self.control.wants_capture())
        self.tick(2, "on")
        self.assertTrue(self.control.wants_capture())
        self.control.finish_capture('screen', Mock(locked=True), None)
        self.assertTrue(self.control.wants_capture())
        self.control.finish_capture('screen', Mock(locked=False), None)
        self.assertFalse(self.control.wants_capture())
        self.tick(3)
        self.assertEqual(self.strip.sent[-1], WARM)  # Never hold a stale picture.
        self.control.select("screen")
        self.assertTrue(self.control.wants_capture())

    def test_capture_failures_retry_then_wait_for_a_request(self):
        self.tick(0, "on")
        self.control.select("screen")
        for attempt in range(controller.CAPTURE_ATTEMPTS):
            self.now = attempt * 20
            self.assertTrue(self.control.wants_capture())
            self.control.finish_capture('screen', Mock(locked=False), "no frames")
            self.assertFalse(self.control.wants_capture())
        self.now = 1000
        self.assertFalse(self.control.wants_capture())

    def test_refused_grant_is_not_retried_and_status_clears(self):
        self.tick(0, 'on')
        self.control.select('screen')
        with patch.object(controller, 'Run', return_value=Mock(stopped=False, locked=False, error=None)), \
                patch.object(controller.backlight, 'GLib', Mock(Error=OSError), create=True), \
                patch.object(self.control, 'open_capture', side_effect=backlight.GrantError('refused')):
            self.control.watch_screen('screen')
        self.now = 1000
        self.assertFalse(self.control.wants_capture())
        self.assertIn('select screen or auto to try again', self.control.status())
        self.control.select('work')
        self.assertIn('Screen capture: off', self.control.status())

    def test_no_grant_never_opens_the_portal(self):
        run = Mock(stopped=True)
        with patch.object(controller, "read_token", return_value=None), patch.object(controller, "Portal") as portal:
            self.assertIsNone(self.control.open_capture(Mock(), run))
        portal.assert_not_called()
        run.stop.assert_called_once()

    def test_unexpected_error_ends_the_controller(self):
        with patch.object(self.control.wall, "poll", side_effect=ValueError("bug")):
            self.assertFalse(self.control.tick())
        self.assertEqual(self.control.error, "bug")


class RoomTests(unittest.TestCase):
    def test_alarm_edges_use_one_delay_per_output(self):
        room, outputs, edges = Room(), DelayedOutputs(), {name: [] for name in DEVICES}
        room.select("neon", 0)
        for name, (color, _) in room.colors(0, True, None)[1].items():
            outputs.request(name, color, 0)
        outputs.release(0)
        room.select("alarm", 1)
        wall_edges, last = [], None
        for ms in range(1000, 4500):
            wall, pc = room.colors(ms / 1000, True, None)
            if wall[0] != last:
                wall_edges.append(ms)
                last = wall[0]
            before = dict(outputs.current)
            for name, (color, delay) in pc.items():
                outputs.request(name, color, ms / 1000 + delay)
            outputs.release(ms / 1000)
            for name in DEVICES:
                if outputs.current[name] != before[name]:
                    edges[name].append(ms)
        self.assertEqual(wall_edges, [1000 + 500 * i for i in range(7)])
        for name, delay in ((GPU, 302), (BOARD, 273)):
            self.assertEqual(len(edges[name]), 7)
            for edge, at in zip(wall_edges, edges[name], strict=True):
                self.assertAlmostEqual(at - edge, delay, delta=1)
        self.assertEqual(room.mode, "neon")

    def test_switch_off_during_an_alarm_is_immediate(self):
        room = Room()
        room.select("alarm", 0)
        self.assertEqual(set(room.colors(0.1, False, None)[1].values()), {(BLACK, 0)})


class FakeSession:
    def __init__(self, devices=DEVICES, fail=None):
        self.devices, self.fail = list(devices), fail
        self.writes = []
        self.closed = False
        self.wrote = threading.Event()

    def check(self):
        if self.fail:
            raise RuntimeError(self.fail)

    def refresh(self):
        pass

    def missing(self):
        return [name for name in DEVICES if name not in self.devices]

    def write(self, name, color):
        self.writes.append((name, color, time.monotonic()))
        self.wrote.set()

    def close(self):
        self.closed = True


def sdk_device(name):
    device = Mock(leds=[1], modes=[Mock()])
    device.name = name
    device.modes[0].name = "Direct"
    device.modes[0].color_mode.name = "PER_LED"
    return device


class OpenRgbSessionTests(unittest.TestCase):
    def connect(self, client, deadline=float("inf")):
        session = object.__new__(OpenRgbSession)
        session.server, session.client = Mock(), None
        session.server.poll.return_value = None
        session.stopping, session.devices = lambda: False, {}
        open_client = Mock(side_effect=[ConnectionRefusedError, client])
        with patch("govee_backlight.pc.time.sleep"):
            session.connect(open_client, deadline)
        return session

    def test_controllers_that_appear_after_the_connection(self):
        client = Mock(devices=[])
        gpu, board = sdk_device(GPU), sdk_device(BOARD)
        client.update.side_effect = lambda: client.devices.append((gpu, board)[len(client.devices)])
        session = self.connect(client)
        self.assertEqual(session.devices, {GPU: gpu, BOARD: board})
        gpu.set_mode.assert_called_once_with("Direct")
        board.set_mode.assert_called_once_with("Direct")

    def test_deadline_accepts_one_controller_but_not_none(self):
        with patch("govee_backlight.pc.time.monotonic", side_effect=[0, 31]):
            self.assertEqual(self.connect(Mock(devices=[sdk_device(BOARD)]), 30).missing(), [GPU])
        with (
            patch("govee_backlight.pc.time.monotonic", side_effect=[0, 31]),
            self.assertRaisesRegex(RuntimeError, "found no ASRock"),
        ):
            self.connect(Mock(devices=[]), 30)


class PcLightsTests(Quiet):
    def start(self, *sessions):
        factory = Mock(side_effect=sessions)
        pc = PcLights(factory)
        self.addCleanup(pc.close)
        return pc

    def wait(self, check):
        deadline = time.monotonic() + 3
        while not check():
            self.assertLess(time.monotonic(), deadline, "timed out")
            time.sleep(0.005)

    def test_writes_changes_only_and_wakes_at_each_delay(self):
        session = FakeSession()
        pc = self.start(session)
        pc.start()
        for _ in range(5):
            pc.request(dict.fromkeys(DEVICES, (WHITE, 0)), time.monotonic())
        self.wait(lambda: len(session.writes) == 2)
        at = time.monotonic()
        pc.request({GPU: (BLACK, 0.12), BOARD: (BLACK, 0.06)}, at)
        self.wait(lambda: len(session.writes) == 4)
        (first, _, board_at), (second, _, gpu_at) = session.writes[2:]
        self.assertEqual((first, second), (BOARD, GPU))
        self.assertAlmostEqual(board_at - at, 0.06, delta=0.03)
        self.assertAlmostEqual(gpu_at - at, 0.12, delta=0.03)
        pc.close()
        self.assertTrue(session.closed)

    def test_one_missing_controller_does_not_block_the_other(self):
        session = FakeSession([BOARD])
        pc = self.start(session)
        pc.start()
        pc.request(dict.fromkeys(DEVICES, (WHITE, 0)), time.monotonic())
        self.wait(lambda: session.writes)
        self.assertEqual({name for name, _, _ in session.writes}, {BOARD})
        self.assertIn(f"{GPU} not found", pc.state)

    def test_reconnects_and_rewrites_after_a_crash_and_after_sleep(self):
        first, second, third = FakeSession(), FakeSession(), FakeSession()
        with patch("govee_backlight.pc.RETRY_SECONDS", (0.01,)), patch("govee_backlight.pc.RESUME_SECONDS", 0.05):
            pc = self.start(RuntimeError("no OpenRGB"), first, second, third)
            pc.start()
            pc.request(dict.fromkeys(DEVICES, (WHITE, 0)), time.monotonic())
            self.wait(lambda: len(first.writes) == 2)
            first.fail = "OpenRGB exited"
            pc.request({GPU: (BLACK, 0)}, time.monotonic())
            self.wait(lambda: len(second.writes) == 2)
            self.assertTrue(first.closed)
            self.assertEqual({(n, c) for n, c, _ in second.writes}, {(GPU, BLACK), (BOARD, WHITE)})
            pc.resumed()
            self.wait(lambda: len(third.writes) == 2)
            self.assertTrue(second.closed)

    def test_startup_profile_is_overwritten_once(self):
        session = FakeSession()
        with patch("govee_backlight.pc.SETTLE_SECONDS", 0.05):
            pc = self.start(session)
            pc.start()
            pc.request(dict.fromkeys(DEVICES, (WHITE, 0)), time.monotonic())
            self.wait(lambda: len(session.writes) == 4)
            time.sleep(0.1)
        self.assertEqual(len(session.writes), 4)


class PresetTests(unittest.TestCase):
    def test_preset_restarts_the_unit_that_owns_the_strip(self):
        for room_active, unit in ((True, "govee-room.service"), (False, "govee-backlight.service")):
            with (
                patch.object(preset, "is_active", side_effect=[room_active, True]),
                patch.object(preset.subprocess, "run") as run,
            ):
                self.assertTrue(preset.restart())
            run.assert_called_once_with(["systemctl", "--user", "restart", unit], check=True)


if __name__ == "__main__":
    unittest.main()
