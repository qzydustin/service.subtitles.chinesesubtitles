# -*- coding: utf-8 -*-
"""The former interface of the name parser, on top of names.parse.

For callers that do not use names yet; new code imports names.
"""
import re
from dataclasses import dataclass

from .names import VIDEO_EXTS, Release, number as season_number, parse  # noqa: F401

SEASON_RE = re.compile(r'第([一二三四五六七八九十\d]+)\s*季|season[\s._]*(\d{1,2})(?!\d)', re.I)
FOLDER_SEASON_RE = re.compile(rf'(?:{SEASON_RE.pattern}|S(\d{{1,2}}))\s*$', re.I)
YEAR_RE = re.compile(r'[（(]\s*((?:19|20)\d{2})\s*[)）]')
YEAR_TOKEN_RE = re.compile(r'^(?:19|20)\d{2}$')


@dataclass(frozen=True)
class Coverage:
    """Seasons and episodes a name states. Empty means it states none;
    special marks OVA, SP and the like, which no regular episode matches."""
    seasons: tuple = ()
    episodes: tuple = ()
    special: bool = False


def coverage(name):
    """Coverage of a release, subtitle or work name."""
    found = parse(name)
    return Coverage(found.seasons, found.episodes, found.special)


def season_of(title):
    """The one season stated by a work title, or None."""
    seasons = parse(title).seasons
    return seasons[0] or None if len(seasons) == 1 else None


def episode_marker(name):
    """(season, episode) ints carried by a filename; either may be None."""
    found = parse(name)
    return (found.seasons[0] if len(found.seasons) == 1 else None,
            found.episodes[0] if found.episodes else None)


def parse_filename(name):
    """{title, year, season, episode} of a release filename, "" when unknown."""
    found = parse(name or "")
    season, episode = episode_marker(name or "")
    return {"title": " ".join(found.titles), "year": str(found.year or ""),
            "season": str(season or ""), "episode": "" if episode is None else str(episode)}


def parse_release(name):
    """Release properties stated by a video or subtitle name."""
    return parse(name).release


def is_latin(text):
    """Whether a title is written in Latin letters, as release names are."""
    return all(ord(c) < 0x370 or c in "‘’“”–—…" for c in text) and any(c.isalpha() for c in text)


def release_titles(titles):
    """Titles for sites that search release names: Latin ones first."""
    return sorted(titles, key=lambda t: not is_latin(t))
