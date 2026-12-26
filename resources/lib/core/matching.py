# -*- coding: utf-8 -*-
"""Judging works and subtitles against the played media.

Being the right work and the right episode always comes first: no release
name, download count or rating can lift a subtitle over that.
"""
import re
import unicodedata
from dataclasses import replace

from . import identity
from .http import noop_log
from .matcher import SEASON_RE, YEAR_RE, coverage, parse_filename, parse_release
from .models import MOVIE, SCOPE_SERIES, SCOPE_UNKNOWN, SOURCES, TV

ACCEPT = 0.8        # a work scoring this may be taken without asking
MARGIN = 0.1        # ... when the next different work is at least this far behind
DOUBTED = 0.7       # the most a work gets that the user should confirm
PLAUSIBLE = 0.4     # below this a work is not even offered

# ---- titles ----

_CJK = r'\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af'
_CJK_RE = re.compile(f'[{_CJK}]')


def normalize_title(text):
    """Case, width, accents and punctuation do not distinguish titles."""
    text = unicodedata.normalize("NFKD", text).casefold().replace("&", " and ")
    text = "".join(c for c in text if not unicodedata.combining(c)).replace("'", "").replace("’", "")
    return " ".join(re.findall(r'\w+', unicodedata.normalize("NFC", text).replace("_", " ")))


def title_forms(text):
    """Normalised titles a site label stands for: "绝命毒师 第四季 Breaking
    Bad (2011)" is that show in Chinese, in English and in both. The number
    of a sequel ("教父 2") stays with its title."""
    text = " ".join(SEASON_RE.sub(" ", YEAR_RE.sub(" ", text)).split())
    text = re.sub(rf'(?<=[{_CJK}]) (?=(?:\d+|[IVX]+)$)', "", text)
    forms = [text]
    cjk = list(_CJK_RE.finditer(text))
    if cjk:
        cut = cjk[-1].end()
        m = re.match(r'\S*', text[cut:])  # finish the token: "战狼2 Wolf Warrior 2"
        cut += m.end()
        forms += [text[:cut], text[cut:]]
    return {f for f in map(normalize_title, forms) if f}


def _contains(haystack, needle):
    """Whether a normalised title occurs in a normalised text, on word
    boundaries unless it is Chinese, which has none but for its numbers."""
    if len(needle) < 2:
        return needle == haystack
    if _CJK_RE.search(needle):
        needle = re.sub(rf'(?<=[{_CJK}])(?=[\da-z])', " ?", needle)
        return bool(re.search(needle + r'(?:(?<!\d)|(?!\d))', haystack))
    return f" {needle} " in f" {haystack} "


def title_similarity(wanted, texts):
    """1.0 the same title, 0.6 one contains the other, else 0.0."""
    want = set().union(*map(title_forms, wanted)) if wanted else set()
    have = set().union(*map(title_forms, texts)) if texts else set()
    if want & have:
        return 1.0
    if any(_contains(h, w) or _contains(w, h) for w in want for h in have):
        return 0.6
    return 0.0


def _names(media):
    """The media's titles, and both names joined as many sites write them."""
    return [*media.titles, f"{media.title} {media.original_title}"]


# ---- works ----

def _id_relation(media, item):
    """How the ids of a work or subtitle relate to the media's: 'same',
    'conflict', 'doubt' (a conflict with an id only a site stated) or None."""
    found = [(a.source in identity.TRUSTED, identity.relation(a, b))
             for a in media.external_ids for b in item.external_ids]
    for relation in ((True, "same"), (True, "conflict"), (False, "same")):
        if relation in found:
            return relation[1]
    return "doubt" if (False, "conflict") in found else None


def _year_fits(media, year):
    """Whether a work, season or episode of that year can be the media's.
    Sites date a season by its own year, Kodi often by the series'."""
    gap = year - media.year
    if media.media_type == TV:
        return gap >= -1 and (media.season != 1 or gap <= 1)
    return abs(gap) <= 1


def score_work(media, work):
    """Confidence 0..1 that the work is what is playing; 0 rules it out."""
    if media.media_type and work.media_type and media.media_type != work.media_type:
        return 0.0
    tv = media.media_type == TV
    if tv and media.season and work.season is not None and work.season != media.season:
        return 0.0
    if media.media_type == MOVIE and work.season is not None \
            and not any(coverage(t).seasons == (work.season,) for t in media.titles):
        return 0.0      # but "Open Season 3" is a film
    relation = _id_relation(media, work)
    if relation in ("same", "conflict"):
        return 1.0 if relation == "same" else 0.0
    # a series listed without a season is mostly its first
    unplaced = tv and (media.season or 0) > 1 and work.season is None
    # an IMDb link of unknown scope that equals the known series id confirms
    # the series; the season was compared above
    series = {(e.namespace, e.value) for e in media.external_ids if e.scope == SCOPE_SERIES}
    if tv and any(e.scope == SCOPE_UNKNOWN and (e.namespace, e.value) in series
                  for e in work.external_ids):
        return DOUBTED if unplaced else 0.95

    score = 0.9 * title_similarity(_names(media), [work.title, *work.aliases])
    if not score:
        return 0.0
    if media.year and work.year:
        gap = work.year - media.year
        if tv:
            if not _year_fits(media, work.year):
                score -= 0.35
            elif media.season and gap > media.season + 4:
                score -= 0.15   # a long break, or a later namesake: ask
            elif gap == 0:
                score += 0.05
        else:
            score += 0.1 if gap == 0 else 0.0 if _year_fits(media, work.year) else -0.5
    elif media.year or work.year or not tv:
        score -= 0.05
    if tv and media.season and work.season is None:
        score -= 0.05
    if tv and not media.season and work.season is not None:
        score -= 0.05
    if unplaced or relation == "doubt":
        score = min(score, DOUBTED)
    return round(max(0.0, min(score, 0.99)), 3)  # 1.0 is for ids


def same_work(a, b):
    """Whether two listings are one work as far as they tell. A missing year
    is enough of a difference, remakes share a title, unless the season agrees."""
    relations = {identity.relation(x, y) for x in a.external_ids for y in b.external_ids}
    if "same" in relations or "conflict" in relations:
        return "same" in relations
    return ((a.season or 1) == (b.season or 1)
            and (a.year == b.year or a.season is not None and a.season == b.season
                 and not (a.year and b.year))
            and title_similarity([a.title, *a.aliases], [b.title, *b.aliases]) == 1.0)


def judge_works(media, works):
    """(chosen or None, plausible works best first)."""
    scored = [replace(w, confidence=score_work(media, w)) for w in works]
    plausible = sorted((w for w in scored if w.confidence >= PLAUSIBLE),
                       key=lambda w: -w.confidence)
    if not plausible:
        return None, []
    best = plausible[0]
    rival = next((w for w in plausible[1:] if not same_work(best, w)), None)
    twin = any(same_work(best, w) and w.confidence == best.confidence for w in plausible[1:])
    clear = (rival is None or best.confidence - rival.confidence >= MARGIN) and not twin
    return (best if clear and best.confidence >= ACCEPT else None), plausible


# ---- subtitles ----

EXACT, SPAN, PACK, UNSURE = 4, 3, 2, 1   # how a subtitle covers the episode; 0 is not at all


def episode_fit(media, sub):
    """How the subtitle covers the played episode, best evidence first:
    what the site states, then what the name states."""
    named = coverage(sub.title)
    seasons = (sub.season,) if sub.season is not None else named.seasons
    special = named.special or seasons == (0,)
    episodes = named.episodes if len(named.episodes) > 1 or sub.episode is None else (sub.episode,)
    if media.media_type == MOVIE:
        if any((c.seasons, c.episodes) == (named.seasons, named.episodes)
               for c in map(coverage, media.titles)):
            return EXACT    # the numbers are the title's: "10x10", "Open Season 3"
        return 0 if named.seasons or len(named.episodes) > 1 else EXACT
    if media.media_type != TV or (media.episode is None and media.absolute_episode is None):
        return UNSURE if not media.season or not seasons or media.season in seasons else 0
    if media.season == 0:
        if seasons == (0,) and episodes:
            return EXACT if media.episode in episodes else 0
        # OVA and SP numbers do not follow those of season 0
        return UNSURE if special or not episodes and not seasons else 0
    # a pack may hold specials beside the episodes: "[01-12+OVA]"
    if special and not sub.is_pack and len(named.episodes) < 2 and len(named.seasons) < 2:
        return 0
    if media.season is not None and seasons and media.season not in seasons:
        # "S01E28" can still be an anime's absolute number
        if media.absolute_episode and seasons == (1,) and media.absolute_episode in episodes:
            return UNSURE
        return 0
    if media.season and named.seasons and media.season not in named.seasons:
        return UNSURE   # filed under this season by the site, but named for another
    if not episodes:
        return PACK if seasons or sub.is_pack else UNSURE
    if media.episode in episodes:
        if len(episodes) > 1:
            return PACK if len(episodes) > 3 else SPAN
        # a bare "03" in a later season may be the absolute number of season 1
        return EXACT if seasons or media.season in (None, 1) else UNSURE
    if media.absolute_episode in episodes and not named.seasons:
        return EXACT if len(episodes) == 1 else PACK
    return 0


_YEARS_RE = re.compile(r'(?<!\d)((?:19|20)\d{2})(?![\dpix])')


def belongs(media, sub):
    """Whether a subtitle found without a work is of the played media."""
    relation = _id_relation(media, sub)
    if relation in ("same", "conflict"):
        return relation == "same"
    text = normalize_title(f"{sub.work_title} {sub.title}")
    if not any(_contains(text, form)
               for title in media.titles for form in title_forms(title)):
        return False
    if not media.year:
        return True
    if sub.work_year:
        return _year_fits(media, sub.work_year)
    years = {int(y) for y in _YEARS_RE.findall(sub.title)}
    years -= {int(y) for title in media.titles for y in _YEARS_RE.findall(title)}  # "1923"
    return not years or any(_year_fits(media, y) for y in years)


def _other_title(media, sub):
    """Whether a subtitle names a longer title than the media's, as a
    spin-off does: "Dexter: Resurrection". Such names can also be noise, so
    they only rank lower."""
    named = parse_filename(sub.title)
    title = sub.work_title or (named["title"] if named["year"] or named["episode"] else "")
    return bool(title) and 0 < title_similarity(_names(media), [title]) < 1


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
    if prefs.get("bilingual_only") and not sub.bilingual:
        return False
    return all(not want or not have or set(want) & set(have) for want, have in (
        (prefs.get("langs"), sub.langs), (prefs.get("formats"), sub.formats),
        (prefs.get("origins"), _origins(sub))))


def _language_tier(sub):
    """Simplified before traditional, bilingual before single."""
    base = 0 if "chs" in sub.langs else 2 if set(sub.langs) & {"cht", "yue"} else 4
    return base + (0 if sub.bilingual else 1)


def rank_subtitles(media, subs, prefs, order, log=noop_log):
    """Filter, score, group by provider in the user's order, best first.

    prefs: langs, formats and origins (lists of allowed codes) and
    bilingual_only. order: provider names.
    """
    video = parse_release(media.video_filename)
    kept = {}
    for sub in subs:
        fit = episode_fit(media, sub)
        if not fit or not allowed(sub, prefs):
            continue
        release = parse_release(sub.title)
        close = release_fit(video, release)
        key = (order.index(sub.provider) if sub.provider in order else len(order),
               -fit, not sub.hash_match, _other_title(media, sub), -close, _language_tier(sub),
               min((SOURCES.index(o) for o in _origins(sub) if o in SOURCES), default=2),
               not (video.resolution and release.resolution == video.resolution),
               not (video.platform and release.platform == video.platform),
               -(sub.downloads or 0), sub.title, sub.provider_subtitle_id)
        score = fit * 20 + (15 if sub.hash_match else 0) + close * 5 - _language_tier(sub)
        twin = (sub.provider, sub.provider_subtitle_id)
        if twin not in kept:
            kept[twin] = (key, replace(sub, match_score=float(score)))
    log(f"kept {len(kept)}/{len(subs)} subtitles")
    return [sub for _, sub in sorted(kept.values(), key=lambda pair: pair[0])]

