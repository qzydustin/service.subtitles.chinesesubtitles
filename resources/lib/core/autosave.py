# -*- coding: utf-8 -*-
"""Naming downloaded subtitles after their videos so Kodi auto-loads them.

Subtitle names may carry folders ("Season 2/E05.ass"), as archive.unpack
returns them. The file's own name is read first, then the nearest folder.
"""
import re
import unicodedata
from dataclasses import dataclass

from .matcher import episode_marker, season_number
from .models import languages_in

_LANG_CODE = r'(?:chs|cht|chi|eng|zho|jpn|kor|sc|tc)'
LANG_TAG_RE = re.compile(r'(?:^|[.\-_ ])(' + _LANG_CODE + r'(?:[&+]' + _LANG_CODE + r')*)'
                         r'(?![a-z0-9])', re.I)
CN_LANG_TAG_RE = re.compile(r'简体|繁体|繁體|简英|繁英|中英|双语|简|繁')


def lang_tag(name):
    """Distinguishing language tag of a subtitle twin ('chs', '简体', ...)."""
    for part in reversed(name.split("/")):
        m = LANG_TAG_RE.search(part)
        if m:
            return m.group(1).lower()
        m = CN_LANG_TAG_RE.search(part)
        if m:
            return m.group(0)
    return ""


_CH_CODE = r'(?:chs|cht|chi|zho|sc|tc)'
# a Chinese+English twin: chs&eng, eng.cht, 简英, 中英双语 ...
BILINGUAL_RE = re.compile(
    r'双语|(?:中文?|[简繁][体體]?(?:中文)?)\s*[&+]?\s*英'
    r'|(?:^|[.\-_ ])' + _CH_CODE + r'[&+.\-_ ]eng(?![a-z0-9])'
    r'|(?:^|[.\-_ ])eng[&+.\-_ ]' + _CH_CODE + r'(?![a-z0-9])', re.I)


# ---- what a name says it covers ----

_SEASON_RE = re.compile(r'(?<![a-z0-9])(?:s|season[\s._]*)(\d{1,2})(?![a-z0-9])'
                        r'|(?<!\d)(\d{1,2})(?:st|nd|rd|th)[\s._]+season'
                        r'|第\s*([一二三四五六七八九十\d]+)\s*季', re.I)
# S01E01-E02, E01E02, EP01-12, 第01-02集; not E01-1080p or E05-5.1
_SPAN_RE = re.compile(
    r'(?<![a-z])ep?(\d{1,3})'
    r'(?:(?:[\s._]*(?:[-~&+][\s._]*)?(?:s\d{1,2}[\s._]*)?ep?|[-~&+])(\d{1,3}))+'
    r'(?:v\d)?(?![a-z0-9]|\.\d\b)'
    r'|第\s*(\d{1,3})\s*[-~&+至到、]\s*第?\s*(\d{1,3})\s*[集话話]', re.I)
_SPECIAL_RE = re.compile(r'(?<![a-z])(?:ova|oad|sp|ncop|nced)s?(?![a-z])|番外|特[别別]篇|特典', re.I)
_SPECIAL_WORD_RE = re.compile(r'(?<![a-z])specials?(?![a-z])', re.I)
_SPECIAL_FOLDER_RE = re.compile(r'(?:ova|oad|sp|special)s?', re.I)


@dataclass(frozen=True)
class _Marks:
    season: int = None
    first: int = None       # the episodes covered, first to last
    last: int = None
    special: bool = False   # season 0, or called OVA, SP, 番外 ...

    @property
    def placed(self):
        """Has an episode number that means something: SP01 and OVA 1 are
        numbered differently everywhere, only S00Exx is not."""
        return self.first is not None and (not self.special or self.season == 0)


def _marks(name):
    *folders, base = name.split("/")
    season, first = episode_marker(base)
    last = first
    m = _SPAN_RE.search(base)
    if m:
        start, end = int(m.group(1) or m.group(3)), int(m.group(2) or m.group(4))
        if end > start and first in (None, start):
            first, last = start, end
    for part in [base, *reversed(folders)]:
        if season is not None:
            break
        m = _SEASON_RE.search(part)
        if m:
            season = season_number(m.group(1) or m.group(2) or m.group(3))
    special = (season == 0 or bool(_SPECIAL_RE.search(base))
               # "Special" is also an ordinary title word: S01E05 outranks it
               or season is None and bool(_SPECIAL_WORD_RE.search(base))
               or any(_SPECIAL_FOLDER_RE.fullmatch(f) for f in folders))
    return _Marks(season, first, last, special)


def _contradicts(sub, video):
    """Whether a lone subtitle says it belongs to another episode."""
    if None not in (sub.season, video.season) and sub.season != video.season:
        return True
    if sub.special != video.special:
        return (video if sub.special else sub).first is not None
    return None not in (sub.first, video.first) and not (
        sub.first <= video.first and video.last <= sub.last)


# ---- mapping files to videos ----

def _tagged_stem(stem, name, used):
    tag = lang_tag(name)
    new = f"{stem}.{tag}" if tag else stem
    if new in used:
        n = 2
        while f"{new}.{n}" in used:
            n += 1
        new = f"{new}.{n}"
    return new


def rename_map(sub_names, video_stem, sibling_stems, season=None):
    """Map each subtitle filename to the stem it should be saved under.

    A single subtitle goes to the playing video's stem unless its name says
    it is for another episode. A marker-less video with unmarked files
    (movie twins) maps everything to that stem. In a pack, each file goes to
    the video with the same season and episodes; `season` is the playing
    season when the video's name does not say it. Whatever stays uncertain
    is left out for the manual pick: a file without a season in a pack of
    several, OVA and SP files, a file covering more episodes than the video,
    two videos that fit equally well. A language tag always survives the
    rename (Video.chs.ass / Video.cht.ass never overwrite each other across
    downloads); leftover collisions get a numeric tail.
    """
    playing = _marks(video_stem)
    if playing.season is not None:
        season = playing.season
    subs = {name: _marks(name) for name in sub_names}
    stems = {}  # subtitle name -> video stem
    if len(subs) == 1:
        video = _Marks(season, playing.first, playing.last, playing.special or season == 0)
        stems = {name: video_stem for name, sub in subs.items() if not _contradicts(sub, video)}
    elif playing.first is None and all(sub.first is None for sub in subs.values()):
        stems = {name: video_stem for name, sub in subs.items() if sub.special == playing.special}
    else:
        videos = {stem: _marks(stem) for stem in dict.fromkeys([video_stem, *sibling_stems])}
        packed = {sub.season for sub in subs.values()} - {None}
        # what a file without a season belongs to; bare numbers never mean specials
        default = next(iter(packed)) if len(packed) == 1 else None if packed else season
        for name, sub in subs.items():
            if not sub.placed or sub.season is None and (len(packed) > 1 or default == 0):
                continue
            wanted = default if sub.season is None else sub.season
            fits = []
            for stem, video in videos.items():
                own = season if video.season is None else video.season
                if (video.placed and (video.first, video.last) == (sub.first, sub.last)
                        and (own == wanted or own is None and len(packed) == 1 and wanted)):
                    fits.append(stem)
            if len(fits) == 1 or video_stem in fits:
                stems[name] = fits[0]  # the playing video comes first
    mapping, used = {}, set()
    for name, stem in stems.items():
        mapping[name] = _tagged_stem(stem, name, used)
        used.add(mapping[name])
    return mapping


def variant_rank(name, preferred=("chs", "cht", "eng")):
    """Sort key among language twins: earliest `preferred` language first,
    a bilingual name beating a single-language one at the same rank
    (mirroring the search listing's bilingual-first sort)."""
    name = next((part for part in reversed(name.split("/")) if languages_in(part)), name)
    langs = languages_in(name)
    tier = next((i for i, lang in enumerate(preferred) if lang in langs), len(preferred))
    return (tier, 0 if BILINGUAL_RE.search(name) else 1)


def playback_candidates(mapping, video_stem, preferred=("chs", "cht", "eng")):
    """The entries saved under the playing video's stem, best variant first.
    The caller loads the first — or asks the user when several compete.
    Empty when nothing maps to the playing video."""
    candidates = [name for name, stem in mapping.items()
                  if stem == video_stem or stem.startswith(video_stem + ".")]
    return sorted(candidates, key=lambda n: variant_rank(n, preferred))


def fanout_names(mapping, picked, video_stem="", preferred=("chs", "cht", "eng")):
    """Trim a pack's rename map to what should be copied out once `picked`
    loads: one file per remaining video — the picked file's language variant
    when that video has one, else the video's best variant — keeping the
    fan-out folders to a single twin. Everything mapped to the playing
    video's stem is excluded (the player stores the pick)."""
    tag = lang_tag(picked)
    groups = {}
    for name, stem in mapping.items():
        if name == picked or (video_stem and
                              (stem == video_stem or stem.startswith(video_stem + "."))):
            continue
        groups.setdefault(_marks(name), []).append(name)
    return [min([n for n in names if lang_tag(n) == tag] or names,
                key=lambda n: variant_rank(n, preferred))
            for names in groups.values()]


def writable(targets, existing):
    """The target file names that may be written: those the folder does not
    hold yet. Compared the way case-insensitive disks and macOS shares do."""
    def key(name):
        return unicodedata.normalize("NFC", name).casefold()

    taken = {key(name) for name in existing}
    return [name for name in targets if key(name) not in taken]
