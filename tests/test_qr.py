# -*- coding: utf-8 -*-
"""QR encoder. The digests are of symbols that zxing-cpp decoded and that equal
the ones of Nayuki's original library module by module (see the handoff report)."""
import hashlib
import struct
import zlib

import pytest

from core import qr


def digest(modules):
    return hashlib.sha256("\n".join("".join("01"[d] for d in row) for row in modules)
                          .encode()).hexdigest()[:16]


# URL length: (modules per side, digest); one per version, and the usual 69
VECTORS = {14: (21, "dc4f450ee6a44455"),
           26: (25, "f077aa9be606d60a"),
           42: (29, "72ce68e04134dd24"),
           62: (33, "0f14de2dcc524772"),
           69: (37, "26f559128e5f3bd6"),
           84: (37, "066860268b53ee46"),
           106: (41, "f4b1971591299d36")}


@pytest.mark.parametrize("length", VECTORS)
def test_symbols(length):
    size, expected = VECTORS[length]
    modules = qr.encode(("http://192.168.1.20:43210/" + "aB3-_xYz" * 12)[:length])
    assert (len(modules), digest(modules)) == (size, expected)


def test_too_long():
    with pytest.raises(ValueError):
        qr.encode("a" * 107)


def test_reed_solomon_published_vector():
    """HELLO WORLD at 1-M, https://www.thonky.com/qr-code-tutorial/error-correction-coding"""
    data = [32, 91, 11, 120, 209, 114, 220, 77, 67, 64, 236, 17, 236, 17, 236, 17]
    assert qr._remainder(data, qr._divisor(10)) == [196, 35, 39, 119, 235, 215, 231, 226, 93, 23]


def test_png():
    modules = qr.encode("x")
    data = qr.png(modules, scale=2)
    side = (21 + 8) * 2
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack(">II", data[16:24]) == (side, side)
    size, = struct.unpack(">I", data[33:37])
    raw = zlib.decompress(data[41:41 + size])
    stride = 1 + side * 3
    assert len(raw) == stride * side
    pixel = [[raw[y * 2 * stride + 1 + x * 6] == 0 for x in range(4, 25)] for y in range(4, 25)]
    assert pixel == modules
