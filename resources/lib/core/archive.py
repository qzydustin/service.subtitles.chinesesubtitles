# -*- coding: utf-8 -*-
"""Turning downloaded bytes into subtitle files.

Everything a site or a phone sends is untrusted: content decides what a file
is, sizes are measured while reading, and files are written under numbers in
a new folder, so no packed name ever becomes a path.
"""
import importlib
import io
import os
import re
import shutil
import stat
import tarfile
import tempfile
import zipfile

from ._gbk_codec import fix_zip_filename
from .models import INVALID_FILE, DownloadResult

MAX_ENTRIES = 1000                      # over all levels
MAX_FILE_BYTES = 64 * 1024 * 1024       # a Blu-ray .sup is tens of megabytes
MAX_TOTAL_BYTES = 256 * 1024 * 1024     # everything read, not only what is kept
MAX_RATIO = 200                         # text shrinks 5 to 50 times
MIN_ALLOWANCE = 4 * 1024 * 1024         # the ratio says nothing about tiny archives
MAX_NAME = 500                          # characters, folders included
MAX_ARCHIVES = 2                        # the download itself and one level inside it

MIN_CUES = 50
LATE_CUES = 60                          # seconds a cue may start after the end
MIN_COVERED = 0.7                       # of the video, before the last cue

HEAD_BYTES = 8192                       # enough to tell what a file is

# ---- what a file is ----

_ARCHIVE_MAGIC = ((b"PK\x03\x04", "zip"), (b"PK\x05\x06", "zip"), (b"PK\x07\x08", "zip"),
                  (b"Rar!\x1a\x07", "rar"), (b"7z\xbc\xaf\x27\x1c", "7z"),
                  (b"\x1f\x8b\x08", "gzip"), (b"BZh", "bzip2"), (b"\xfd7zXZ\x00", "xz"))
_ARCHIVES = {kind for _, kind in _ARCHIVE_MAGIC} | {"tar"}
_STREAMS = {"gzip": "gzip", "bzip2": "bz2", "xz": "lzma"}   # kind -> module with open()
# the extensions a kind may carry; the first one replaces a wrong one
_EXTS = {"srt": (".srt",), "ass": (".ass", ".ssa"), "vtt": (".vtt",), "smi": (".smi",),
         "sup": (".sup",), "microdvd": (".sub",), "vobsub": (".sub",), "idx": (".idx",)}
# what a packed file that is of use to us may be called
USEFUL_EXTS = (*(ext for exts in _EXTS.values() for ext in exts), ".txt",
               ".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".xz")
# first match wins: a page or a JSON reply may quote subtitle lines
_TEXT_KINDS = tuple((kind, re.compile(pattern, re.I | re.M)) for kind, pattern in (
    ("smi", r"\A\s*(?:<!--[\s\S]*?-->\s*)?<sami\b"),
    ("page", r"\A\s*(?:<[!?a-z]|\{\s*[\"}]|\[\s*[{\"\]])"),
    ("vtt", r"\A\s*WEBVTT"),
    ("ass", r"^[ \t]*\[(?:Script Info|V4\+? Styles|Events)\]"),
    ("idx", r"\A\s*# VobSub index file"),
    ("microdvd", r"\A\s*(?:\{\d+\}\{\d*\}|\[\d+\]\[\d*\])"),
    ("srt", r"\d:\d{1,2}:\d{1,2}[,.:]\d{1,3}[ \t]*-->[ \t]*\d"),
))


def _text(head):
    """Head of a text file. GBK, Big5 and UTF-8 all keep the ASCII skeleton
    of a subtitle readable as latin-1, which also works on Kodi platforms
    whose Python has no CJK codecs."""
    if head[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return head.decode("utf-16", "replace")
    if head[1:2] == b"\0":
        return head.decode("utf-16-le", "replace")
    if head[:1] == b"\0":
        return head.decode("utf-16-be", "replace")
    return (head[3:] if head[:3] == b"\xef\xbb\xbf" else head).decode("latin-1")


def _sniff(head):
    """Kind of a file by its first bytes, None when it is nothing we use."""
    for magic, kind in _ARCHIVE_MAGIC:
        if head.startswith(magic):
            return kind
    if head[257:262] == b"ustar":
        return "tar"
    if head[:2] == b"PG" and head[10:11] in (b"\x14", b"\x15", b"\x16", b"\x17", b"\x80"):
        return "sup"
    if head.startswith(b"\0\0\x01\xba"):
        return "vobsub"
    text = _text(head)
    return next((kind for kind, regex in _TEXT_KINDS if regex.search(text)), None)


# ---- unpacking ----

class _LimitExceeded(Exception):
    """The archive is a bomb, or as good as one."""


class _Damaged(Exception):
    """An archive that cannot be read, with the reason to show."""


def safe_name(raw):
    """A packed name as a plain relative path, or None when it must be
    ignored: it points outside, is macOS noise, is absurdly long, or holds
    bytes nobody could decode (lone surrogates, which segfault Kodi when
    handed to xbmcvfs)."""
    parts = [p for p in raw.replace("\\", "/").split("/") if p != "."]
    if (len(raw) > MAX_NAME or not parts[-1:] or not parts[0] or ".." in parts
            or re.match(r"[a-z]:", parts[0], re.I)
            or "__MACOSX" in parts or parts[-1].startswith("._")):
        return None
    try:
        raw.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return "/".join(parts)


def _zip_entries(data):
    # counted here because zipfile builds an object per entry before we see any
    if data.count(b"PK\x01\x02") > MAX_ENTRIES:
        raise _LimitExceeded
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for info in zf.infolist():
            mode = stat.S_IFMT(info.external_attr >> 16)
            if info.is_dir() or mode not in (0, stat.S_IFREG):
                continue
            if info.flag_bits & 0x1:
                raise _Damaged("the archive is password-protected")
            # older Pythons unpack bzip2 and LZMA entries without any limit
            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise _Damaged("the archive uses an unsupported method")
            # Without the UTF-8 flag zipfile decodes names as cp437
            name = info.filename if info.flag_bits & 0x800 else fix_zip_filename(info.filename)
            with zf.open(info) as stream:
                yield name, stream


def _tar_entries(data):
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tf:
        for number, info in enumerate(tf):
            # folders and unknown types count too: a negative size makes
            # older Pythons read the same header for ever
            if number >= MAX_ENTRIES or info.size < 0:
                raise _LimitExceeded
            if info.isreg():
                yield info.name, tf.extractfile(info)


class _Unpacker:
    def __init__(self, dest_dir, backend, size):
        self.dest, self.backend = dest_dir, backend
        self.left = size + min(MAX_TOTAL_BYTES, max(MIN_ALLOWANCE, size * MAX_RATIO))
        self.seen = self.written = 0
        self.reason = ""
        self.entries = []
        self.subs = {}      # name -> path, in archive order
        self.vobsub = {}    # name of a VobSub .sub -> its name without extension, folded
        self.index = {}     # the same key -> path of an .idx

    def add(self, name, stream, depth):
        """Take one file: keep it, open it as an archive, or pass over it."""
        head = self._read(stream, HEAD_BYTES)
        kind = _sniff(head)
        if kind in _EXTS:
            self._keep(name, kind, self._whole(head, stream))
        elif kind in _ARCHIVES and depth < MAX_ARCHIVES:
            data = self._whole(head, stream)
            folder = os.path.splitext(name)[0] + "/" if depth else ""
            before = self.seen
            try:
                for raw, entry in self._list(kind, name, data):
                    self._add_entry(folder, raw, entry, depth + 1)
                if self.seen == before:     # Kodi does not say why it lists nothing
                    self.reason = f"the {kind} archive is empty or cannot be opened"
            except _LimitExceeded:
                raise
            except _Damaged as e:
                self.reason = str(e)
            except Exception:  # the readers raise a dozen types on bad data
                self.reason = "the archive is damaged or uses an unsupported method"
        elif not depth:
            self.reason = ("the site sent a page or a message instead of a subtitle"
                           if kind == "page" else "not a subtitle or a supported archive")

    def _add_entry(self, folder, raw, stream, depth):
        self.seen += 1
        if self.seen > MAX_ENTRIES:
            raise _LimitExceeded
        name = safe_name(raw)
        if name:
            self.entries.append(folder + name)
            self.add(folder + name, stream, depth)

    def _list(self, kind, name, data):
        """(packed name, readable stream) of an archive's files, one at a time."""
        if kind == "zip":
            return _zip_entries(data)
        if kind == "tar":
            return _tar_entries(data)
        if kind in _STREAMS:  # imported late: a stripped Python may lack bz2 or lzma
            base = os.path.basename(name)
            stem, ext = os.path.splitext(base)
            stream = importlib.import_module(_STREAMS[kind]).open(io.BytesIO(data))
            return [(stem if ext.lower() in (".gz", ".bz2", ".xz") else base, stream)]
        if not self.backend:
            raise _Damaged(f"{kind} archives cannot be opened here")
        return self.backend(self._write("." + kind, data))

    def _read(self, stream, limit):
        data = stream.read(min(limit, self.left + 1))
        self.left -= len(data)
        if self.left < 0:
            raise _LimitExceeded
        return data

    def _whole(self, head, stream):
        data = head + self._read(stream, MAX_FILE_BYTES)
        if len(data) > MAX_FILE_BYTES:
            raise _LimitExceeded
        return data

    def _write(self, ext, data):
        self.written += 1
        path = os.path.join(self.dest, f"{self.written:04d}{ext}")
        with open(path, "wb") as f:
            f.write(data)
        return path

    def _keep(self, name, kind, data):
        stem, ext = os.path.splitext(name)
        if ext.lower() not in _EXTS[kind]:
            # ".720p" or ".chs" at the end of a bare name is no extension
            if ext.lower() not in USEFUL_EXTS + (".bin",):
                stem = name
            ext = _EXTS[kind][0]
        path = self._write(ext.lower(), data)
        if kind == "idx":
            self.index[stem.lower()] = path
            return
        name = self._free_name(stem + ext)
        self.subs[name] = path
        if kind == "vobsub":
            self.vobsub[name] = stem.lower()

    def _free_name(self, name):
        stem, ext = os.path.splitext(name)
        n = 1
        while name in self.subs:
            n += 1
            name = f"{stem} ({n}){ext}"
        return name

    def pair_vobsub(self):
        """Put each .idx beside its .sub, where Kodi looks for it. The
        pictures of a .sub without one cannot be shown."""
        for name, key in self.vobsub.items():
            if key in self.index:
                os.replace(self.index.pop(key), os.path.splitext(self.subs[name])[0] + ".idx")
            else:
                del self.subs[name]
                self.reason = "a VobSub .sub needs its .idx file"


def unpack(downloaded, parent, backend=None):
    """DownloadResult of a DownloadedFile; never raises on bad content.

    `files` are the packed names including folders, with the extension the
    content calls for; `paths` are numbered files in a new folder in `parent`,
    which is removed again when there is no subtitle. Its name was never used
    before: until it quits, Kodi remembers by path what a folder and, in
    vfs.rar, an archive held, and would hand out an earlier download's files.

    backend(path) opens a rar or 7z: it yields (name, stream) of each file,
    names relative to the archive's root. A stream only needs read(size) and
    is done with when the next one is asked for.
    """
    os.makedirs(parent, exist_ok=True)
    folder = tempfile.mkdtemp(dir=parent)
    unpacker = _Unpacker(folder, backend, len(downloaded.data))
    name = safe_name(re.split(r"[\\/]", downloaded.filename)[-1]) or "subtitle"
    try:
        unpacker.add(name, io.BytesIO(downloaded.data), 0)
        unpacker.pair_vobsub()
    except _LimitExceeded:
        unpacker.subs = {}
        unpacker.reason = "the archive holds too many files or unpacks to too much data"
    if unpacker.subs:
        return DownloadResult(files=list(unpacker.subs), paths=list(unpacker.subs.values()))
    shutil.rmtree(folder, ignore_errors=True)
    if unpacker.reason:
        return DownloadResult(INVALID_FILE, unpacker.reason)
    return DownloadResult(INVALID_FILE, "no subtitle in the archive", entries=unpacker.entries)


# the start of a cue: "00:01:02,345 -->", "01:02.345 -->", "Dialogue: 0,0:01:02.34,"
_CUE_RE = re.compile(r"^[ \t]*(?:(\d{1,2}):)?(\d{1,2}):(\d{1,2})[,.:]\d+[ \t]*-->"
                     r"|^Dialogue:[^,\n]*,[ \t]*(\d{1,2}):(\d{1,2}):(\d{1,2})", re.M)


def misfit(path, duration):
    """When the last cues start, in seconds, if a text subtitle and a video
    of `duration` seconds do not belong together: cues go on after the end of
    the video, or stop long before it. None when they may fit. Credits have
    no cues, and a few cues (signs, forced subtitles) say nothing."""
    if duration <= 0:
        return None
    with open(path, "rb") as f:
        found = _CUE_RE.findall(_text(f.read()))
    times = sorted({int(h or h2 or 0) * 3600 + int(m or m2) * 60 + int(s or s2)
                    for h, m, s, h2, m2, s2 in found})
    if len(times) < MIN_CUES:
        return None
    last = times[-3]    # the very last ones may be the translators' notes
    return times[-1] if not duration * MIN_COVERED <= last <= duration + LATE_CUES else None


def shorten_names(names):
    """Trim the longest common prefix (up to a dot or folder) so picker entries stay readable."""
    if len(names) < 2:
        return list(names)
    prefix = os.path.commonprefix(names)
    cut = max(prefix.rfind("."), prefix.rfind("/")) + 1
    return [n[cut:] for n in names]
