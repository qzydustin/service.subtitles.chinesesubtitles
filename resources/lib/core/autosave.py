# -*- coding: utf-8 -*-
"""Naming downloaded subtitles after their videos so Kodi auto-loads them.

Subtitle names may carry folders ("Season 2/E05.ass"), as archive.unpack
returns them.
"""
import unicodedata
from dataclasses import replace
from itertools import chain, count

from .matching import AGREE, compare_titles, covers, keys
from .models import hides_chinese
from .names import one, parse, parse_path

# ---- what a name says ----


def _languages(path):
    """(codes, whether bilingual) of a file, or of its nearest folder that states them."""
    for part in reversed(path.split("/")):
        name = parse(part)
        if name.langs or name.bilingual:
            return name.langs, name.bilingual
    return (), False


def lang_tag(path):
    """What tells the language twins of a subtitle apart: "chs", "chs&eng", ..."""
    langs, bilingual = _languages(path)
    return "双语" if hides_chinese(langs, bilingual) else "&".join(langs)


def _read(path):
    """The Name of a file, `special` only when it is nothing but that."""
    name = parse_path(path)
    return replace(name, special=name.special and not name.extras)


def _placed(name):
    """Whether it has an episode number that means something: SP01 and OVA 1
    are numbered differently everywhere, only S00Exx is not."""
    return bool(name.episodes) and (not name.special or one(name.seasons) == 0)


def _fits(sub, video, season):
    """Whether a lone subtitle can be the video's: nothing it says is against it."""
    if sub.special != (video.special or season == 0):
        return not (video if sub.special else sub).episodes
    if not video.episodes:
        return None in (season, one(sub.seasons)) or season == one(sub.seasons)
    return all(covers(replace(sub, special=False), season, episode) for episode in video.episodes)


# ---- mapping files to videos ----

def _same_show(a, b):
    """Whether two videos of one folder may be of the same show. A name that
    states no title ("01") or year does not speak against it."""
    return (not (a.titles and b.titles)
            or compare_titles(keys(a.titles), keys(b.titles)) == AGREE) \
        and (None in (a.year, b.year) or a.year == b.year)


def _tagged_stem(stem, name, used):
    tag = lang_tag(name)
    tagged = f"{stem}.{tag}" if tag else stem
    free = (new for new in chain([tagged], (f"{tagged}.{n}" for n in count(2))) if new not in used)
    return next(free)


def rename_map(sub_names, video_stem, sibling_stems, season=None, episode=None, filed=None):
    """Map each subtitle filename to the stem it should be saved under.

    A single subtitle goes to the playing video's stem unless its name says
    it is for another episode. A marker-less video with unmarked files
    (movie twins) maps everything to that stem. In a pack, each file goes to
    the video of this show with the same season and episodes. `season` and
    `episode` are the playing ones, for what the video's name does not say;
    `filed` is the season under which the site lists the pack. Whatever stays
    uncertain is left out for the manual pick: a file without a season in a
    pack of several or, past season 1, in one that no site has filed (it may
    be season 1, or count through all seasons), OVA and SP files, a file
    covering more episodes than the video, two videos that fit equally well.
    A language tag always survives the rename (Video.chs.ass / Video.cht.ass
    never overwrite each other across downloads); leftover collisions get a
    numeric tail.
    """
    named = _read(video_stem)
    playing = named if named.episodes or episode is None else replace(named, episodes=(episode,))
    if one(named.seasons) is not None:
        season = one(named.seasons)
    subs = {name: _read(name) for name in sub_names}
    stems = {}  # subtitle name -> video stem
    if len(subs) == 1:
        stems = {name: video_stem for name, sub in subs.items() if _fits(sub, playing, season)}
    elif not named.episodes and not any(sub.episodes for sub in subs.values()):
        stems = {name: video_stem for name, sub in subs.items() if sub.special == playing.special}
    else:
        videos = {video_stem: playing,
                  **{stem: _read(stem) for stem in sibling_stems if stem != video_stem}}
        videos = {stem: video for stem, video in videos.items()
                  if _placed(video) and _same_show(playing, video)}
        packed = {one(sub.seasons) for sub in subs.values()} - {None, 0}
        # what a file without a season belongs to; bare numbers never mean specials
        default = one(packed) if packed else 1 if filed is None and season == 1 else filed or None
        for name, sub in subs.items():
            stated = one(sub.seasons)
            if not _placed(sub) or stated is None and len(packed) > 1:
                continue
            wanted = default if stated is None else stated
            fits = []
            for stem, video in videos.items():
                own = season if one(video.seasons) is None else one(video.seasons)
                if video.episodes == sub.episodes and (
                        own == wanted or own is None and len(packed) < 2 and wanted):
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
    langs, bilingual = _languages(name)
    if hides_chinese(langs, bilingual):
        langs = ("chs", "cht")
    tier = next((i for i, lang in enumerate(preferred) if lang in langs), len(preferred))
    return tier, not bilingual


def playback_candidates(mapping, video_stem, preferred=("chs", "cht", "eng")):
    """The entries saved under the playing video's stem, best variant first.
    The caller loads the first — or asks the user when several compete.
    Empty when nothing maps to the playing video."""
    candidates = [name for name, stem in mapping.items()
                  if stem == video_stem or stem.startswith(video_stem + ".")]
    return sorted(candidates, key=lambda n: variant_rank(n, preferred))


def fanout_names(mapping, picked, preferred=("chs", "cht", "eng")):
    """Trim the rename map of the other videos to what should be copied out once
    `picked` loads: one file per video — the picked file's language variant
    when that video has one, else the video's best variant — keeping the
    fan-out folders to a single twin."""
    tag = lang_tag(picked)
    groups = {}
    for name in mapping:
        sub = _read(name)
        groups.setdefault((sub.seasons, sub.episodes, sub.special), []).append(name)
    return [min([n for n in names if lang_tag(n) == tag] or names,
                key=lambda n: variant_rank(n, preferred))
            for names in groups.values()]


def writable(targets, existing):
    """The target file names that may be written: those the folder does not
    hold yet, a .sub together with its .idx. Compared the way
    case-insensitive disks and macOS shares do."""
    def key(name):
        return unicodedata.normalize("NFC", name).casefold()

    taken = {key(name) for name in existing}
    return [name for name in targets if key(name) not in taken
            and not (name.lower().endswith(".sub") and key(name[:-4] + ".idx") in taken)]
