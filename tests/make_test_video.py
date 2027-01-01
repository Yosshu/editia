#!/usr/bin/env python3
"""頭、体、背景の順に少しずつ描かれていく、メイキング風のテスト動画を作る。

絵は図形だけで描いた、くまのようなキャラクター。標準機能と ffmpeg だけで動く。
"""
from __future__ import annotations

import argparse
import math
import subprocess
import sys

PAPER = (252, 250, 244)
LINE = (58, 44, 40)
FUR = (214, 160, 104)
CREAM = (250, 226, 190)
BLUE = (74, 134, 214)
SKY = (188, 224, 244)
GRASS = (150, 200, 116)
SUN = (250, 196, 72)


class Canvas:
    def __init__(self, width: int, height: int):
        self.w, self.h = width, height
        self.pixels = bytearray(bytes(PAPER) * (width * height))
        # 描いた所の印。背景は、印のない所だけを塗る
        self.used = bytearray(width * height)

    def dab(self, cx: float, cy: float, radius: float, color: tuple, inside=None, behind: bool = False) -> None:
        """丸い筆を1回置く。inside(y) は、その行で塗ってよい範囲を返す。"""
        paint = bytes(color)
        for y in range(max(0, int(cy - radius)), min(self.h, int(cy + radius) + 1)):
            half = math.sqrt(max(0.0, radius * radius - (y - cy) ** 2))
            x0, x1 = max(0, int(cx - half)), min(self.w, int(cx + half) + 1)
            if inside:
                low, high = inside(y)
                x0, x1 = max(x0, int(low)), min(x1, int(high))
            if x1 <= x0:
                continue
            row = y * self.w
            if not behind:
                self.pixels[(row + x0) * 3:(row + x1) * 3] = paint * (x1 - x0)
                self.used[row + x0:row + x1] = b"\1" * (x1 - x0)
            elif not any(self.used[row + x0:row + x1]):
                self.pixels[(row + x0) * 3:(row + x1) * 3] = paint * (x1 - x0)
            else:
                for x in range(x0, x1):
                    if not self.used[row + x]:
                        self.pixels[(row + x) * 3:(row + x) * 3 + 3] = paint


def ellipse(cx, cy, rx, ry, start=0.0, end=360.0):
    steps = max(12, int((rx + ry) * abs(end - start) / 360 * 3.2 / 3))
    return [(cx + rx * math.cos(math.radians(start + (end - start) * i / steps)),
             cy + ry * math.sin(math.radians(start + (end - start) * i / steps))) for i in range(steps + 1)]


def spans(cx, cy, rx, ry):
    def inside(y):
        if abs(y - cy) >= ry:
            return 0, 0
        half = rx * math.sqrt(1 - ((y - cy) / ry) ** 2)
        return cx - half, cx + half
    return inside


def hatch(x0, y0, x1, y1, step):
    """左右に往復しながら塗る道筋。"""
    points, y, right = [], y0, True
    while y <= y1:
        count = max(2, int((x1 - x0) / (step * 0.8)))
        row = [(x0 + (x1 - x0) * i / count, y + step * 0.3 * math.sin(i)) for i in range(count + 1)]
        points += row if right else row[::-1]
        y, right = y + step, not right
    return points


def drawing(w: int, h: int) -> list:
    """描く順番。[(場面, 色, 筆の太さ, 点の並び, 塗ってよい範囲, 背景か)]"""
    unit = min(w / 540, h / 720)
    ox, oy = w / 2, h / 2 - 360 * unit

    def p(x, y):
        return ox + (x - 270) * unit, oy + y * unit

    def e(x, y, rx, ry, a=0.0, b=360.0):
        cx, cy = p(x, y)
        return ellipse(cx, cy, rx * unit, ry * unit, a, b)

    def s(x, y, rx, ry):
        cx, cy = p(x, y)
        return spans(cx, cy, rx * unit, ry * unit)

    def area(x, y, rx, ry, step):
        (ax, ay), (bx, by) = p(x - rx, y - ry), p(x + rx, y + ry)
        return hatch(ax, ay, bx, by, step * unit)

    thin, wide = 4 * unit, 15 * unit
    out = [
        ("head", LINE, thin, e(270, 200, 118, 104), None, False),
        ("head", LINE, thin, e(178, 112, 38, 38), None, False),
        ("head", LINE, thin, e(362, 112, 38, 38), None, False),
        ("head", FUR, wide, area(178, 112, 35, 35, 14), s(178, 112, 35, 35), False),
        ("head", FUR, wide, area(362, 112, 35, 35, 14), s(362, 112, 35, 35), False),
        ("head", FUR, wide, area(270, 200, 115, 101, 14), s(270, 200, 115, 101), False),
        ("head", CREAM, wide, area(270, 238, 50, 36, 12), s(270, 238, 50, 36), False),
        ("head", LINE, 11 * unit, e(226, 186, 2, 2), None, False),
        ("head", LINE, 11 * unit, e(314, 186, 2, 2), None, False),
        ("head", LINE, 9 * unit, e(270, 222, 6, 3), None, False),
        ("head", LINE, thin, e(270, 236, 22, 16, 20, 160), None, False),
        ("body", LINE, thin, e(270, 430, 128, 134), None, False),
        ("body", BLUE, wide, area(270, 430, 125, 131, 14), s(270, 430, 125, 131), False),
        ("body", LINE, thin, e(150, 392, 32, 62), None, False),
        ("body", BLUE, wide, area(150, 392, 29, 59, 12), s(150, 392, 29, 59), False),
        ("body", LINE, thin, e(390, 392, 32, 62), None, False),
        ("body", BLUE, wide, area(390, 392, 29, 59, 12), s(390, 392, 29, 59), False),
        ("body", LINE, thin, e(208, 574, 52, 30), None, False),
        ("body", FUR, wide, area(208, 574, 49, 27, 12), s(208, 574, 49, 27), False),
        ("body", LINE, thin, e(332, 574, 52, 30), None, False),
        ("body", FUR, wide, area(332, 574, 49, 27, 12), s(332, 574, 49, 27), False),
    ]
    ground = h * 0.74
    big = 34 * unit
    out += [
        ("back", SKY, big, hatch(0, 0, w, ground, big * 1.3), None, True),
        ("back", GRASS, big, hatch(0, ground + big * 0.6, w, h, big * 1.3), None, True),
        ("back", SUN, 26 * unit, ellipse(w - 70 * unit, 76 * unit, 16 * unit, 16 * unit), None, True),
    ]
    return out


SHARES = {"head": 0.32, "body": 0.31, "back": 0.37}


def frames(w: int, h: int, count: int, pause: int = 0):
    canvas = Canvas(w, h)
    moving = count - pause
    strokes = drawing(w, h)
    done = 0.0
    for scene, share in SHARES.items():
        dabs = [(c, r, x, y, inside, behind) for name, c, r, pts, inside, behind in strokes if name == scene
                for x, y in pts]
        first, last = round(done * moving), round((done + share) * moving)
        done += share
        for number in range(first, last):
            a = len(dabs) * (number - first) // (last - first)
            b = len(dabs) * (number + 1 - first) // (last - first)
            for c, r, x, y, inside, behind in dabs[a:b]:
                canvas.dab(x, y, r, c, inside, behind)
            yield canvas.pixels
    for _ in range(pause):
        yield canvas.pixels


def make(path: str, width: int = 1080, height: int = 1440, seconds: float = 57, fps: int = 30,
         audio: bool = False, pause: float = 0, extra_out: list = None, ffmpeg: str = "ffmpeg") -> None:
    """動画を書く。絵は半分の大きさで描き、書き出すときに広げる。"""
    w, h = width // 2, height // 2
    args = [ffmpeg, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "-"]
    if audio:
        args += ["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={seconds}"]
    args += ["-vf", f"scale={width}:{height}:flags=lanczos:out_color_matrix=bt709:out_range=tv"]
    args += ["-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv"]
    args += extra_out or ["-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p"]
    if audio:
        args += ["-c:a", "aac", "-shortest"]
    process = subprocess.Popen(args + [str(path)], stdin=subprocess.PIPE)
    for picture in frames(w, h, round(seconds * fps), round(pause * fps)):
        process.stdin.write(picture)
    process.stdin.close()
    if process.wait() != 0:
        raise SystemExit("テスト動画を作れませんでした")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out")
    parser.add_argument("--size", default="1080x1440")
    parser.add_argument("--seconds", type=float, default=57)
    parser.add_argument("--fps", type=int, default=30)
    parser.add_argument("--pause", type=float, default=0, help="描き終わってから止まっている秒数")
    parser.add_argument("--audio", action="store_true")
    a = parser.parse_args()
    width, height = map(int, a.size.split("x"))
    make(a.out, width, height, a.seconds, a.fps, a.audio, a.pause)
    sys.exit(0)
