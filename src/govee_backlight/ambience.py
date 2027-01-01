"""Steady room colors from a game picture. No desktop or network I/O."""

from collections import deque
from typing import NamedTuple

from .lighting import BLACK
from .processing import HEIGHT, WIDTH, channel_delta, frame_valid, slot_positions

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
AGREEMENT = .7
HUES = 12
COLORS = 3
VIVID = 1.25  # Above 1, a vivid area counts more than a dull one of the same size.
MIN_SHARE = .2  # A further color needs this share of the weight of the strongest one.
GONE_SHARE, NEW_SHARE = .08, .45  # Far from MIN_SHARE, so that a color does not come and go.
GREY_WEIGHT = 40  # Share of the plain picture in a color. A higher value gives paler colors.
SATURATION = 1.5
NEAR_COLOR = .35  # Largest channel difference between two colors of full brightness that look alike.
NEAR_LEVEL = .35  # Largest difference in brightness, as a share of the brighter one.
PEAK, DARK_LEVEL, FULL_LEVEL = 240, 10, 206
DARK_BELOW, LIT_ABOVE = 24, 34  # Peak channel. The gap stops switching around the limit.
BLEND = .12  # Half the width of the blend between two colors, as a share of the wall.
LONGEST_STEP = 1.0  # Count a gap between two pictures as at most this many seconds.
PLAIN = 5  # Count, energy and the plain color come before the hues.
FIELDS = 6  # Weight, weighted color and weighted position of each hue.


class Light(NamedTuple):
    wall: tuple
    pc: tuple
    colors: tuple  # The colors of the scene, strongest first.


DARK = Light((BLACK,) * 33, BLACK, ())


class Tone(NamedTuple):
    color: tuple
    weight: float
    x: float
    y: float


def hue_index(r, g, b, high, chroma):
    hue = (g - b) / chroma % 6 if high == r else 2 + (b - r) / chroma if high == g else 4 + (r - g) / chroma
    return round(hue * HUES / 6) % HUES


def summarize(points):
    """Reduce a picture to sums that add up over time: count, energy, plain color and one group per hue."""
    width = len(COLUMNS)
    spots = [(rgb, index % width, index // width) for index, rgb in enumerate(points)]
    spots.sort(key=lambda spot: 54 * spot[0][0] + 183 * spot[0][1] + 19 * spot[0][2])
    limit = len(points) * (1 - HIGHLIGHTS)
    sums = [0.0] * (PLAIN + FIELDS * HUES)
    for index, ((r, g, b), x, y) in enumerate(spots):
        high, low = max(r, g, b), min(r, g, b)
        chroma = high - low
        if index >= limit and chroma < PALE * high:
            continue
        sums[0] += 1
        sums[1] += high * high
        sums[2] += r
        sums[3] += g
        sums[4] += b
        if chroma:
            weight = chroma ** VIVID
            start = PLAIN + FIELDS * hue_index(r, g, b, high, chroma)
            for offset, value in enumerate((1, r, g, b, x / width, y / len(ROWS))):
                sums[start + offset] += weight * value
    return sums


def brightness(sums):
    """Return the peak channel for a scene. It rises fast from dark to dim and slowly after that."""
    level = (sums[1] / sums[0]) ** .5 if sums[0] else 0
    peak = PEAK * min(1, max(0, level - DARK_LEVEL) / (FULL_LEVEL - DARK_LEVEL)) ** .5
    return peak if peak >= DARK_BELOW else 0


def find_tones(sums):
    """Return up to three colors at full brightness, strongest first."""
    hues = [sums[PLAIN + FIELDS * hue:PLAIN + FIELDS * (hue + 1)] for hue in range(HUES)]
    groups = []
    while len(groups) < COLORS:
        # Neighboring hues belong together, and index -1 wraps around the color circle.
        best = max(range(HUES), key=lambda i: hues[i - 1][0] + hues[i][0] + hues[(i + 1) % HUES][0])
        members = (best - 1, best, (best + 1) % HUES)
        group = [sum(hues[i][field] for i in members) for field in range(FIELDS)]
        if groups and group[0] < MIN_SHARE * groups[0][0] or not group[0]:
            break
        groups.append(group)
        for i in members:
            hues[i] = [0.0] * FIELDS
    weights = sum(group[0] for group in groups)
    tones = []
    for weight, *color, x, y in groups or [[1.0, 0.0, 0.0, 0.0, .5, .5]]:
        share = weight / weights if weights else 1
        mixed = [strong + GREY_WEIGHT * share * plain for strong, plain in zip(color, sums[2:5], strict=True)]
        grey = (54 * mixed[0] + 183 * mixed[1] + 19 * mixed[2]) / 256
        vivid = [max(0.0, grey + SATURATION * (channel - grey)) for channel in mixed]
        tone = Tone(tuple(channel / max(*vivid, 1e-9) for channel in vivid), weight, x / weight, y / weight)
        if not any(alike(tone.color, other.color) for other in tones):
            tones.append(tone)
    return tones


def alike(a, b):
    return channel_delta(a, b) < NEAR_COLOR


def arrange(tones):
    """Give each color one part of the wall, on the side of the picture where it is."""
    # Use the direction that separates the colors best: left to right, or top to bottom.
    vertical = max(t.y for t in tones) - min(t.y for t in tones) > max(t.x for t in tones) - min(t.x for t in tones)
    ordered = sorted(tones, key=lambda tone: tone.y if vertical else tone.x)
    # The square root keeps a small color visible.
    widths = [tone.weight ** .5 for tone in ordered]
    edges = [sum(widths[:i + 1]) / sum(widths) for i in range(len(widths) - 1)]
    wall = []
    for position in slot_positions():
        along = position[1] if vertical else position[0]
        color = ordered[0].color
        for edge, tone in zip(edges, ordered[1:], strict=True):
            part = min(1, max(0, (along - edge) / (2 * BLEND) + .5))
            part *= part * (3 - 2 * part)
            color = tuple(a + part * (b - a) for a, b in zip(color, tone.color, strict=True))
        wall.append(color)
    return wall


def scaled(color, peak):
    return tuple(round(channel * peak) for channel in color)


def make_light(tones, peak):
    if not peak:
        return DARK
    # The PC shows the second color, so that it completes the wall.
    return Light(tuple(scaled(color, peak) for color in arrange(tones)),
                 scaled(tones[min(1, len(tones) - 1)].color, peak),
                 tuple(scaled(tone.color, peak) for tone in tones))


def hue_weight(sums, color):
    """Return the weight of the hues around a color."""
    high, low = max(color), min(color)
    if high == low:
        return sum(sums[PLAIN::FIELDS])
    r, g, b = color
    center = hue_index(r, g, b, high, high - low)
    return sum(sums[PLAIN + FIELDS * ((center + step) % HUES)] for step in (-1, 0, 1))


class Ambience:
    """Choose new colors only after the scene itself has changed.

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
        self.light = None
        self.tones, self.peak = [], 0
        self.pause()

    def pause(self):
        """Forget recent pictures but keep the scene."""
        self.previous = self.black_since = self.seen_at = None
        self.restart()

    def restart(self):
        self.history = deque()
        self.steady_at = 0.0  # When the picture last was steady, on the clock below.
        self.moved = 0.0  # Seconds of moving picture since the last change.

    def apply(self, pixels, stride, offset, now):
        if not self.paused:
            self.observe(self.sample(pixels, stride, offset), now)
        return self.light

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
                self.show([], 0)
            return
        self.black_since = None
        moving = previous is not None and MOVING_SHARE * len(points) <= sum(
            channel_delta(a, b) > MOVING_DELTA for a, b in zip(points, previous, strict=True))
        if moving or self.light is None:
            self.moved += step
            self.history.append((self.moved, summarize(points)))
        while self.history and self.moved - self.history[0][0] > PAN_SECONDS:
            self.history.popleft()
        scene = self.settled()
        if scene is not None and (self.light is None or self.changed(*scene)):
            self.show(scene[1], scene[2])

    def show(self, tones, peak):
        self.tones, self.peak = tones, peak
        self.light = make_light(tones, peak)
        self.restart()  # The next change needs its own evidence.

    def settled(self):
        """Return the sums, colors and brightness of a steady scene or of a long camera move."""
        for seconds, agreement in ((SCENE_SECONDS, AGREEMENT), (PAN_SECONDS, 0)):
            # A camera move starts after the last steady scene, so it never mixes an old scene with a new one.
            if self.moved - (0 if agreement else self.steady_at) < seconds:
                continue
            pictures = [picture for at, picture in self.history if self.moved - at <= seconds]
            sums = [sum(values) for values in zip(*pictures, strict=True)]
            tones, peak = find_tones(sums), brightness(sums)
            if not agreement:
                return sums, tones, peak
            if agreement * len(pictures) <= sum(self.fits(picture, tones, peak) for picture in pictures):
                self.steady_at = self.moved
                return sums, tones, peak
        return None

    @staticmethod
    def fits(picture, tones, peak):
        """Report whether one picture belongs to the same scene as the sum of several."""
        level = brightness(picture)
        if not peak or not level:
            return peak == level
        strongest = find_tones(picture)[0]
        # Every color must be in the picture. Otherwise two scenes in a row look like one with both colors.
        return (abs(level - peak) <= NEAR_LEVEL * max(level, peak)
                and any(alike(strongest.color, tone.color) for tone in tones)
                and all(hue_weight(picture, tone.color) >= GONE_SHARE * strongest.weight for tone in tones))

    def changed(self, sums, tones, peak):
        """Report a change that is worth a visible fade."""
        if not peak or not self.peak:
            return peak >= LIT_ABOVE or not peak and bool(self.peak)
        if abs(peak - self.peak) > NEAR_LEVEL * max(peak, self.peak):
            return True
        strongest = tones[0].weight
        if any(tone.weight >= NEW_SHARE * strongest and not any(alike(tone.color, old.color) for old in self.tones)
               for tone in tones):
            return True
        # A shown color is gone when almost nothing in the scene has its hue.
        return any(not any(alike(old.color, tone.color) for tone in tones)
                   and hue_weight(sums, old.color) < GONE_SHARE * strongest for old in self.tones)
