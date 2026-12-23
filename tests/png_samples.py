"""只用标准库合成可重复的压缩回归样本。"""

import math
import random
import struct
import zlib


def make_png(width=1600, height=180, compression=0, *, rows=None, alpha=False):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    header = struct.pack(">IIBBBBB", width, height, 8, 6 if alpha else 2, 0, 0, 0)
    if rows is None:
        pixel = b"\x10\x80\xf0\xff" if alpha else b"\x10\x80\xf0"
        rows = [pixel * width] * height
    pixels = b"".join(b"\0" + row for row in rows)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(pixels, compression))
        + chunk(b"IEND", b"")
    )


# 3×5 点阵，避免依赖系统字体。每个数字表示一行的三个像素。
FONT = dict(
    zip(
        "0123456789x[]=+ ",
        "75557 26227 71747 71717 55711 74717 74757 71111 75757 75717 55255 64446 31113 07070 02720 00000".split(),
    )
)


def text(rows, x, y, value, color):
    for char in str(value):
        for j, line in enumerate(FONT[char]):
            for i in range(3):
                if int(line) & (4 >> i):
                    left = 3 * (x + 2 * i)
                    for dy in (0, 1):
                        rows[y + 2 * j + dy][left : left + 6] = color * 2
        x += 8


def chart_png():
    rows = [bytearray(b"\xef\xf2\xf6" * 2560) for _ in range(1440)]
    grid = b"\xda\xe0\xe8"
    rng = random.Random(42)
    for panel in range(9):
        x, y = 40 + panel % 3 * 840, 20 + panel // 3 * 480
        for j in range(440):
            rows[y + j][3 * x : 3 * (x + 800)] = b"\xff" * 2400
            if 20 <= j <= 420:
                for i in range(60, 781, 60):
                    rows[y + j][3 * (x + i) : 3 * (x + i + 1)] = grid
        for j in range(20, 421, 50):
            rows[y + j][3 * (x + 60) : 3 * (x + 780)] = grid * 720
            text(rows, x + 14, y + j - 4, (420 - j) * panel, b"\x32\x43\x54")
        for line, color in enumerate((b"\x20\x60\xee", b"\xf8\x89\x23", b"\x13\xb6\x75")):
            last = 0
            for i in range(720):
                point = int(60 * math.sin(i / 32 + panel + line) + rng.randrange(-10, 11))
                for j in range(min(last, point), max(last, point) + 2):
                    left = 3 * (x + 60 + i)
                    rows[y + 120 + 100 * line + j][left : left + 6] = color * 2
                last = point
    return make_png(2560, 1440, 9, rows=rows)


def code_png():
    rows = [bytearray(b"\x21\x27\x30" * 2560) for _ in range(1440)]
    rng = random.Random(24)
    for n in range(70):
        y = 20 + 20 * n
        text(rows, 20, y, n, b"\x95\x98\xa0")
        text(rows, 80, y, f"x[{n}] = ", b"\x77\xaa\xff")
        text(rows, 160, y, " + ".join(f"x[{rng.randrange(100)}]" for _ in range(9)), b"\xb5\xbc\xcb")
    return make_png(2560, 1440, 1, rows=rows)
