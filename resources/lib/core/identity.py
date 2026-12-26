# -*- coding: utf-8 -*-
"""External ids: normalising them, reading them off links, and deciding
which of them are safe to share between providers."""
import re
import urllib.parse
from dataclasses import replace

from .models import (SCOPE_EPISODE, SCOPE_MOVIE, SCOPE_SEASON, SCOPE_SERIES, SCOPE_UNKNOWN,
                     TV, ExternalId)

SHARE_CONFIDENCE = 0.8   # below this an id is kept as evidence but never searched with

_HOSTS = (("imdb.com", "imdb", re.compile(r"/title/(tt\d+)")),
          ("douban.com", "douban", re.compile(r"/(?:subject|movie)/(\d+)")),
          ("themoviedb.org", "tmdb", re.compile(r"/(?:movie|tv)/(\d+)")))


def normalize(namespace, raw):
    """Canonical value of an id given as text, number or URL; "" when it is not one.
    imdb is "tt" + at least seven digits, the others plain digits."""
    m = re.search(r"\d+", str(raw or "").rsplit("/title/", 1)[-1])
    number = m.group(0).lstrip("0") if m else ""
    if not number:
        return ""
    return f"tt{number.zfill(7)}" if namespace == "imdb" else number


def make_id(namespace, raw, **fields):
    """ExternalId with a normalised value and the raw text as evidence, or None."""
    value = normalize(namespace, raw)
    fields.setdefault("evidence", str(raw))
    return ExternalId(namespace, value, **fields) if value else None


def id_from_url(url, **fields):
    """ExternalId named by a link's host and path (never by its text), or None."""
    parts = urllib.parse.urlparse(url or "")
    host = (parts.hostname or "").lower()
    for domain, namespace, path_re in _HOSTS:
        if host == domain or host.endswith("." + domain):
            m = path_re.search(parts.path)
            return make_id(namespace, m.group(1), evidence=url, **fields) if m else None
    return None


def page_ids(urls, provider, media_type, season):
    """Ids linked from a provider's work page.

    A movie page's ids identify the movie. A season page's Douban id is the
    season's, since Douban lists seasons separately; its IMDb link may be
    the series, the season's first episode or another episode, so its scope
    stays unknown (SubHD and Zimuku link different ones for the same season).
    """
    found = {}
    for url in urls:
        eid = id_from_url(url, source=provider, confidence=0.9)
        if not eid:
            continue
        if media_type == TV:
            eid = (replace(eid, scope=SCOPE_SEASON, season=season)
                   if eid.namespace == "douban" and season is not None
                   else replace(eid, confidence=0.5))
        elif media_type:
            eid = replace(eid, scope=SCOPE_MOVIE)
        found.setdefault((eid.namespace, eid.value), eid)
    return list(found.values())


def _slot(eid):
    """What an id claims to be the id of; two values in one slot conflict."""
    return (eid.namespace, eid.scope,
            eid.season if eid.scope in (SCOPE_SEASON, SCOPE_EPISODE) else None,
            eid.episode if eid.scope == SCOPE_EPISODE else None)


def relation(a, b):
    """'same', 'conflict' or None (they say nothing about each other)."""
    if a.namespace != b.namespace or SCOPE_UNKNOWN in (a.scope, b.scope) or _slot(a) != _slot(b):
        return None
    return "same" if a.value == b.value else "conflict"


def shareable(ids, media):
    """The ids that may drive another provider's search.

    Needs a known scope, enough confidence and, for season and episode ids,
    the season and episode being played. When two sources put different
    values in one slot, an id from Kodi or the user wins; otherwise the slot
    is dropped, because nothing says which site is wrong.
    """
    slots = {}
    for eid in ids:
        if eid.scope == SCOPE_UNKNOWN or eid.confidence < SHARE_CONFIDENCE:
            continue
        if eid.scope in (SCOPE_SEASON, SCOPE_EPISODE) and eid.season != media.season:
            continue
        if eid.scope == SCOPE_EPISODE and eid.episode != media.episode:
            continue
        slots.setdefault(_slot(eid), []).append(eid)
    out = []
    for group in slots.values():
        trusted = [e for e in group if e.source in ("kodi", "user")] or group
        if len({e.value for e in trusted}) == 1:
            out.append(max(trusted, key=lambda e: e.confidence))
    return out


def find(ids, namespace, *scopes):
    """First id of a namespace with one of the scopes, or None."""
    return next((e for scope in scopes for e in ids
                 if e.namespace == namespace and e.scope == scope), None)


def series_id(ids, namespace):
    return find(ids, namespace, SCOPE_SERIES)
