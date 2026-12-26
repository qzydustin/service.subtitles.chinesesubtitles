# -*- coding: utf-8 -*-
"""The OpenSubtitles file hash: size plus the 64-bit words of the first and last 64 KiB.

https://trac.opensubtitles.org/projects/opensubtitles/wiki/HashSourceCodes
"""
import struct

CHUNK = 64 * 1024


def movie_hash(size, read_range):
    """16 hex digits, or None for a file the official v2 rules refuse: too
    small, not fully readable, or a placeholder such as a download that has
    not reached its end. read_range(offset, length) returns bytes, so a
    remote file costs two reads.
    """
    if size < 2 * CHUNK:
        return None
    total = size
    for offset in (0, size - CHUNK):
        data = read_range(offset, CHUNK)
        if len(data) != CHUNK or data[8:] == data[:-8]:  # one repeated 8-byte pattern
            return None
        total += sum(struct.unpack(f"<{CHUNK // 8}Q", data))
    total &= 0xFFFFFFFFFFFFFFFF
    return None if total == size else f"{total:016x}"
