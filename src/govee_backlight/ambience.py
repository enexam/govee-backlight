"""One steady room color from a game picture. No desktop or network I/O."""

from collections import deque

from .lighting import BLACK
from .processing import HEIGHT, WIDTH, channel_delta, frame_valid

FPS = 5  # Scenes last for seconds, so a game does not pay for 24 captures per second.
# The outer border holds most HUD elements and the bars of wide films.
ROWS = range(HEIGHT // 8, HEIGHT - HEIGHT // 8, 2)
COLUMNS = range(WIDTH // 12, WIDTH - WIDTH // 12, 3)
# Ignore pale pixels among this brightest share: HUD text, lamps and flashes. Keep neon.
HIGHLIGHTS, PALE = .2, .3
MOVING_DELTA, MOVING_SHARE = 6, .02
DARK_PIXEL = 12
SCENE_SECONDS = 2.0
PAN_SECONDS = 8.0
BLACK_SCREEN_SECONDS = 6.0
CHANGE = .35  # Share of the brighter color.
AGREEMENT = .7
HUES = 12
GREY_WEIGHT = 90  # Share of the plain picture in the hue. A higher value gives paler colors.
PEAK, GAMMA, SATURATION = 220, .7, 1.5
DARK_BELOW, LIT_ABOVE = 24, 34  # Peak channel. The gap stops switching around the limit.
LONGEST_STEP = 1.0  # Count a gap between two pictures as at most this many seconds.


def differs(new, old):
    """Report a change that is worth a visible cut."""
    if old == BLACK:
        return max(new) >= LIT_ABOVE
    if new == BLACK:
        return True
    return channel_delta(new, old) >= max(12, CHANGE * max(*new, *old))


def summarize(points):
    """Reduce a picture to sums that add up over time: count, energy, plain color and one color per hue."""
    points = sorted(points, key=lambda rgb: 54 * rgb[0] + 183 * rgb[1] + 19 * rgb[2])
    limit = len(points) * (1 - HIGHLIGHTS)
    sums = [0.0] * (5 + 4 * HUES)
    for index, (r, g, b) in enumerate(points):
        high, low = max(r, g, b), min(r, g, b)
        chroma = high - low
        if index >= limit and chroma < PALE * high:
            continue
        sums[0] += 1
        sums[1] += high * high
        for channel, value in enumerate((r, g, b)):
            sums[2 + channel] += value
        if chroma:
            hue = (g - b) / chroma % 6 if high == r else 2 + (b - r) / chroma if high == g else 4 + (r - g) / chroma
            weight = chroma ** 1.5  # A small neon sign outweighs a large brown wall.
            start = 5 + 4 * (round(hue * HUES / 6) % HUES)
            for offset, value in enumerate((weight, weight * r, weight * g, weight * b)):
                sums[start + offset] += value
    return sums


def scene_color(sums):
    """Return the strongest color of a scene, as bright as the scene."""
    count, energy = sums[:2]
    if not count:
        return BLACK
    hues = [sums[5 + 4 * hue:9 + 4 * hue] for hue in range(HUES)]
    # Neighboring hues belong together, and index -1 wraps around the color circle.
    groups = [[sum(values) for values in zip(hues[i - 1], hues[i], hues[(i + 1) % HUES], strict=True)]
              for i in range(HUES)]
    strongest = max(groups, key=lambda group: group[0])
    mixed = [strong + GREY_WEIGHT * plain for strong, plain in zip(strongest[1:], sums[2:5], strict=True)]
    grey = (54 * mixed[0] + 183 * mixed[1] + 19 * mixed[2]) / 256
    vivid = [max(0.0, grey + SATURATION * (channel - grey)) for channel in mixed]
    peak = PEAK * ((energy / count) ** .5 / 255) ** GAMMA
    if peak < DARK_BELOW:
        return BLACK
    return tuple(round(channel * peak / max(vivid)) for channel in vivid)


class Ambience:
    """Choose a new color only after the scene itself has changed.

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
        self.moved = 0.0  # Seconds of moving picture since the last change.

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
            self.history.append((self.moved, summarize(points)))
        while self.history and self.moved - self.history[0][0] > PAN_SECONDS:
            self.history.popleft()
        new = self.settled()
        if new is not None and (self.color is None or differs(new, self.color)):
            self.color = new
            self.restart()  # The next change needs its own evidence.

    def settled(self):
        """Return the color of a steady scene, or the strongest color of a long camera move."""
        for seconds, agreement in ((SCENE_SECONDS, AGREEMENT), (PAN_SECONDS, 0)):
            if self.moved < seconds:
                continue
            pictures = [picture for at, picture in self.history if self.moved - at <= seconds]
            color = scene_color([sum(values) for values in zip(*pictures, strict=True)])
            if sum(not differs(scene_color(picture), color) for picture in pictures) >= agreement * len(pictures):
                return color
        return None
