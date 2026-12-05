"""Offline color-pipeline benchmark. Every pixel is generated here, not captured."""

import math
import statistics
import time
from dataclasses import replace

from govee_backlight.backlight import b4
from govee_backlight.processing import HEIGHT, WIDTH, AdaptiveColors, Profile

STRIDE = WIDTH * 4


def rectangle(pixels, x, y, w, h, rgb):
    if x < 0 or y < 0 or x + w > WIDTH or y + h > HEIGHT:
        raise ValueError('rectangle outside fixture')
    row = bytes((*rgb, 0)) * w
    for v in range(y, y + h):
        start = v * STRIDE + x * 4
        pixels[start:start + len(row)] = row


def solid(rgb):
    return bytearray(bytes((*rgb, 0)) * WIDTH * HEIGHT)


def coding(index):
    px = solid((24, 27, 37))
    rectangle(px, 0, 0, WIDTH, 3, (41, 50, 62))
    rectangle(px, 0, 3, 18, HEIGHT - 5, (31, 36, 49))
    rectangle(px, 0, HEIGHT - 2, WIDTH, 2, (22, 50, 85))
    for line, y in enumerate(range(6, 49, 3)):
        rectangle(px, 19 + line % 4, y, 12 + (line * 7 + index // 25) % 46, 1,
                  (110 + (line * 9) % 110, 155, 190 - (line * 5) % 130))
    if index % 20 < 10:
        rectangle(px, 74, 15, 1, 3, (255, 255, 255))
    return px


def music(index):
    px = solid((30, 32, 36))
    palette = [(169, 75, 136), (59, 141, 171), (169, 121, 53), (90, 142, 87)]
    for channel, color in enumerate(palette):
        y = 5 + channel * 12
        for x in range(7, 78, 15):
            rectangle(px, x, y, 12, 8, color)
        level = 1 + int((math.sin(index / 3 + channel) + 1) * 4)
        rectangle(px, 91, y + 8 - level, 3, level, (55, 235, 132))
    rectangle(px, 5 + index % 75, 2, 1, 49, (210, 205, 190))
    return px


def game(index):
    px = solid((49, 98, 180))
    rectangle(px, 0, 18, WIDTH, HEIGHT - 18, (30, 85, 64))
    x = index * 3 % (WIDTH - 25)
    rectangle(px, x, 2, 24, 21, (219, 173, 102))
    rectangle(px, WIDTH - 12, HEIGHT - 8, 9, 4, (225, 225, 216))
    if index % 31 in (0, 1):
        rectangle(px, 0, 0, WIDTH, HEIGHT, (200, 75, 32))
    return px


def movie(index):
    px = solid((0, 0, 0))
    scene = ((80, 26, 111), (23, 129, 169), (132, 100, 55))[(index // 38) % 3]
    rectangle(px, 0, 8, WIDTH, HEIGHT - 16, scene)
    rectangle(px, index * 2 % (WIDTH - 20), 10, 19, 26, (221, 136, 61))
    return px


def benchmark(generator, profile, seconds=6):
    frames = [generator(i) for i in range(profile.fps * seconds)]
    processor = AdaptiveColors(profile)
    duration = []
    for i, pixels in enumerate(frames):
        before = time.perf_counter_ns()
        now = 1 + i / profile.fps
        colors = processor.apply(pixels, STRIDE, 0, now)
        b4(colors)  # Wire cost, as the fixed-rate pump sends every frame.
        duration.append((time.perf_counter_ns() - before) / 1000)
    p95 = statistics.quantiles(duration, n=20, method='inclusive')[18]
    budget = statistics.mean(duration) * profile.fps / 10000
    return p95, budget, processor.inset, processor.black_holds


def main():
    print('Synthetic RGBx fixtures: sampling, filtering and wire encoding only; not capture or device latency.')
    print('Colors stream at the profile rate, so updates/s always equals FPS.')
    print('Case                FPS    p95 µs    1 CPU %   crop px   held')
    for fps in (16, 24, 30):
        profile = replace(Profile(), fps=fps)
        for generator in (coding, music, game, movie):
            p95, budget, crop, held = benchmark(generator, profile)
            print(f'{generator.__name__:18} {profile.fps:4} {p95:9.0f} {budget:10.3f} {crop:9} {held:6}')


if __name__ == '__main__':
    main()
