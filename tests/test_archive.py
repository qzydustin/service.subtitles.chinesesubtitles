# -*- coding: utf-8 -*-
"""Offline tests for unpacking untrusted downloads and GBK filename recovery."""
import bz2
import gzip
import io
import lzma
import os
import stat
import struct
import tarfile
import zipfile

import pytest

from core import archive
from core._gbk_codec import decode_gbk, fix_zip_filename
from core.archive import shorten_names, unpack
from core.models import INVALID_FILE, OK, DownloadedFile

SRT = "1\n00:00:01,000 --> 00:00:02,000\n你好\n".encode()
ASS = b"[Script Info]\nScriptType: v4.00+\n"
VOBSUB = b"\0\0\x01\xba" + bytes(20)
IDX = b"# VobSub index file, v7 (do not modify this line!)\n"
RAR, SEVENZIP = b"Rar!\x1a\x07\x01\0", b"7z\xbc\xaf\x27\x1c"


def make_zip(*entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return buf.getvalue()


def run(tmp_path, filename, data, backend=None):
    """unpack() into a folder of its own, checking what holds for every result."""
    parent = tmp_path / str(len(os.listdir(tmp_path)))
    dest = parent / "dest"
    result = unpack(DownloadedFile(filename, data), str(dest), backend)
    assert os.listdir(parent) == ["dest"]
    assert len(result.files) == len(result.paths) == len(set(result.files))
    if result.status == OK:
        assert result.files
    else:
        assert result.status == INVALID_FILE and result.reason and not os.listdir(dest)
    return result


def read(path):
    with open(path, "rb") as f:
        return f.read()


def test_decode_gbk_basic():
    assert decode_gbk(b'\xd6\xd0\xce\xc4') == '中文'
    assert decode_gbk(b'\xd7\xd6\xc4\xbb') == '字幕'


def test_decode_gbk_ascii():
    assert decode_gbk(b'hello') == 'hello'


def test_decode_gbk_mixed():
    assert decode_gbk(b'\xd6\xd0\xce\xc4.srt') == '中文.srt'


def test_fix_zip_filename_ascii():
    assert fix_zip_filename('subtitle.srt') == 'subtitle.srt'


def test_fix_zip_filename_utf8_passthrough():
    assert fix_zip_filename('中文字幕.srt') == '中文字幕.srt'


def test_fix_zip_filename_garbled():
    # zipfile decodes the raw bytes as cp437 when the UTF-8 flag is missing,
    # whether they were GBK (Chinese Windows tools) or UTF-8 (macOS Finder)
    for encoding in ('gbk', 'utf-8'):
        garbled = '星际穿越.字幕.srt'.encode(encoding).decode('cp437')
        assert fix_zip_filename(garbled) == '星际穿越.字幕.srt', encoding


def _create_zip_with_gbk_filename(zip_path, filename_gbk_bytes, content=b'fake subtitle'):
    """Create a ZIP with a raw GBK filename (no UTF-8 flag)."""
    with open(zip_path, 'wb') as f:
        fn_len = len(filename_gbk_bytes)
        crc = zipfile.crc32(content) & 0xFFFFFFFF
        local_header = struct.pack(
            '<4sHHHHHIIIHH',
            b'PK\x03\x04', 20, 0, 0, 0, 0, crc,
            len(content), len(content), fn_len, 0)
        f.write(local_header)
        f.write(filename_gbk_bytes)
        f.write(content)

        offset = 0
        cd_header = struct.pack(
            '<4sHHHHHHIIIHHHHHII',
            b'PK\x01\x02', 20, 20, 0, 0, 0, 0, crc,
            len(content), len(content), fn_len, 0, 0, 0, 0, 0, offset)
        cd_offset = f.tell()
        f.write(cd_header)
        f.write(filename_gbk_bytes)

        cd_size = f.tell() - cd_offset
        f.write(struct.pack('<4sHHHHIIH', b'PK\x05\x06', 0, 0, 1, 1, cd_size, cd_offset, 0))


def test_shorten_names():
    names = ["dir.a.1.ass", "dir.a.2.ass"]
    assert shorten_names(names) == ["1.ass", "2.ass"]
    assert shorten_names(["only.ass"]) == ["only.ass"]
    assert shorten_names([]) == []
    assert shorten_names(["S1/x.ass", "S1/y.ass"]) == ["x.ass", "y.ass"]


# ---- what a file is ----

@pytest.mark.parametrize("name, data, expected", [
    ("a.srt", SRT, "a.srt"),
    ("a.bin", SRT, "a.srt"),
    ("a.ass", SRT, "a.srt"),
    ("a.zip.srt", ASS, "a.zip.ass"),
    ("a.ssa", ASS, "a.ssa"),
    ("Show.S01E01.720p", SRT, "Show.S01E01.720p.srt"),
    ("a", SRT.decode().encode("utf-16"), "a.srt"),
    ("a", SRT.decode().encode("utf-16-le"), "a.srt"),
    ("a", SRT.decode().encode("utf-16-be"), "a.srt"),
    ("a", b"\xef\xbb\xbf" + ASS, "a.ass"),
    ("a", SRT.decode().encode("gbk"), "a.srt"),
    ("a", SRT.decode().encode("big5"), "a.srt"),
    ("a", b"WEBVTT\n\n00:01.000 --> 00:02.000\n", "a.vtt"),
    ("a", b"<SAMI>\n<HEAD>", "a.smi"),
    ("a.txt", b"{25}{75}Hello\n", "a.sub"),
    ("a", b"PG" + bytes(8) + b"\x16" + bytes(4), "a.sup"),
    ("C:\\fakepath\\..\\a.srt", SRT, "a.srt"),
])
def test_content_decides(tmp_path, name, data, expected):
    result = run(tmp_path, name, data)
    assert result.files == [expected]
    assert os.path.splitext(result.paths[0])[1] == os.path.splitext(expected)[1]
    assert read(result.paths[0]) == data


@pytest.mark.parametrize("data", [
    b"<!DOCTYPE html><pre>00:00:01,000 --> 00:00:02,000</pre>",
    b'{"error": "00:00:01,000 --> 00:00:02,000"}', b"[]"])
def test_error_page_named_srt(tmp_path, data):
    assert "page" in run(tmp_path, "a.srt", data).reason


@pytest.mark.parametrize("data", [b"", b"MZ\x90\0", b"hello", bytes(300)])
def test_neither_subtitle_nor_archive(tmp_path, data):
    assert run(tmp_path, "a.srt", data).files == []


# ---- archives ----

def test_zip_recovers_gbk_names(tmp_path):
    path = tmp_path / "gbk.zip"
    _create_zip_with_gbk_filename(path, "中文字幕.srt".encode("gbk"), SRT)
    assert run(tmp_path, "x.zip", read(path)).files == ["中文字幕.srt"]


def test_zip_without_subtitles_lists_its_entries(tmp_path):
    result = run(tmp_path, "x.zip", make_zip(("share.doc", "pan link"), ("readme.txt", "noise"),
                                             ("__MACOSX/._a.srt", "fork"), ("._b", "fork")))
    assert result.entries == ["share.doc", "readme.txt"]


def test_same_names_in_different_folders(tmp_path):
    result = run(tmp_path, "x.zip", make_zip(("S1/E01.srt", SRT), ("S2/E01.srt", SRT + b"2"),
                                             ("S2/E01.txt", SRT + b"3"), ("setup.exe", "MZ")))
    assert result.files == ["S1/E01.srt", "S2/E01.srt", "S2/E01 (2).srt"]
    assert [read(p) for p in result.paths] == [SRT, SRT + b"2", SRT + b"3"]


def test_vobsub_pairs_stay_together(tmp_path):
    data = make_zip(("a/x.chs.idx", IDX), ("a/x.chs.sub", VOBSUB), ("b/x.chs.sub", VOBSUB + b"b"),
                    ("b/x.chs.idx", IDX + b"b"), ("lone.sub", VOBSUB))
    result = run(tmp_path, "x.zip", data)
    assert result.files == ["a/x.chs.sub", "b/x.chs.sub"]
    assert [read(p[:-4] + ".idx") for p in result.paths] == [IDX, IDX + b"b"]


def test_lone_vobsub_file(tmp_path):
    assert ".idx" in run(tmp_path, "x.sub", VOBSUB).reason


@pytest.mark.parametrize("compress", [gzip.compress, bz2.compress, lzma.compress])
def test_compressed_file_and_tar(tmp_path, compress):
    assert run(tmp_path, "Movie.srt.gz", compress(SRT)).files == ["Movie.srt"]
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        info = tarfile.TarInfo("S1/a.srt")
        info.size = len(SRT)
        tf.addfile(info, io.BytesIO(SRT))
    assert run(tmp_path, "pack.tar", buf.getvalue()).files == ["S1/a.srt"]
    assert run(tmp_path, "pack.tar.gz", compress(buf.getvalue())).files == ["pack/S1/a.srt"]


def test_one_level_of_nesting(tmp_path):
    inner = make_zip(("E01.srt", SRT))
    assert run(tmp_path, "x.zip", make_zip(("Show.S01.zip", inner))).files == ["Show.S01/E01.srt"]
    result = run(tmp_path, "x.zip", make_zip(("b.zip", make_zip(("a.zip", inner)))))
    assert result.entries == ["b.zip", "b/a.zip"]


def test_damaged_inner_archive_does_not_hide_the_rest(tmp_path):
    data = make_zip(("bad.zip", make_zip(("a.srt", SRT))[:40]), ("ok.srt", SRT))
    assert run(tmp_path, "x.zip", data).files == ["ok.srt"]


# ---- hostile archives ----

@pytest.mark.parametrize("name", ["../evil.srt", "a/../../evil.srt", "/tmp/evil.srt",
                                  "..\\evil.srt", "C:\\evil.srt"])
def test_path_traversal(tmp_path, name):
    result = run(tmp_path, "x.zip", make_zip((name, SRT), ("ok.srt", SRT)))
    assert result.files == ["ok.srt"]


def test_symlinks_and_devices(tmp_path):
    link = zipfile.ZipInfo("link.srt")
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    assert run(tmp_path, "x.zip", make_zip((link, SRT))).files == []
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.CHRTYPE, tarfile.FIFOTYPE):
            info = tarfile.TarInfo("x.srt")
            info.type, info.linkname = kind, "/etc/passwd"
            tf.addfile(info)
    assert run(tmp_path, "x.tar", buf.getvalue()).files == []


def test_bombs(tmp_path):
    bomb = SRT + bytes(20 * 1024 * 1024)
    for data in (make_zip(("ok.srt", SRT), ("a.srt", bomb)), gzip.compress(bomb),
                 make_zip(("in.zip", make_zip(("a.srt", bomb))))):
        assert "too much" in run(tmp_path, "x.zip", data).reason


def test_limits(tmp_path, monkeypatch):
    pack = make_zip(*((f"{n}.srt", SRT) for n in range(5)))
    monkeypatch.setattr(archive, "MAX_ENTRIES", 4)
    assert "too many" in run(tmp_path, "x.zip", pack).reason
    monkeypatch.setattr(archive, "MAX_ENTRIES", 5)
    assert len(run(tmp_path, "x.zip", pack).files) == 5
    big = make_zip(("a.srt", SRT + bytes(20000)))
    monkeypatch.setattr(archive, "MAX_FILE_BYTES", 10000)
    assert "too much" in run(tmp_path, "x.zip", big).reason


def test_a_zip_of_too_many_entries_is_not_even_opened(tmp_path, monkeypatch):
    data = make_zip(*((f"{n}.txt", b"") for n in range(archive.MAX_ENTRIES + 1)))
    monkeypatch.setattr(zipfile, "ZipFile", lambda *a: pytest.fail("opened"))
    assert "too many" in run(tmp_path, "x.zip", data).reason


def test_lying_size_header(tmp_path):
    body = SRT + bytes(20 * 1024 * 1024)
    honest = make_zip(("a.srt", body))
    for claim in (10, 60, 2 ** 31):  # far less and far more than it unpacks to
        lying = honest.replace(struct.pack("<I", len(body)), struct.pack("<I", claim))
        assert lying != honest
        assert run(tmp_path, "x.zip", lying).files == []


def test_encrypted_zip(tmp_path):
    data = bytearray(make_zip(("a.srt", SRT)))
    data[data.index(b"PK\x01\x02") + 8] |= 1
    assert "password" in run(tmp_path, "x.zip", bytes(data)).reason


def test_damaged_archives_never_raise(tmp_path):
    whole = make_zip(("a.srt", SRT * 50), ("b.srt", SRT))
    for cut in range(4, len(whole), 7):
        run(tmp_path, "x.zip", whole[:cut])
    for data in (gzip.compress(SRT), bz2.compress(SRT), lzma.compress(SRT)):
        assert "damaged" in run(tmp_path, "x", data[:-6]).reason


# ---- rar and 7z through the host ----

def host(*entries, fails=False):
    """A backend that yields these entries, as Kodi's File does: bytearrays."""
    def backend(path):
        with open(path, "rb") as f:
            assert f.read(2) in (RAR[:2], SEVENZIP[:2])
        for name, data in entries:
            yield name, io.BytesIO(bytearray(data))
        if fails:
            raise RuntimeError
    return backend


@pytest.mark.parametrize("head", [RAR, SEVENZIP])
def test_backend_entries_are_checked_like_those_of_a_zip(tmp_path, head):
    result = run(tmp_path, "pack.zip", head, host(
        ("page.srt", b"<html>"), ("S1/a.txt", SRT), ("../up.srt", SRT), ("__MACOSX/._a.srt", SRT),
        ("\udcd6\udcd0.srt", SRT)))      # as libarchive lists bad bytes
    assert result.files == ["S1/a.srt"] and read(result.paths[0]) == SRT
    result = run(tmp_path, "pack.rar", head, host(("readme.txt", b"noise"), ("S1/a.srt", b"")))
    assert result.entries == ["readme.txt", "S1/a.srt"]


def test_one_level_of_nesting_through_the_backend(tmp_path):
    inner = make_zip(("E01.srt", SRT))
    assert run(tmp_path, "x.rar", RAR, host(("S01.zip", inner))).files == ["S01/E01.srt"]
    assert run(tmp_path, "x.zip", make_zip(("S01.rar", RAR)),
               host(("E01.srt", SRT))).files == ["S01/E01.srt"]
    assert run(tmp_path, "x.rar", RAR, host(("a.rar", RAR))).files == []


def test_backend_limits(tmp_path, monkeypatch):
    many = host(*((f"{n}.txt", b"") for n in range(archive.MAX_ENTRIES + 1)))
    assert "too many" in run(tmp_path, "x.rar", RAR, many).reason
    for limit in ("MAX_FILE_BYTES", "MAX_TOTAL_BYTES"):
        with monkeypatch.context() as m:
            m.setattr(archive, limit, 100)
            m.setattr(archive, "MIN_ALLOWANCE", 100)
            big = host(("ok.srt", SRT), ("a.srt", SRT + bytes(10 ** 5)))
            assert "too much" in run(tmp_path, "x.rar", RAR, big).reason


def test_backend_missing_or_failing(tmp_path):
    """run() checks that nothing stays behind."""
    assert "rar" in run(tmp_path, "pack.rar", RAR).reason
    assert "rar" in run(tmp_path, "pack.rar", RAR, host()).reason
    result = run(tmp_path, "pack.rar", RAR, host(("a.txt", b"x"), ("v.idx", IDX), fails=True))
    assert "damaged" in result.reason and result.entries == []
    assert run(tmp_path, "pack.rar", RAR, host(("a.srt", SRT), fails=True)).files == ["a.srt"]


def test_every_download_gets_a_folder_of_its_own(tmp_path):
    """vfs.rar answers from memory for a path it has seen before."""
    seen = []

    def backend(path):
        seen.append(path)
        yield from host(("a.srt", SRT))(path)

    for _ in range(2):
        assert unpack(DownloadedFile("a.rar", RAR), str(tmp_path), backend).status == OK
    assert len({os.path.dirname(path) for path in seen}) == 2


# ---- what older Pythons do not catch, and lengths ----

def test_a_tar_header_of_negative_size_is_refused(tmp_path):
    info = tarfile.TarInfo("x")
    info.size = 0
    head = bytearray(info.tobuf(tarfile.GNU_FORMAT))
    head[124:136] = b"\xff" * 10 + (0x10000 - 512).to_bytes(2, "big")      # -512, base 256
    head[156:157] = b"Z"
    head[148:156] = b" " * 8
    head[148:156] = b"%06o\0 " % sum(head)
    result = archive.unpack(DownloadedFile("x.tar", bytes(head) + b"\0" * 1024), str(tmp_path / "t"))
    assert result.status == INVALID_FILE


def test_folders_in_a_tar_count(tmp_path):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for n in range(archive.MAX_ENTRIES + 1):
            info = tarfile.TarInfo(f"d{n}")
            info.type = tarfile.DIRTYPE
            tf.addfile(info)
    result = archive.unpack(DownloadedFile("x.tar", buf.getvalue()), str(tmp_path / "t"))
    assert "too many" in result.reason


def test_bzip2_inside_a_zip_is_refused(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_BZIP2) as zf:
        zf.writestr("a.srt", "1\n00:00:01,000 --> 00:00:02,000\nHi\n")
    result = archive.unpack(DownloadedFile("x.zip", buf.getvalue()), str(tmp_path / "t"))
    assert result.status == INVALID_FILE and "unsupported method" in result.reason


def test_absurdly_long_names_are_ignored():
    assert archive.safe_name("a" * 500) and archive.safe_name("a" * 501) is None


def srt(*seconds):
    return "\n".join(f"{n}\n{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d},500 --> 09:59:59,000\n字\n"
                     for n, s in enumerate(seconds, 1))


def ass(*seconds):
    return "[Events]\n" + "\n".join(
        f"Dialogue: 0,{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}.00,9:59:59.00,Default,,0,0,0,,字"
        for s in seconds)


@pytest.mark.parametrize("make", [srt, ass])
@pytest.mark.parametrize("last, duration, doubt", [
    (9820, 10140, None),            # Interstellar and its credits
    (2454, 10140, 2454),            # a documentary filed under the film
    (5000, 10140, 5000),            # the first half only
    (9000, 6000, 9000),             # a longer cut
    (5000, 0, None)])               # a stream of unknown length
@pytest.mark.parametrize("encoding", ["utf-8-sig", "gb18030", "utf-16"])
def test_misfit(tmp_path, make, last, duration, doubt, encoding):
    path = tmp_path / "a"
    path.write_bytes(make(*range(last - 60 * 40, last + 1, 40)).encode(encoding))
    assert archive.misfit(str(path), duration) == doubt


def test_misfit_ignores_a_closing_note_and_a_few_signs(tmp_path):
    path = tmp_path / "a.srt"
    path.write_text(srt(*range(0, 5000, 50), 7000))
    assert archive.misfit(str(path), 6000) is None
    path.write_text(srt(10, 20, 30))
    assert archive.misfit(str(path), 6000) is None
    path.write_text(srt(*range(0, 5990, 50), 6001, 6005, 6009))     # the staff's credits
    assert archive.misfit(str(path), 6000) is None
    path.write_text(srt(*range(0, 5990, 50), 7000, 7000, 7000))     # one note in three lines
    assert archive.misfit(str(path), 6000) is None
    path.write_text("{1}{20}Hi")
    assert archive.misfit(str(path), 6000) is None


def test_misfit_leaves_room_for_long_credits_and_few_signs(tmp_path):
    path = tmp_path / "a.srt"
    path.write_text(srt(*range(0, 4800, 50)))       # ends at 80 % of the video
    assert archive.misfit(str(path), 6000) is None
    path.write_text(srt(*range(0, 2000, 50)))       # 40 signs
    assert archive.misfit(str(path), 6000) is None


def test_misfit_reads_a_space_before_the_time(tmp_path):
    path = tmp_path / "a.ass"
    path.write_text(ass(*range(0, 3000, 50)).replace("Dialogue: 0,", "Dialogue: 0, "))
    assert archive.misfit(str(path), 6000) == 2950


@pytest.mark.parametrize("hours", ["999999999999", "9" * 5000])
def test_misfit_passes_over_absurd_times(tmp_path, hours):
    path = tmp_path / "a.srt"
    absurd = f"\n1\n{hours}:00:00,000 --> {hours}:00:01,000\nx\n" * 60
    path.write_text(srt(*range(0, 5900, 50)) + absurd)
    assert archive.misfit(str(path), 6000) is None
    path.write_text(srt(*range(0, 3000, 50)) + absurd)
    assert archive.misfit(str(path), 6000) == 2950
