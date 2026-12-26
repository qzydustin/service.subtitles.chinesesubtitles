# -*- coding: utf-8 -*-
"""Judging works and subtitles against the played media.

Works are compared field by field, and the first rule of `verdict` that
applies decides. For subtitles, being of the right work and the right episode
always comes first: no release name, download count or rating can lift a
subtitle over that.
"""
import re
from dataclasses import replace

from . import identity
from .models import (MOVIE, ORIGINS, SCOPE_MOVIE, SCOPE_SEASON, SCOPE_SERIES, SCOPE_UNKNOWN, TV,
                     WorkCandidate, hides_chinese, noop_log)
from .names import CJK, key, parse

# What comparing one field can say. CONTAINS is for titles, one within the
# other; LATE for the year of a season that may be a namesake's; UNPLACED when
# a later season plays and the listing names none, which is mostly the first;
# LINKED for an id that names the series but not the season; DISPUTED for a
# conflict with an id that only a site stated.
UNKNOWN, AGREE, CONFLICT, CONTAINS, LATE, UNPLACED, LINKED, DISPUTED = (
    "unknown", "agree", "conflict", "contains", "late", "unplaced", "linked", "disputed")

# ---- titles ----

_CJK_RE = re.compile(f'[{CJK}]')
# what a title may carry to tell it from a namesake: "Shameless US", "歌手2025"
_TAIL_RE = re.compile(r'(?: (?:us|uk|au|ca|nz|jp|kr)| ?(?:19\d\d|20[0-3]\d))$')
_HALVES_RE = re.compile(rf'(.*[{CJK}]\S*)\s+(.+)')


def is_latin(text):
    """Whether a title is written in Latin letters, as release names are."""
    return all(ord(c) < 0x370 or c in "‘’“”–—…" for c in text) and any(c.isalpha() for c in text)


def release_titles(titles):
    """Titles for sites that search release names: Latin ones first."""
    return sorted(titles, key=lambda t: not is_latin(t))


def keys(titles):
    return {k for k in map(key, titles) if k}


def _label_keys(label):
    """Keys of the titles that a site's label or a release name stands for:
    "绝命毒师 第四季 Breaking Bad" is that show in Chinese, in English and in both."""
    name = parse(label)
    if name.episodes:   # a work has none, so the number is of a title: "十二猴子 12 Monkeys"
        halves = _HALVES_RE.fullmatch(label)
        return keys([label, *(halves.groups() if halves else ())])
    titles = []
    for title in name.titles:   # "The Office", "UK"
        if titles and _TAIL_RE.fullmatch(f" {key(title)}"):
            title = f"{titles.pop()} {title}"
        titles.append(title)
    return keys([label, *titles, " ".join(titles)])


def _contains(haystack, needle):
    """Whether a title occurs in a longer one, on word boundaries unless it is
    Chinese, which has none but for its numbers. A single letter is no evidence."""
    if len(needle) < 2:
        return False
    if _CJK_RE.search(needle):
        return bool(re.search(re.escape(needle) + r'(?:(?<!\d)|(?!\d))', haystack))
    return f" {needle} " in f" {haystack} "


def compare_titles(ours, theirs):
    """AGREE, CONTAINS or CONFLICT for two sets of keys."""
    def short(titles):
        return {_TAIL_RE.sub("", k) for k in titles} - {""}

    if ours & (theirs | short(theirs)) or short(ours) & theirs:
        return AGREE
    if any(_contains(a, b) or _contains(b, a) for a in ours for b in theirs):
        return CONTAINS
    return CONFLICT


def _reads_whole(title):
    """Whether no part of a plain title was taken for something else: "10x10"."""
    return key(" ".join(parse(title).titles)) == key(title)


def _names(media):
    """The media's titles, both names joined as many sites write them, and the
    halves of one that joins them itself, as that of a file may: "老友记 Friends"."""
    names = [*media.titles, f"{media.title} {media.original_title}"]
    for title in media.titles:
        halves = parse(title).titles
        if len(set(map(is_latin, halves))) == 2 and _reads_whole(title):
            names += halves
    return names


# ---- the other fields ----

def _compare_ids(media, item):
    """An id of Kodi or the user outweighs those of the sites."""
    found = {(a.source in identity.TRUSTED, identity.relation(a, b))
             for a in media.external_ids for b in item.external_ids}
    for relation, outcome in (((True, "same"), AGREE), ((True, "conflict"), CONFLICT),
                              ((False, "same"), AGREE)):
        if relation in found:
            return outcome
    # a site that does not say what its id stands for, but the media has the same
    unplaced = {(i.namespace, i.value) for i in item.external_ids if i.scope == SCOPE_UNKNOWN}
    scopes = {i.scope for i in media.external_ids if (i.namespace, i.value) in unplaced}
    if scopes & {SCOPE_MOVIE, SCOPE_SEASON}:
        return AGREE
    if SCOPE_SERIES in scopes:
        return LINKED
    return DISPUTED if (False, "conflict") in found else UNKNOWN


def _compare_years(media, year, earlier=1):
    """Sites date a season by its own year, Kodi often by the series', so it may
    be later, and only so many years earlier."""
    if not media.year or not year:
        return UNKNOWN
    gap = year - media.year
    if media.media_type != TV:
        return AGREE if abs(gap) <= 1 else CONFLICT
    if gap < -earlier or media.season == 1 and gap > 1:
        return CONFLICT
    return LATE if media.season and gap > media.season + 4 else AGREE


def _compare_kinds(media, work):
    """A season makes a work a series, unless a film is called "Open Season 3"."""
    kind = work.media_type
    if work.season is not None and not (media.media_type == MOVIE and any(
            parse(t).seasons == (work.season,) for t in media.titles)):
        kind = TV
    if not kind or not media.media_type:
        return UNKNOWN
    return AGREE if kind == media.media_type else CONFLICT


def _readings(media):
    """[(keys of the titles, season, what a listing without a season is)] under
    which sites may have the media, first as Kodi has it. Season 2 of 半泽直树 may
    be a work called 半泽直树2; and Planet Earth III, which Kodi has as a series
    of its own, the third season of Planet Earth."""
    season = media.season
    later = (season or 0) > 1
    readings = [(keys(_names(media)), season, UNPLACED if later else UNKNOWN)]
    if media.media_type == TV and later:
        numbered = [f"{title} {season}" for title in media.titles]
        readings.append((keys([*numbered, " ".join(numbered[:2])]), season, AGREE))
    elif media.media_type == TV and season != 0:
        for title in media.titles:
            name = parse(title)
            if len(name.seasons) == 1:
                readings.append((keys(name.titles), name.seasons[0], UNPLACED))
            elif name.sequel:
                series = key(title)[:-len(str(name.sequel))].strip()
                readings.append(({series}, name.sequel, UNPLACED))
    return readings


# ---- works ----

# DOUBTED is an equal title with something else speaking against it. From
# LIKELY on a work may be taken without asking.
NO, POSSIBLE, DOUBTED, LIKELY, SAME = range(5)


def _verdict(kind, ids, title, season, year):
    """The first rule that applies."""
    if CONFLICT in (kind, ids, season):
        return NO
    if ids == AGREE or ids == LINKED and season == AGREE:
        return SAME
    if ids == LINKED:
        return DOUBTED if season == UNPLACED else LIKELY
    if title == CONFLICT:
        return NO
    if title == CONTAINS:
        return NO if year == CONFLICT else POSSIBLE
    if year in (CONFLICT, LATE) or ids == DISPUTED or season == UNPLACED:
        return DOUBTED
    return LIKELY


def _judge(media, work):
    """(verdict, how much agrees exactly) of the reading that fits best."""
    labels = set().union(*map(_label_keys, [work.title, *work.aliases]))
    kind, ids = _compare_kinds(media, work), _compare_ids(media, work)
    year = _compare_years(media, work.year)
    judged = []
    for titles, wanted, unmarked in _readings(media):
        title = compare_titles(titles, labels)
        if judged and title != AGREE:
            continue    # the other readings are guesses that only their title confirms
        season = unmarked if work.season is None else \
            UNKNOWN if not wanted else AGREE if work.season == wanted else CONFLICT
        judged.append((_verdict(kind, ids, title, season, year),
                       [season, year, AGREE if titles & labels else UNKNOWN].count(AGREE)))
    return max(judged)


def verdict(media, work):
    """How sure it is that the work is what is playing: NO to SAME."""
    return _judge(media, work)[0]


def judge_works(media, works):
    """(chosen or None, plausible works best first). A work is chosen when it is
    at least LIKELY and none is as good; a year or season that agrees outweighs
    one that a listing leaves out."""
    judged = sorted(((_judge(media, w), w) for w in works), key=lambda pair: pair[0], reverse=True)
    judged = [(rank, work) for rank, work in judged if rank[0] > NO]
    ranks = [rank for rank, _ in judged]
    clear = ranks and ranks[0][0] >= LIKELY and ranks.count(ranks[0]) == 1
    return (judged[0][1] if clear else None), [work for _, work in judged]


def same_listing(a, b):
    """Whether two sites list one work."""
    return (any(identity.relation(x, y) == "same" for x in a.external_ids for y in b.external_ids)
            or (a.season, a.year) == (b.season, b.year)
            and bool(_label_keys(a.title) & _label_keys(b.title)))


def answer_among(media, answer, works):
    """Which of a site's works is the one that the user chose on another site,
    None when it has none: the only one listed alike, else the one that fits
    the media and names no other year than the answer."""
    twins = [work for work in works if same_listing(answer, work)]
    if len(twins) == 1:
        return twins[0]
    works = [work for work in works if work.year in (None, answer.year)]
    return judge_works(replace(media, year=answer.year or media.year), works)[0]


def means(typed, media):
    """Whether a title the user typed means the media itself: the numbers are the
    same, and a site's listing with that title and year would be taken for it."""
    numbers = (typed.season, typed.episode) == (media.season, media.episode)
    return numbers and verdict(media, WorkCandidate(
        "", "", typed.title, year=typed.year, media_type=typed.media_type,
        season=typed.season)) >= LIKELY


# ---- subtitles ----

EXACT, SPAN, PACK, UNSURE = 4, 3, 2, 1   # how a subtitle covers the episode; 0 is not at all


def covers(name, season, episode, absolute=None, filed=None):
    """How a file of that Name covers an episode of a series; `absolute` is the
    episode's number across all seasons, `filed` the season a site states."""
    if name.special and not name.extras:
        return 0
    seasons = name.seasons if filed is None else (filed,)
    episodes = name.episodes
    if season is not None and seasons and season not in seasons:
        # "S01E28" can still be an anime's absolute number
        return UNSURE if absolute and seasons == (1,) and absolute in episodes else 0
    if season and name.seasons and season not in name.seasons:
        return UNSURE   # filed under this season by the site, but named for another
    if not episodes and (seasons or name.complete):
        return PACK
    if episode in episodes:
        if len(episodes) > 1:
            return PACK if len(episodes) > 3 else SPAN
        # a bare "03" in a later season may be the absolute number of season 1
        return EXACT if seasons or season in (None, 1) else UNSURE
    if absolute in episodes and not name.seasons:
        return EXACT if len(episodes) == 1 else PACK
    if name.alt:
        return UNSURE if any(s in (None, season) and e in (None, episode)
                             for s, e in name.alt) else 0
    return 0 if episodes else UNSURE


def episode_fit(media, sub):
    """How the subtitle covers what is playing, by what the site and the name state."""
    name = parse(sub.title)
    if media.media_type != TV:
        # numbers may be the title's: "10x10", "Open Season 3"
        film = not name.seasons and len(name.episodes) < 2 or any(
            (n.seasons, n.episodes) == (name.seasons, name.episodes)
            for n in map(parse, media.titles))
        if media.media_type == MOVIE:
            return EXACT if film else 0
        return EXACT if film and sub.season is None else UNSURE
    if sub.episode is not None and len(name.episodes) < 2:
        name = replace(name, episodes=(sub.episode,))
    if sub.is_pack:     # it may hold specials beside the episodes
        name = replace(name, special=False, complete=True)
    seasons = name.seasons if sub.season is None else (sub.season,)
    if media.episode is None and media.absolute_episode is None:
        return UNSURE if not media.season or not seasons or media.season in seasons else 0
    if media.season == 0:
        if seasons == (0,) and name.episodes:
            return EXACT if media.episode in name.episodes else 0
        # OVA and SP numbers do not follow those of season 0
        return UNSURE if name.special or not name.episodes and not seasons else 0
    return covers(name, media.season, media.episode, media.absolute_episode, sub.season)


def _title_of_hit(media, sub):
    """How the title of a subtitle compares with the media's."""
    name = parse(sub.title)
    whole = key(sub.title)
    odd = keys(t for t in media.titles if not _reads_whole(t))
    if any(whole.startswith(f"{k} ") or _contains(whole, k) for k in odd):
        return AGREE
    theirs = keys([*name.titles, " ".join(name.titles)])
    if _CJK_RE.search(name.release.group):  # "[千与千寻][Spirited.Away]" looks like a group
        theirs |= keys([name.release.group])
    if sub.work_title:
        theirs |= _label_keys(sub.work_title)
    ours = keys(_names(media))
    if compare_titles(ours, theirs) == AGREE:
        return AGREE
    # a shorter title is another work's: "教父" is not "教父2"
    return CONTAINS if any(_contains(b, a) for a in ours for b in theirs) else CONFLICT


def _year_in_name(media, sub):
    """The year in the name of a subtitle, unless the title has it: "1923"."""
    year = parse(sub.title).year
    return None if any(str(year) in title for title in media.titles) else year


def belongs(media, sub):
    """Whether a subtitle found without a work is of the played media."""
    ids = _compare_ids(media, sub)
    if ids in (AGREE, CONFLICT):
        return ids == AGREE
    if _title_of_hit(media, sub) == CONFLICT:
        return False
    if media.media_type != TV:
        return _compare_years(media, sub.work_year or _year_in_name(media, sub)) != CONFLICT
    # The year that a site states may be the episode's; a name has the series',
    # which is earlier than the media's when that is of the season.
    return _compare_years(media, _year_in_name(media, sub), media.season or 1) != CONFLICT


def _is_doubtful(media, video, sub):
    """Whether a subtitle names a longer title than the media's, as a spin-off
    does ("Dexter: Resurrection"), or another year. Such names can also be
    noise, or the video's own, so they only rank lower."""
    name = parse(sub.title)
    if _compare_years(media, sub.work_year or _year_in_name(media, sub)) == CONFLICT:
        return True
    if not (sub.work_title or name.year or name.episodes):
        return False    # nothing shows where the title ends
    return (_title_of_hit(media, sub) == CONTAINS
            and not keys(name.titles) & keys(video.titles))


def release_fit(video, sub):
    """-1 another source, 0 nothing in common known, 1 same source, 2 same group and source."""
    if sub.source and video.source and sub.source != video.source:
        return -1
    if sub.edition != video.edition and (sub.edition or video.edition) and sub.source:
        return -1
    if video.group and sub.group == video.group:
        return 2
    return 1 if video.source and sub.source == video.source else 0


def _origins(sub):
    return set(sub.origins) | ({"machine"} if sub.machine_translated else set()) \
        | ({"ai"} if sub.ai_translated else set())


def allowed(sub, prefs):
    """The user's filters. A subtitle that says nothing about a property passes it."""
    if prefs.get("bilingual_only") and not sub.bilingual \
            or prefs.get("human_only") and _origins(sub) & {"ai", "machine"}:
        return False
    langs = prefs.get("langs")
    return not langs or not sub.langs or hides_chinese(sub.langs, sub.bilingual) \
        or bool(set(langs) & set(sub.langs))


def _language_tier(sub):
    """Simplified before traditional, bilingual before single."""
    base = 0 if "chs" in sub.langs or hides_chinese(sub.langs, sub.bilingual) else \
        2 if set(sub.langs) & {"cht", "yue"} else 4
    return base + (0 if sub.bilingual else 1)


def rank_subtitles(media, subs, prefs, order, log=noop_log):
    """Filter, score, group by provider in the user's order, best first.

    prefs: langs (a list of allowed codes), bilingual_only and human_only.
    order: provider names.
    """
    video = parse(media.video_filename)
    kept = {}
    for sub in subs:
        fit = episode_fit(media, sub)
        if not fit or not allowed(sub, prefs):
            continue
        release = parse(sub.title).release
        # each part outweighs all that follow it
        score = (20 * fit + 10 * sub.hash_match + 5 * (not _is_doubtful(media, video, sub))
                 + 1 + release_fit(video.release, release))
        rank = (order.index(sub.provider) if sub.provider in order else len(order),
                -score, _language_tier(sub),
                min((ORIGINS.index(o) for o in _origins(sub) if o in ORIGINS), default=2),
                not (video.release.resolution and release.resolution == video.release.resolution),
                not (video.release.platform and release.platform == video.release.platform),
                -(sub.downloads or 0), sub.title, sub.provider_subtitle_id)
        twin = (sub.provider, sub.provider_subtitle_id)
        if twin not in kept:
            kept[twin] = (rank, replace(sub, match_score=float(score)))
    log(f"kept {len(kept)}/{len(subs)} subtitles")
    return [sub for _, sub in sorted(kept.values(), key=lambda pair: pair[0])]
