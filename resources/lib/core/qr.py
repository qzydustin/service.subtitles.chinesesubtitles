# -*- coding: utf-8 -*-
"""QR code of a short text, as a PNG.

The encoder is a trimmed and rewritten version of the Python port of
"QR Code generator library" by Project Nayuki, commit 9a217d4 (2026-11-03),
https://github.com/nayuki/QR-Code-generator/blob/master/python/qrcodegen.py
Kept: byte mode, error correction level M, versions 1 to 6 (106 bytes),
which is enough for a LAN address with a token. In that range all blocks of
a symbol have the same length, there is at most one alignment pattern and no
version field. Its licence:

Copyright (c) Project Nayuki. (MIT License)
https://www.nayuki.io/page/qr-code-generator-library

Permission is hereby granted, free of charge, to any person obtaining a copy of
this software and associated documentation files (the "Software"), to deal in
the Software without restriction, including without limitation the rights to
use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of
the Software, and to permit persons to whom the Software is furnished to do so,
subject to the following conditions:
- The above copyright notice and this permission notice shall be included in
  all copies or substantial portions of the Software.
- The Software is provided "as is", without warranty of any kind, express or
  implied, including but not limited to the warranties of merchantability,
  fitness for a particular purpose and noninfringement. In no event shall the
  authors or copyright holders be liable for any claim, damages or other
  liability, whether in an action of contract, tort or otherwise, arising from,
  out of or in connection with the Software or the use or other dealings in the
  Software.
"""
import itertools
import struct
import zlib

# version: (codewords in the symbol, blocks, error correction codewords per block), level M
_VERSIONS = {1: (26, 1, 10), 2: (44, 1, 16), 3: (70, 1, 26),
             4: (100, 2, 18), 5: (134, 2, 24), 6: (172, 4, 16)}
_MASKS = (lambda x, y: (x + y) % 2,
          lambda x, y: y % 2,
          lambda x, y: x % 3,
          lambda x, y: (x + y) % 3,
          lambda x, y: (x // 3 + y // 2) % 2,
          lambda x, y: x * y % 2 + x * y % 3,
          lambda x, y: (x * y % 2 + x * y % 3) % 2,
          lambda x, y: ((x + y) % 2 + x * y % 3) % 2)
_FINDER_LIKE = ([True, False, True, True, True, False, True, False, False, False, False],
                [False, False, False, False, True, False, True, True, True, False, True])
_QUIET = 4      # light modules the standard wants around the symbol


def encode(text):
    """Rows of modules, True for dark. ValueError beyond 106 UTF-8 bytes."""
    data = text.encode("utf-8")
    for version, (total, blocks, ecc_len) in _VERSIONS.items():
        capacity = total - blocks * ecc_len
        if len(data) + 2 <= capacity:   # mode, length and terminator take two bytes
            break
    else:
        raise ValueError("too long for a QR code of version 6")
    head = 0b0100 << 8 | len(data)
    words = ((head << 8 * len(data) | int.from_bytes(data, "big")) << 4).to_bytes(
        len(data) + 2, "big")
    words += bytes(itertools.islice(itertools.cycle((0xEC, 0x11)), capacity - len(words)))

    size = capacity // blocks
    parts = [words[i:i + size] for i in range(0, capacity, size)]
    divisor = _divisor(ecc_len)
    eccs = [_remainder(part, divisor) for part in parts]
    stream = bytes(b for group in (parts, eccs) for column in zip(*group) for b in column)

    modules, fixed = _function_patterns(version)
    _draw_codewords(modules, fixed, stream)
    return min((_masked(modules, fixed, mask) for mask in range(8)), key=_penalty)


def png(modules, scale=10):
    """PNG file of the modules, with the quiet zone. Plain 8-bit RGB."""
    blank = [False] * (len(modules) + 2 * _QUIET)
    side = [False] * _QUIET
    rows = [blank] * _QUIET + [side + row + side for row in modules] + [blank] * _QUIET
    raw = b"".join((b"\0" + b"".join((b"\0" if dark else b"\xff") * 3 * scale for dark in row))
                   * scale for row in rows)
    width = len(rows) * scale

    def chunk(kind, body):
        checksum = struct.pack(">I", zlib.crc32(kind + body))
        return struct.pack(">I", len(body)) + kind + body + checksum

    header = struct.pack(">IIBBBBB", width, width, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


# ---- error correction: Reed-Solomon over GF(2^8/0x11D) ----

def _multiply(x, y):
    z = 0
    for i in reversed(range(8)):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def _divisor(degree):
    """Generator polynomial, highest power first, without the leading 1."""
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            result[j] = _multiply(result[j], root)
            if j + 1 < degree:
                result[j] ^= result[j + 1]
        root = _multiply(root, 2)
    return result


def _remainder(data, divisor):
    result = [0] * len(divisor)
    for b in data:
        factor = b ^ result.pop(0)
        result.append(0)
        result = [r ^ _multiply(c, factor) for r, c in zip(result, divisor)]
    return result


# ---- drawing ----

def _function_patterns(version):
    """(modules, fixed): the symbol without data, and which modules are not data."""
    size = version * 4 + 17
    modules = [[False] * size for _ in range(size)]
    fixed = [[False] * size for _ in range(size)]

    def draw(x, y, dark):
        modules[y][x], fixed[y][x] = dark, True

    for i in range(size):   # timing
        draw(6, i, i % 2 == 0)
        draw(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):   # finders with their separators
        for dx, dy in itertools.product(range(-4, 5), repeat=2):
            if 0 <= cx + dx < size and 0 <= cy + dy < size:
                draw(cx + dx, cy + dy, max(abs(dx), abs(dy)) not in (2, 4))
    if version > 1:     # alignment
        for dx, dy in itertools.product(range(-2, 3), repeat=2):
            draw(size - 7 + dx, size - 7 + dy, max(abs(dx), abs(dy)) != 1)
    for x, y in _format_places(size):   # reserved here, drawn with the mask
        draw(x, y, False)
    draw(8, size - 8, True)
    return modules, fixed


def _format_places(size):
    """Modules of the 15 format bits, lowest bit first: one copy, then the other."""
    return ([(8, i) for i in (0, 1, 2, 3, 4, 5, 7, 8)] + [(7, 8)]
            + [(14 - i, 8) for i in range(9, 15)]
            + [(size - 1 - i, 8) for i in range(8)]
            + [(8, size - 15 + i) for i in range(8, 15)])


def _draw_codewords(modules, fixed, stream):
    """Fill the free modules in the standard's zigzag; the few left over stay light."""
    size = len(modules)
    bits = (byte >> i & 1 == 1 for byte in stream for i in reversed(range(8)))
    for right in range(size - 1, 0, -2):
        if right <= 6:      # the timing column is skipped
            right -= 1
        upward = (right + 1) & 2 == 0
        for step in range(size):
            y = size - 1 - step if upward else step
            for x in (right, right - 1):
                if not fixed[y][x]:
                    modules[y][x] = next(bits, False)


def _masked(modules, fixed, mask):
    """The finished symbol with one mask and its format bits."""
    flip = _MASKS[mask]
    out = [[dark ^ (not fixed[y][x] and flip(x, y) == 0) for x, dark in enumerate(row)]
           for y, row in enumerate(modules)]
    rem = mask              # level M is 0 in the two bits above the mask
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    bits = (mask << 10 | rem) ^ 0x5412
    for i, (x, y) in enumerate(_format_places(len(out))):
        out[y][x] = bits >> i % 15 & 1 == 1
    return out


def _penalty(modules):
    """The standard's score of what makes a symbol hard to scan; lower is better."""
    size, score = len(modules), 0
    light = [False] * _QUIET
    for line in itertools.chain(modules, map(list, zip(*modules))):
        for _, run in itertools.groupby(line):
            length = len(list(run))
            if length >= 5:
                score += length - 2
        line = light + line + light
        score += 40 * sum(line[i:i + 11] in _FINDER_LIKE for i in range(len(line) - 10))
    for a, b in zip(modules, modules[1:]):
        score += 3 * sum(a[x] == a[x + 1] == b[x] == b[x + 1] for x in range(size - 1))
    dark = sum(map(sum, modules))
    return score + 10 * (abs(dark * 20 - size * size * 10) // (size * size))
