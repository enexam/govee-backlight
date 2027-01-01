"""One steady room color from a game picture. No desktop or network I/O."""

import statistics
from collections import deque

from .lighting import BLACK
from .processing import HEIGHT, WIDTH, channel_delta, frame_valid

FPS = 5  # Scenes last for seconds, so a game does not pay for 24 captures per second.
# The outer border holds most HUD elements and the bars of wide films.
ROWS = range(HEIGHT // 8, HEIGHT - HEIGHT // 8, 2)
COLUMNS = range(WIDTH // 12, WIDTH - WIDTH // 12, 3)
HIGHLIGHTS = .2  # Ignore this brightest share: HUD, lamps and flashes.
MOVING_DELTA, MOVING_SHARE = 6, .02
DARK_PIXEL = 12
SCENE_SECONDS = 4.0
PAN_SECONDS = 15.0
BLACK_SCREEN_SECONDS = 6.0
CHANGE = .45  # Share of the brighter color.
AGREEMENT = .8
# A mean is darker and paler than the picture looks. White stays below the work light.
PEAK, GAMMA, SATURATION, GREY_WEIGHT = 150, .7, 1.8, 10
DARK_BELOW, LIT_ABOVE = 16, 24  # Peak wall channel. The gap stops switching around the limit.
LONGEST_STEP = 1.0  # Count a gap between two pictures as at most this many seconds.


def differs(new, old):
    """Report a change that is worth a visible cut."""
    if old == BLACK:
        return max(new) >= LIT_ABOVE
    if new == BLACK:
        return True
    return channel_delta(new, old) >= max(12, CHANGE * max(*new, *old))


class Ambience:
    """Cut to a new color only after the scene itself has changed.

    Only pictures that move count as time in a scene. A player may stop and look around, and the
    picture rate does not matter. A still picture is a menu, a map or a loading screen, so it never replaces the
    remembered scene. A screen that stays fully black does.
    """

    black_holds = 0  # Part of the processor interface that `capture` reports.

    def __init__(self):
        self.paused = False
        self.reset()

    def reset(self):
        """Forget the scene, for example when another game starts."""
        self.color = None
        self.pause()

    def pause(self):
        """Forget recent pictures but keep the scene."""
        self.previous = self.black_since = self.seen_at = None
        self.restart()

    def restart(self):
        self.history = deque()
        self.moved = 0.0  # Seconds of moving picture since the last cut.

    def apply(self, pixels, stride, offset, now):
        if not self.paused:
            self.observe(self.sample(pixels, stride, offset), now)
        return self.color

    @staticmethod
    def sample(pixels, stride, offset):
        if not frame_valid(pixels, stride, offset):
            raise RuntimeError('invalid RGBx frame stride or size')
        return [tuple(pixels[p:p + 3]) for y in ROWS for x in COLUMNS for p in (offset + y * stride + x * 4,)]

    def observe(self, points, now):
        previous, self.previous = self.previous, points
        step = 0.0 if self.seen_at is None else min(now - self.seen_at, LONGEST_STEP)
        self.seen_at = now
        if max(map(max, points)) <= DARK_PIXEL:
            if self.black_since is None:
                self.black_since = now
            if now - self.black_since >= BLACK_SCREEN_SECONDS:
                self.color = BLACK
            return
        self.black_since = None
        moving = previous is not None and MOVING_SHARE * len(points) <= sum(
            channel_delta(a, b) > MOVING_DELTA for a, b in zip(points, previous, strict=True))
        if moving or self.color is None:
            self.moved += step
            self.history.append((self.moved, self.scene_color(points)))
        while self.history and self.moved - self.history[0][0] > PAN_SECONDS:
            self.history.popleft()
        new = self.settled()
        if new is not None and (self.color is None or differs(new, self.color)):
            self.color = new
            self.restart()  # The next cut needs its own evidence.

    def scene_color(self, points):
        points = sorted(points, key=lambda rgb: 54 * rgb[0] + 183 * rgb[1] + 19 * rgb[2])
        points = points[:round(len(points) * (1 - HIGHLIGHTS))]
        # The plain mean sets the level. Colored surfaces count more than grey ones for the hue.
        level = max(sum(channel) for channel in zip(*points, strict=True)) / len(points)
        weights = [GREY_WEIGHT + max(rgb) - min(rgb) for rgb in points]
        mean = [sum(w * c for w, c in zip(weights, channel, strict=True)) / sum(weights)
                for channel in zip(*points, strict=True)]
        grey = (54 * mean[0] + 183 * mean[1] + 19 * mean[2]) / 256
        vivid = [max(0.0, grey + SATURATION * (channel - grey)) for channel in mean]
        scale = PEAK * (level / 255) ** GAMMA / max(*vivid, 1)
        color = tuple(round(channel * scale) for channel in vivid)
        return color if max(color) >= DARK_BELOW else BLACK

    def settled(self):
        """Return the color of a steady scene, or the middle of a long camera move."""
        for seconds, agreement in ((SCENE_SECONDS, AGREEMENT), (PAN_SECONDS, 0)):
            if self.moved < seconds:
                continue
            colors = [color for at, color in self.history if self.moved - at <= seconds]
            middle = tuple(round(statistics.median(channel)) for channel in zip(*colors, strict=True))
            if max(middle) < DARK_BELOW:
                middle = BLACK
            if sum(not differs(color, middle) for color in colors) >= agreement * len(colors):
                return middle
        return None
