"""Recognize a running game from its full-screen window. No list of games."""

import json
import os
import re
import select
from contextlib import suppress
from pathlib import Path

from . import backlight

KWIN = 'org.kde.KWin'
SCRIPT_NAME = 'govee-room-games'
# Launchers may close one window before they open the next one.
LEAVE_SECONDS = 2.0
MAX_PARENTS = 10
# Launchers set these for the game and not for their own windows.
MARKERS = {'SteamAppId': 'Steam', 'SteamGameId': 'Steam', 'HEROIC_APP_NAME': 'Heroic', 'LUTRIS_GAME_UUID': 'Lutris'}
LAUNCHERS = re.compile(r'steam|steam\.exe|steamwebhelper|heroic|electron\d*|lutris|prismlauncher')
LAUNCH_UNIT = re.compile(r'/app-([^/]+?)(?:@[^/]*\.service|-\d+\.scope|\.slice|\.service)(?:/|$)')

# KWin offers the active window only to its own scripts. This one reports the process and whether the
# window fills the monitor. It never reads titles.
SCRIPT = '''
const target = ["%(name)s", "%(path)s", "%(name)s", "Window"];
let watched = null;
let last = "";
function fills(w) {
    const a = w.frameGeometry, b = w.output.geometry;
    // A borderless game covers the monitor without the full-screen state. A maximized launcher does not count.
    return w.fullScreen || (w.maximizeMode === 0 && a.x <= b.x && a.y <= b.y && a.x + a.width >= b.x + b.width
        && a.y + a.height >= b.y + b.height);
}
function report() {
    const w = watched;
    const found = w && !w.deleted && !w.desktopWindow && w.output;
    const text = JSON.stringify(found ? {pid: w.pid, fills: fills(w)} : {pid: 0, fills: false});
    if (text !== last) {
        last = text;
        callDBus(...target, text);
    }
}
function watch(w) {
    if (watched && !watched.deleted) {
        watched.fullScreenChanged.disconnect(report);
        watched.frameGeometryChanged.disconnect(report);
        watched.maximizedChanged.disconnect(report);
    }
    watched = w;
    if (w) {
        w.fullScreenChanged.connect(report);
        w.frameGeometryChanged.connect(report);
        w.maximizedChanged.connect(report);
    }
    report();
}
workspace.windowActivated.connect(watch);
workspace.windowRemoved.connect((w) => { if (w === watched) { watched = null; report(); } });
watch(workspace.activeWindow);
'''


def launch_entry(cgroup):
    """Return the desktop entry that started a process, from the unit name that KDE gives it."""
    if not (found := LAUNCH_UNIT.search(cgroup)):
        return None
    return re.sub(r'\\x([0-9a-f]{2})', lambda code: chr(int(code[1], 16)), found[1])


def entry_categories(name):
    home = os.environ.get('XDG_DATA_HOME') or Path.home() / '.local/share'
    folders = (os.environ.get('XDG_DATA_DIRS') or '/usr/local/share:/usr/share').split(':')
    for folder in (home, *folders):
        with suppress(OSError):
            text = (Path(folder) / 'applications' / f'{name}.desktop').read_text(errors='replace')
            if found := re.search(r'^Categories=(.*)$', text, re.MULTILINE):
                return found[1].split(';')
    return []


def started_by(folder):
    """Return the desktop entry of a process, or of the nearest program above it that has one.

    Some launchers start the game in a unit of its own, which does not name an entry.
    """
    for _ in range(MAX_PARENTS):
        if entry := launch_entry((folder / 'cgroup').read_text()):
            return entry
        with suppress(OSError):
            if found := re.search(r'^PPid:\s*(\d+)$', (folder / 'status').read_text(), re.MULTILINE):
                folder = folder.parent / found[1]
                if (folder / 'cgroup').exists():
                    continue
        return None
    return None


def identify(pid, proc=Path('/proc')):
    """Name the game that owns a process, or return None."""
    folder = proc / str(pid)
    try:
        name = (folder / 'comm').read_text().strip().lower()
        pairs = (item.partition('=') for item in (folder / 'environ').read_bytes().decode(errors='replace').split('\0'))
        environment = {key: value for key, _, value in pairs if key in MARKERS}
        entry = started_by(folder)
    except OSError:
        return None
    categories = entry_categories(entry) if entry else []
    # A link opened from a game starts a browser that inherits the environment of the game.
    if LAUNCHERS.fullmatch(name) or 'WebBrowser' in categories:
        return None
    for key, source in MARKERS.items():
        if environment.get(key, '0') not in ('', '0'):
            return f'{source} {environment[key]}'
    return entry if 'Game' in categories else None


class Process:
    """A process handle that cannot point to a later process with the same number."""

    def __init__(self, pid):
        self.fd = os.pidfd_open(pid)
        self.poller = select.poll()
        self.poller.register(self.fd, select.POLLIN)

    def alive(self):
        return not self.poller.poll(0)

    def close(self):
        os.close(self.fd)


class Games:
    """Follow one game from its first full-screen window until its process ends."""

    def __init__(self, identify=identify, open_process=Process):
        self.identify, self.open_process = identify, open_process
        self.name = self.pid = self.process = None
        self.focused = False
        self.left_at = 0.0

    def window(self, pid, fills, now):
        """Handle the active window that KWin reports."""
        name = self.identify(pid) if fills and pid > 0 else None
        if name is None:
            if self.focused:
                self.focused, self.left_at = False, now
            return
        if pid != self.pid:
            try:
                process = self.open_process(pid)
            except OSError:
                return  # It ended already.
            self.close()
            self.pid, self.process = pid, process
        self.name, self.focused = name, True

    def poll(self, now):
        """Forget a game some seconds after its process ended."""
        if self.process is None or self.process.alive():
            return
        if self.focused:
            self.focused, self.left_at = False, now
        if not self.active(now):
            self.close()

    def active(self, now):
        """Report whether the game has the lights, with a short hold after it loses the focus."""
        return self.name is not None and (self.focused or now - self.left_at < LEAVE_SECONDS)

    def close(self):
        if self.process is not None:
            self.process.close()
        self.name = self.pid = self.process = None
        self.focused = False


def parse_window(text):
    try:
        data = json.loads(text)
        return int(data['pid']), bool(data['fills'])
    except (ValueError, TypeError, KeyError) as error:
        raise ValueError(f'invalid window report: {text!r}') from error


def watch_windows(stack, bus, name, path, on_lost, log):
    """Load the KWin script now and again after each KWin restart."""
    Gio, GLib = backlight.Gio, backlight.GLib
    script = Path(os.environ['XDG_RUNTIME_DIR']) / f'{SCRIPT_NAME}.js'
    script.write_text(SCRIPT % {'name': name, 'path': path})
    stack.callback(script.unlink, missing_ok=True)

    def call(path, interface, method, args=None):
        return bus.call_sync(KWIN, path, interface, method, args, None, Gio.DBusCallFlags.NO_AUTO_START, 5000, None)

    def unload():
        with suppress(GLib.Error):
            call('/Scripting', 'org.kde.kwin.Scripting', 'unloadScript', GLib.Variant('(s)', (SCRIPT_NAME,)))

    def appeared(*_):
        unload()  # A controller that crashed leaves its script behind.
        try:
            number = call('/Scripting', 'org.kde.kwin.Scripting', 'loadScript',
                          GLib.Variant('(ss)', (str(script), SCRIPT_NAME))).unpack()[0]
            call(f'/Scripting/Script{number}', 'org.kde.kwin.Script', 'run')
        except GLib.Error as error:
            log(f'Games: KWin did not load the window script ({error.message}). The work light stays on.')

    watch = Gio.bus_watch_name_on_connection(bus, KWIN, Gio.BusNameWatcherFlags.NONE, appeared, lambda *_: on_lost())
    stack.callback(unload)
    stack.callback(Gio.bus_unwatch_name, watch)
