# -*- coding: utf-8 -*-
"""The official vectors and guards of
https://trac.opensubtitles.org/projects/opensubtitles/wiki/HashSourceCodes (read 2026-12-25)."""
import struct

import pytest
import requests

from core.moviehash import CHUNK, movie_hash

MB = 1 << 20
DATA = bytes((i * i * 31 + i * 7 + (i >> 8)) & 0xFF for i in range(CHUNK))
BREAKDANCE = "https://www.opensubtitles.org/addons/avi/breakdance.avi"


def sparse(size, *pieces):
    """(size, read_range) of a file that is zeros except for (offset, bytes) pieces."""
    def read(offset, length):
        out = bytearray(max(0, min(length, size - offset)))
        for at, data in pieces:
            end = min(at + len(data), offset + len(out))
            for i in range(max(at, offset), end):
                out[i - offset] = data[i - at]
        return bytes(out)
    return size, read


def test_official_almost_empty_file():
    # almost.bin of the reference repository: one byte set in each chunk
    size, read = sparse(MB, (CHUNK - 1, b"\x01"), (MB - CHUNK, b"\x01"))
    assert movie_hash(size, read) == "0100000000100001"


def test_official_leading_zeros_are_kept():
    # zerohash.bin: the first word is solved so that the hash starts with zeros
    data = bytearray((i * 1103515245 + 12345) & 0xFF for i in range(2 * CHUNK))
    mask = (1 << 64) - 1
    total = (len(data) + sum(struct.unpack(f"<{CHUNK // 4}Q", data))) & mask
    first = struct.unpack_from("<Q", data)[0]
    struct.pack_into("<Q", data, 0, (first + (total & (mask >> 16)) - total) & mask)
    assert movie_hash(len(data), lambda at, n: bytes(data[at:at + n])) == "00005f1fe0a14000"


@pytest.mark.parametrize("size, read", [
    sparse(2 * CHUNK - 1, (0, DATA), (CHUNK, DATA[:-1])),                 # small.bin
    sparse(5 << 30),                                                      # placeholder-5gb.bin
    sparse(MB, (0, b"\xff" * CHUNK), (MB - CHUNK, DATA)),                 # head-ff.bin
    sparse(MB, (0, DATA)),                                                # tail-zero.bin
    sparse(MB, (0, DATA), (MB - CHUNK, bytes.fromhex("deadbeefcafef00d") * (CHUNK // 8))),
    (MB, lambda offset, length: DATA[:length - 1]),                       # a short read
])
def test_official_refusals(size, read):
    assert movie_hash(size, read) is None


@pytest.mark.live
def test_live_breakdance_and_large():
    """The two real vectors; large.bin has the same chunks with zeros between."""
    size, chunks = 12909756, {}
    for offset in (0, size - CHUNK):
        resp = requests.get(BREAKDANCE, timeout=30, headers={
            "Range": f"bytes={offset}-{offset + CHUNK - 1}"})
        assert resp.status_code == 206
        chunks[offset > 0] = resp.content

    def read(offset, length):
        return chunks[offset > 0]

    assert movie_hash(size, read) == "8e245d9679d31e12"
    assert movie_hash(5000000000, read) == "8e245d97a3141356"
