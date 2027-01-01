import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from itertools import pairwise
from pathlib import Path
from unittest.mock import Mock, patch

from govee_backlight import controller, games
from govee_backlight.ambience import DARK, FPS, Ambience, Light
from govee_backlight.controller import Controller, Fade, Room, Wall
from govee_backlight.games import Games, Process, entry_categories, identify, launch_entry
from govee_backlight.lighting import BLACK, DEVICES, WARM
from govee_backlight.processing import HEIGHT, WIDTH, Profile, slot_positions

WARM_PC = (255, 171, 104)
UNIT = '0::/user.slice/user-1000.slice/user@1000.service/app.slice/'


class IdentifyTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / 'applications').mkdir()
        for name, categories in {'kerbal-space-program': 'Game;', 'firefox': 'Network;WebBrowser;',
                                 'mpv': 'AudioVideo;Player;', 'org.prismlauncher.PrismLauncher': 'Game;'}.items():
            (self.root / 'applications' / f'{name}.desktop').write_text(
                f'[Desktop Entry]\nName={name}\nCategories={categories}\n')
        environment = patch.dict(os.environ, {'XDG_DATA_HOME': folder.name, 'XDG_DATA_DIRS': folder.name})
        environment.start()
        self.addCleanup(environment.stop)

    def name(self, comm, unit, **environment):
        folder = self.root / '7'
        folder.mkdir(exist_ok=True)
        (folder / 'comm').write_text(comm + '\n')
        (folder / 'environ').write_bytes('\0'.join(f'{k}={v}' for k, v in environment.items()).encode())
        (folder / 'cgroup').write_text(f'1:net_cls:/\n{UNIT}{unit}\n')
        return identify(7, self.root)

    def test_games_without_a_profile(self):
        steam = r'app-steam@autostart.service'
        self.assertEqual(self.name('portal2_linux', steam, SteamAppId='620'), 'Steam 620')
        self.assertEqual(self.name('Cyberpunk2077.e', 'x.service', SteamAppId='0', HEROIC_APP_NAME='Ginger'),
                         'Heroic Ginger')
        self.assertEqual(self.name('SteamWorldDig.e', steam, SteamAppId='252410'), 'Steam 252410')
        self.assertEqual(self.name('KSP.x86_64', r'app-kerbal\x2dspace\x2dprogram@5ab.service'),
                         'kerbal-space-program')
        self.assertEqual(self.name('java', 'app-org.prismlauncher.PrismLauncher-41.scope'),
                         'org.prismlauncher.PrismLauncher')

    def test_desktop_programs_and_launchers_are_not_games(self):
        self.assertIsNone(self.name('mpv', 'app-mpv@1.service'))
        self.assertIsNone(self.name('konsole', 'app-org.kde.konsole.slice/app-org.kde.konsole-2.scope/main.scope'))
        # Steam keeps the unit of the game shortcut that started it.
        self.assertIsNone(self.name('steamwebhelper', r'app-kerbal\x2dspace\x2dprogram@5ab.service'))
        self.assertIsNone(self.name('electron39', 'x.service', HEROIC_APP_NAME='Ginger'))
        self.assertIsNone(self.name('prismlauncher', 'app-org.prismlauncher.PrismLauncher-41.scope'))
        self.assertIsNone(self.name('firefox', 'app-firefox@1.service', SteamAppId='620'))
        self.assertIsNone(identify(8, self.root))

    def process(self, pid, parent, unit, comm='game'):
        folder = self.root / str(pid)
        folder.mkdir()
        (folder / 'comm').write_text(comm + '\n')
        (folder / 'environ').write_bytes(b'')
        (folder / 'cgroup').write_text(f'0::/user.slice/{unit}\n')
        (folder / 'status').write_text(f'Name:\t{comm}\nPPid:\t{parent}\n')

    def test_a_game_in_its_own_unit_belongs_to_its_launcher(self):
        self.process(1, 0, 'init.scope', 'systemd')
        self.process(20, 1, 'app-kerbal\\x2dspace\\x2dprogram@5ab.service')
        self.process(21, 20, 'kerbal-title-20-1798826460.scope')
        self.assertEqual(identify(21, self.root), 'kerbal-space-program')
        # The nearest entry decides, and a program without any entry above it is not a game.
        self.process(22, 21, 'app-mpv@1.service', 'mpv')
        self.process(23, 22, 'helper.scope')
        self.process(24, 21, 'app-firefox@1.service', 'firefox')
        self.process(25, 1, 'tool.scope')
        self.process(26, 999, 'orphan.scope')
        for pid in (22, 23, 24, 25, 26):
            self.assertIsNone(identify(pid, self.root), pid)

    def test_entry_names_and_categories(self):
        self.assertEqual(launch_entry(UNIT + r'app-Portal\x202@6d3.service'), 'Portal 2')
        self.assertIsNone(launch_entry('0::/user.slice/session-2.scope'))
        self.assertEqual(entry_categories('missing'), [])

    def test_process_end_is_seen(self):
        child = subprocess.Popen(['sleep', '60'])
        process = Process(child.pid)
        self.assertTrue(process.alive())
        child.kill()
        child.wait()
        self.assertFalse(process.alive())
        process.close()


def picture(rgb, *patches):
    pixels = bytearray(bytes((*rgb, 0)) * WIDTH * HEIGHT)
    for x, y, w, h, color in patches:
        for row in range(y, y + h):
            start = (row * WIDTH + x) * 4
            pixels[start:start + w * 4] = bytes((*color, 0)) * w
    return pixels


def plain(color, pc=None):
    return Light((color,) * 33, pc or color, (color,))


def side(light, axis, low):
    """Return the colors at one end of the wall: axis 0 is left to right, axis 1 is top to bottom."""
    return {color for color, spot in zip(light.wall, slot_positions(), strict=True)
            if (spot[axis] < .15 if low else spot[axis] > .85)}


class Player:
    """Show pictures to the ambience at its capture rate."""

    def __init__(self, rate=FPS):
        self.ambience, self.frame, self.seen, self.rate = Ambience(), 0, [], rate

    def show(self, rgb, seconds, *patches, moving=True):
        for _ in range(round(seconds * self.rate)):
            self.frame += 1
            shift = self.frame * 7 % 40 if moving else 0
            mark = (20 + shift, 20, 12, 10, tuple(min(255, c + 12) for c in rgb))
            self.seen.append(self.ambience.apply(picture(rgb, mark, *patches), WIDTH * 4, 0, self.frame / self.rate))
        light = self.ambience.light
        return light and (light.colors or (BLACK,))[0]


class AmbienceTests(unittest.TestCase):
    forest, neon = (40, 90, 50), (90, 20, 110)

    def start(self):
        player = Player()
        return player, player.show(self.forest, 8)

    def test_first_scene_then_one_cut_to_a_sustained_scene(self):
        player, forest = self.start()
        self.assertGreater(forest[1], 2 * forest[0])
        self.assertEqual(player.seen[0], None)
        neon = player.show(self.neon, 10)
        self.assertGreater(neon[2], 2 * neon[1])
        self.assertEqual(len(set(player.seen)), 3)

    def test_flash_hud_and_menu_keep_the_scene(self):
        player, forest = self.start()
        player.show((255, 240, 220), 1)
        self.assertEqual(player.show(self.forest, 5), forest)
        hud = [(0, 0, WIDTH, 6, (255, 255, 255)), (70, 40, 20, 8, (255, 40, 0)), (46, 25, 4, 4, (0, 255, 255))]
        self.assertEqual(player.show(self.forest, 20, *hud), forest)
        self.assertEqual(player.show((180, 180, 190), 60, moving=False), forest)
        self.assertEqual(player.show(self.forest, 10), forest)

    def test_neon_colors_a_dark_street_but_a_white_sign_does_not(self):
        street = (14, 12, 10)
        unlit = Player().show(street, 5)
        self.assertEqual(Player().show(street, 5, (20, 15, 30, 4, (255, 255, 255))), unlit)
        pink = Player().show(street, 5, (20, 15, 30, 6, (255, 20, 180)))
        self.assertGreater(pink[0], 50)
        self.assertGreater(pink[2], 2 * pink[1])

    def test_two_colors_share_the_wall_where_they_are_and_the_pc_shows_the_second(self):
        teal, orange = (20, 110, 110), (170, 80, 15)
        for patch_, axis in (((48, 0, 48, 54, orange), 0), ((0, 27, 96, 27, orange), 1)):
            player = Player()
            player.show(teal, 6, patch_)
            light = player.ambience.light
            self.assertEqual(len(light.colors), 2)
            (first,), (last,) = side(light, axis, True), side(light, axis, False)
            self.assertGreater(first[2], first[0])
            self.assertGreater(last[0], last[2])
            self.assertEqual(light.pc, light.colors[1])
            self.assertLess(len(set(light.wall)), 12)

    def test_a_short_colored_flash_adds_no_color(self):
        player, _ = self.start()
        light = player.ambience.light
        player.show(self.neon, .8)
        player.show(self.forest, 6)
        self.assertIs(player.ambience.light, light)

    def test_turning_around_keeps_the_colors_in_place(self):
        teal, orange = (20, 110, 110), (170, 80, 15)
        player = Player()
        player.show(teal, 6, (48, 0, 48, 54, orange))
        light = player.ambience.light
        player.show(teal, 20, (0, 0, 48, 54, orange))
        self.assertIs(player.ambience.light, light)

    def test_a_red_room_has_one_color(self):
        player = Player()
        player.show((140, 20, 10), 6, (30, 20, 20, 14, (70, 10, 5)))
        self.assertEqual(len(set(player.ambience.light.wall)), 1)
        self.assertEqual(player.ambience.light.pc, player.ambience.light.wall[0])

    def test_a_bright_scene_is_much_brighter_than_a_dark_one(self):
        self.assertGreater(max(Player().show((200, 205, 210), 5)), 2.5 * max(Player().show((30, 32, 34), 5)))

    def test_a_slow_capture_still_follows_the_scene(self):
        for rate in (1.5, 3, 5, 24):
            player = Player(rate)
            player.show(self.forest, 8)
            self.assertGreater(player.show(self.neon, 20)[2], 60, rate)

    def test_a_player_who_often_stops_still_changes_the_scene(self):
        player, _ = self.start()
        for _ in range(8):
            player.show(self.neon, 1)
            player.show(self.neon, 4, moving=False)
        self.assertGreater(player.ambience.light.colors[0][2], 60)

    def test_long_camera_move_settles_once(self):
        player, _ = self.start()
        for step in range(40):
            player.show(((150, 60, 20), (70, 30, 10))[step % 2], .6)
        color = player.ambience.light.colors[0]
        self.assertGreater(color[0], color[1])
        self.assertLessEqual(len(set(player.seen)), 4)

    def test_dark_scene_with_a_lamp_is_black_and_loading_is_not(self):
        player, forest = self.start()
        self.assertEqual(player.show((0, 0, 0), 4, moving=False), forest)
        self.assertEqual(player.show(self.forest, 5), forest)
        self.assertEqual(player.show((0, 0, 0), 8, moving=False), BLACK)
        player.show(self.forest, 8)
        self.assertEqual(player.show((3, 3, 4), 10, (40, 20, 6, 6, (255, 250, 230))), BLACK)
        self.assertNotEqual(player.show(self.forest, 8), BLACK)

    def test_paused_ambience_ignores_the_picture(self):
        player, forest = self.start()
        player.ambience.paused = True
        self.assertEqual(player.show((250, 250, 250), 30), forest)


class GameModeTests(unittest.TestCase):
    GAME, OTHER, DESKTOP = 620, 945360, 5

    def setUp(self):
        output = redirect_stdout(StringIO())
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)
        instant = patch.object(controller, 'FADE_SECONDS', 0)
        instant.start()
        self.addCleanup(instant.stop)
        self.now = 0.0
        self.dead = set()
        self.strip = Mock(enabled=True)
        self.strip.poll.return_value = 'on'
        self.requests = {}
        pc = Mock(state='ready')
        pc.request.side_effect = lambda colors, _now: self.requests.update(colors)
        self.control = Controller(
            Wall(lambda: self.strip), pc, Profile(), clock=lambda: self.now,
            games=Games(lambda pid: {self.GAME: 'Steam 620', self.OTHER: 'Steam 945360'}.get(pid), self.process))
        self.control.tick()

    def process(self, pid):
        return Mock(alive=lambda: pid not in self.dead)

    def window(self, pid, fills=True):
        self.control.window(f'{{"pid": {pid}, "fills": {str(fills).lower()}}}')

    def wait(self, seconds):
        self.now += seconds
        self.assertTrue(self.control.tick(), self.control.error)

    def lights(self):
        return self.strip.send.call_args.args[0][0], {self.requests[name][0] for name in DEVICES}

    def play(self, color=(20, 80, 40)):
        self.window(self.GAME)
        self.control.ambience.light = plain(color)  # The first scene is known.
        self.wait(.1)

    def test_launcher_desktop_and_fullscreen_video_keep_work_light(self):
        for pid, fills in ((self.GAME, False), (self.DESKTOP, True), (0, False)):
            self.window(pid, fills)
            self.wait(1)
            self.assertEqual(self.lights(), (WARM, {WARM_PC}))
            self.assertIsNone(self.control.wants_capture())

    def test_work_light_stays_until_the_first_scene_and_returns_on_exit(self):
        self.window(self.GAME)
        self.wait(.1)
        self.assertEqual(self.control.wants_capture(), 'game')
        self.assertEqual(self.lights(), (WARM, {WARM_PC}))
        self.control.ambience.light = plain((20, 80, 40))
        self.wait(.1)
        self.assertEqual(self.lights(), ((20, 80, 40), {(20, 80, 40)}))
        self.dead.add(self.GAME)
        self.wait(.1)
        self.wait(2.1)
        self.assertEqual(self.lights(), (WARM, {WARM_PC}))
        self.assertIsNone(self.control.wants_capture())
        self.assertIn('Game: none', self.control.status())

    def test_focus_changes_keep_the_scene(self):
        self.play()
        self.window(self.DESKTOP)
        self.assertTrue(self.control.ambience.paused)
        self.wait(1)
        self.assertEqual(self.lights()[0], (20, 80, 40))  # A short switch does not blink.
        self.wait(1.5)
        self.assertEqual(self.lights(), (WARM, {WARM_PC}))
        self.assertEqual(self.control.wants_capture(), 'game')
        self.window(self.GAME)
        self.assertEqual(self.lights(), ((20, 80, 40), {(20, 80, 40)}))
        self.assertFalse(self.control.ambience.paused)

    def test_blackout_in_a_game_ends_with_the_game(self):
        self.play()
        self.control.select('blackout')
        self.assertEqual(self.lights(), (BLACK, {BLACK}))
        self.assertIsNone(self.control.wants_capture())
        self.window(self.DESKTOP)
        self.wait(5)
        self.assertEqual(self.lights(), (BLACK, {BLACK}))
        self.window(self.GAME)
        self.control.select('auto')
        self.assertEqual(self.lights()[0], (20, 80, 40))
        self.control.select('blackout')
        self.dead.add(self.GAME)
        self.wait(.1)
        self.wait(2.1)
        self.assertEqual(self.lights(), (WARM, {WARM_PC}))

    def test_choice_made_before_a_game_stays(self):
        self.control.select('blackout')
        self.play()
        self.assertEqual(self.lights(), (BLACK, {BLACK}))
        self.dead.add(self.GAME)
        self.wait(.1)
        self.wait(2.1)
        self.assertEqual(self.lights(), (BLACK, {BLACK}))

    def test_another_game_starts_without_the_old_scene(self):
        self.play()
        self.window(self.OTHER)
        self.assertEqual(self.lights(), (WARM, {WARM_PC}))
        self.assertIn('Steam 945360 (in front)', self.control.status())

    def test_screen_matching_replaces_the_game_capture(self):
        self.play()
        run = self.control.capture_run = Mock()
        self.control.capture_kind = 'game'
        self.control.select('screen')
        self.control.tick()
        run.stop.assert_called_once()
        self.control.capture_run = self.control.capture_kind = None
        self.control.finish_capture('game', Mock(locked=False), None)
        self.assertEqual(self.control.wants_capture(), 'screen')

    def test_failed_capture_returns_to_work_light_and_a_closed_share_stays_closed(self):
        self.play()
        self.control.finish_capture('game', Mock(locked=False), 'no frames')
        self.wait(.1)
        self.assertEqual(self.lights(), (WARM, {WARM_PC}))
        self.wait(15)
        self.assertEqual(self.control.wants_capture(), 'game')
        self.control.finish_capture('game', Mock(locked=False), None)
        self.window(self.OTHER)
        self.assertIsNone(self.control.wants_capture())
        self.control.select('auto')
        self.assertEqual(self.control.wants_capture(), 'game')

    def test_strip_switch_darkens_the_pc_in_a_game(self):
        self.play()
        self.strip.poll.return_value = 'off'
        self.wait(2.1)
        self.wait(2.1)
        self.assertEqual({self.requests[name][0] for name in DEVICES}, {BLACK})

    def test_bad_report_is_refused_and_lost_kwin_returns_to_work(self):
        with self.assertRaises(ValueError):
            self.control.window('{}')
        self.play()
        self.control.windows_lost()
        self.wait(2.1)
        self.assertEqual(self.lights(), (WARM, {WARM_PC}))


class FadeTests(unittest.TestCase):
    def test_scenes_blend_in_small_steps_and_stay_in_step(self):
        room = Room()
        room.colors(0, True, None)
        room.scene = plain((0, 40, 200))
        walls = []
        for frame in range(1, 49):
            wall, pc = room.colors(frame / 24, True, None)
            walls.append(wall[0])
            self.assertTrue(all(delay > 0 for _, delay in pc.values()) or wall[0] == room.scene.pc)
        self.assertEqual(walls[0], WARM)
        self.assertEqual(walls[-1], room.scene.pc)
        jumps = [max(abs(a - b) for a, b in zip(old, new, strict=True))
                 for old, new in pairwise(walls)]
        self.assertLessEqual(max(jumps), 10)
        self.assertGreater(sum(jump > 0 for jump in jumps), 25)

    def test_a_new_goal_continues_from_the_visible_color(self):
        fade = Fade()
        fade.step((BLACK,), 0)
        fade.step(((200, 200, 200),), 0)
        (middle,), _ = fade.step(((200, 200, 200),), .75)
        self.assertEqual(middle, (100, 100, 100))
        self.assertEqual(fade.step((BLACK,), .76)[0], (middle,))

    def test_blackout_in_a_fade_is_immediate(self):
        room = Room()
        room.colors(0, True, None)
        room.scene = plain((0, 40, 200))
        room.colors(.1, True, None)
        room.select('blackout', .5)
        wall, pc = room.colors(.5, True, None)
        self.assertEqual((wall[0], set(pc.values())), (BLACK, {(BLACK, 0)}))


class SlotTests(unittest.TestCase):
    def test_slot_positions_follow_the_strip(self):
        spots = slot_positions()
        self.assertEqual(len(spots), 33)
        self.assertLess(spots[33 - 1][0], .1)  # Bottom left.
        self.assertEqual(spots[28 - 1][1], 1)
        self.assertEqual(spots[20 - 1][0], 1)  # Right edge.
        self.assertEqual(spots[10 - 1][1], 0)
        self.assertLess(spots[15 - 1][1] + 1 - spots[15 - 1][0], .3)  # Top right.
        self.assertEqual(len(DARK.wall), 33)


class ScriptTests(unittest.TestCase):
    def test_script_has_no_open_placeholder(self):
        self.assertIn('"a.b", "/a/b", "a.b"', games.SCRIPT % {'name': 'a.b', 'path': '/a/b'})


if __name__ == '__main__':
    unittest.main()
