"""Small-frame region sampling and adaptive filters. No desktop or network I/O."""

import math
import tomllib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

WIDTH, HEIGHT = 96, 54

# Traversal starts at bottom-left, goes right, up, left and down.
# The observer counted 12/6/12/6 groups of 3 LEDs. Payload order is
# reversed; the observed shared corners match the exceptional records 22,
# 17 and 6. Bottom-left has two independent groups (33 and 1).
EDGE_SLOTS = {
    'bottom': tuple(range(33, 21, -1)),
    'right': tuple(range(22, 16, -1)),
    'top': tuple(range(17, 5, -1)),
    'left': tuple(range(6, 0, -1)),
}
DEPTH = .08
POINTS = (-1, -.5, 0, .5, 1)


@dataclass(frozen=True)
class Profile:
    fps: int = 24
    brightness: float = .65
    saturation: float = 1.30
    gamma: float = 1.20
    smoothing_ms: int = 85
    black_hold_ms: int = 150
    fast_delta: int = 48
    black_bars: bool = True
    limit_source_fps: bool = True
    left_y_offset: float = 0.0
    right_y_offset: float = 0.0
    top_x_offset: float = 0.0
    bottom_x_offset: float = 0.0

    @classmethod
    def load(cls, path):
        try:
            with Path(path).open('rb') as stream:
                data = tomllib.load(stream)
        except FileNotFoundError:
            return cls()
        except (ValueError, OSError) as error:
            raise RuntimeError(f'{path}: {error}') from error
        if unknown := set(data) - set(cls.__dataclass_fields__):
            raise RuntimeError(f'{path}: unknown settings: {", ".join(sorted(unknown))}')
        limits = {'fps': (int, 10, 60), 'brightness': (float, .05, 1.0), 'saturation': (float, 0, 2),
                  'gamma': (float, .5, 2), 'smoothing_ms': (int, 0, 500), 'black_hold_ms': (int, 0, 1000),
                  'fast_delta': (int, 1, 255), 'left_y_offset': (float, -.25, .25),
                  'right_y_offset': (float, -.25, .25), 'top_x_offset': (float, -.25, .25),
                  'bottom_x_offset': (float, -.25, .25)}
        for key, value in data.items():
            if key not in limits:
                if type(value) is not bool:
                    raise RuntimeError(f'{path}: {key} must be true or false')
                continue
            dtype, low, high = limits[key]
            types = (int, float) if dtype is float else (int,)
            if type(value) not in types or not low <= value <= high:
                raise RuntimeError(f'{path}: {key} must be {low}–{high}')
        return cls(**data)


def axis_pixels(center, half_width, pixels):
    return tuple(max(0, min(pixels - 1, int((center + point * half_width) * pixels))) for point in POINTS)


@lru_cache(maxsize=32)
def sample_offsets(stride, inset, left_y, right_y, top_x, bottom_x):
    regions = [[] for _ in range(33)]
    shift = {'bottom': bottom_x, 'right': right_y, 'top': top_x, 'left': left_y}
    content_height = HEIGHT - 2 * inset
    for edge, slots in EDGE_SLOTS.items():
        horizontal = edge in ('bottom', 'top')
        half_width = .35 / len(slots)  # Stay inside each physical group's own bin.
        for position, slot in enumerate(slots):
            axis = (position + .5) / len(slots)
            if edge in ('top', 'right'):
                axis = 1 - axis
            axis += shift[edge] * math.sin(math.pi * axis) ** 2
            if horizontal:
                x, y = axis, DEPTH if edge == 'top' else 1 - DEPTH
                dx, dy = half_width, .04
            else:
                x, y = DEPTH if edge == 'left' else 1 - DEPTH, axis
                dx, dy = .04, half_width
            cols, rows = axis_pixels(x, dx, WIDTH), axis_pixels(y, dy, content_height)
            regions[slot - 1].extend((inset + row) * stride + col * 4 for row in rows for col in cols)
    # Shared corner slots have two equally weighted sample patches because
    # their two physical groups cannot display different colors.
    return tuple(tuple(region) for region in regions)


@lru_cache(maxsize=1)
def slot_positions():
    """Return where each strip slot is on the monitor: x from the left and y from the top, 0 to 1."""
    spots = [[] for _ in range(33)]
    for edge, slots in EDGE_SLOTS.items():
        for position, slot in enumerate(slots):
            axis = (position + .5) / len(slots)
            spots[slot - 1].append({'bottom': (axis, 1.0), 'right': (1.0, 1 - axis),
                                    'top': (1 - axis, 0.0), 'left': (0.0, axis)}[edge])
    return tuple(tuple(sum(values) / len(spot) for values in zip(*spot, strict=True)) for spot in spots)


def frame_valid(pixels, stride, offset):
    return stride >= WIDTH * 4 and offset >= 0 and len(pixels) >= offset + stride * (HEIGHT - 1) + WIDTH * 4


def sample_colors(pixels, stride, offset=0, inset=0, *, left_y=0.0, right_y=0.0, top_x=0.0, bottom_x=0.0):
    if not frame_valid(pixels, stride, offset):
        raise RuntimeError('invalid RGBx frame stride or size')
    colors = []
    for region in sample_offsets(stride, inset, left_y, right_y, top_x, bottom_x):
        r = g = b = 0
        for pos in region:
            pos += offset
            r += pixels[pos]
            g += pixels[pos + 1]
            b += pixels[pos + 2]
        n = len(region)
        colors.append((r // n, g // n, b // n))
    return colors


def letterbox(pixels, stride, offset):
    """Approximate symmetric horizontal bars; no screen metadata or OCR."""
    def bright_points(y, threshold):
        row = offset + y * stride
        return sum(max(pixels[p], pixels[p + 1], pixels[p + 2]) > threshold
                   for x in range(8, WIDTH - 7, 8) for p in (row + x * 4,))

    if max(bright_points(y, 22) for y in (HEIGHT // 3, HEIGHT // 2, 2 * HEIGHT // 3)) < 4:
        return None  # Ambiguous dark frame: don't introduce a new crop or reset a known one.

    def black_rows(top):
        for index in range(14):
            if bright_points(index if top else HEIGHT - 1 - index, 14) >= 2:
                return index
        return 14

    top, bottom = black_rows(True), black_rows(False)
    if min(top, bottom) >= 2 and max(top, bottom) < 14 and abs(top - bottom) <= 1:
        return min(top, bottom)
    return 0


def channel_delta(a, b):
    return max(abs(a[0] - b[0]), abs(a[1] - b[1]), abs(a[2] - b[2]))


class AdaptiveColors:
    def __init__(self, profile):
        self.profile = profile
        self.current = None
        self.at = None
        self.inset = 0
        self.candidate = self.candidate_at = None
        self.next_bar_check = 0.0
        self.black_since = None
        self.black_holds = 0
        self.curve = tuple(round(255 * profile.brightness * (i / 255) ** profile.gamma) for i in range(256))

    def update_inset(self, pixels, stride, offset, now):
        if not self.profile.black_bars or now < self.next_bar_check:
            return
        self.next_bar_check = now + .17
        if not frame_valid(pixels, stride, offset):
            raise RuntimeError('invalid RGBx frame stride or size')
        candidate = letterbox(pixels, stride, offset)
        if candidate is None:
            self.candidate = None
            return
        if candidate != self.candidate:
            self.candidate, self.candidate_at = candidate, now
        elif self.candidate_at is not None and now - self.candidate_at >= .45:
            self.inset = candidate

    def held(self, corrected, now):
        """Keep the last colors through an isolated near-black frame.

        A torn or cleared PipeWire buffer samples as black for one frame. The
        user sees that as a blink. Real black content still arrives, because a
        hold lasting `black_hold_ms` lets the frame through and an already dark
        output is never held.
        """
        if not self.profile.black_hold_ms or self.current is None:
            self.black_since = None
            return False
        if max(max(color) for color in corrected) > 2:
            self.black_since = None
            return False
        if max(max(color) for color in self.current) <= 8:
            return False
        if self.black_since is None:
            self.black_since = now
        if now - self.black_since < self.profile.black_hold_ms / 1000:
            self.black_holds += 1
            return True
        return False

    def output(self):
        return tuple(tuple(round(color) for color in rgb) for rgb in (self.current or ()))

    def apply(self, pixels, stride, offset, now):
        self.update_inset(pixels, stride, offset, now)
        sampled = sample_colors(pixels, stride, offset, self.inset,
                                left_y=self.profile.left_y_offset, right_y=self.profile.right_y_offset,
                                top_x=self.profile.top_x_offset, bottom_x=self.profile.bottom_x_offset)
        saturation = self.profile.saturation
        curve = self.curve
        corrected = []
        for r, g, b in sampled:
            lum = (54 * r + 183 * g + 19 * b) // 256
            rgb = tuple(curve[max(0, min(255, round(lum + saturation * (color - lum))))] for color in (r, g, b))
            corrected.append(rgb)
        if self.held(corrected, now):
            self.at = now
            return self.output()
        if self.current is None or self.at is None or not self.profile.smoothing_ms:
            self.current = corrected
        else:
            # Exponential filtering stable across frame rates. Scene cuts and
            # large local changes bypass the filter.
            weight = -math.expm1(-min(max(now - self.at, 0), .5) * 1000 / self.profile.smoothing_ms)
            self.current = [target if channel_delta(target, old) >= self.profile.fast_delta or max(target) <= 2
                            else tuple(a + weight * (b - a) for a, b in zip(old, target, strict=True))
                            for old, target in zip(self.current, corrected, strict=True)]
        self.at = now
        return self.output()
