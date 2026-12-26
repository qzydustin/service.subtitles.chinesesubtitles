# -*- coding: utf-8 -*-
"""Zimuku's digit image solver. The site only asks under throttling, so live
tests cannot cover it reliably; synthetic images keep the logic intact."""
import base64
import struct

import pytest

from core.providers.zimuku import ZimukuSolver


def bmp_with_digits(painted_per_char):
    """[(char_index, painted_point_indices)] -> synthetic captcha BMP.

    Painting the template's 1-points black makes template matching hit that digit.
    """
    W, H, STRIDE = 100, 27, 300
    buf = bytearray(b"\xff" * (54 + STRIDE * H))
    struct.pack_into("<2sIHHI", buf, 0, b"BM", len(buf), 0, 0, 54)
    struct.pack_into("<IiiHHIIiiII", buf, 14, 40, W, H, 1, 24, 0, STRIDE * H, 0, 0, 0, 0)
    for char_idx, painted in painted_per_char:
        for pt_idx in painted:
            px, py = ZimukuSolver.SAMPLE_POINTS[pt_idx]
            x, y = char_idx * 20 + px, py
            offset = 54 + (H - 1 - y) * STRIDE + x * 3
            buf[offset:offset + 3] = b"\x00\x00\x00"
    return base64.b64encode(bytes(buf)).decode()


def test_zimuku_solver_template_match():
    # '0' [1,1,1,1,1,1,1,1,0]; '7' [1,0,1,0,0,0,0,0,0]; '3' [1,0,1,1,0,1,1,0,0]
    b64 = bmp_with_digits([(0, range(8)), (1, (0, 2)), (2, (0, 2, 3, 5, 6))])
    text = ZimukuSolver(b64).recognize()
    # trailing unpainted chars are unstable; no '1'/'4' in the first three
    # so the narrow-glyph offset stays zero
    assert text[:3] == "073", text


@pytest.mark.parametrize("data", [b"", b"GIF89a" + b"\0" * 60, b"BM" + b"\0" * 60])
def test_zimuku_solver_refuses_other_images(data):
    with pytest.raises(ValueError):
        ZimukuSolver(base64.b64encode(data).decode())
