# -*- coding: utf-8 -*-
"""The played item as a MediaContext: Kodi's metadata, the file name, the user."""
import os
import urllib.parse
from dataclasses import replace

import xbmc
import xbmcgui
import xbmcvfs

from core.identity import make_id
from core.models import (MOVIE, SCOPE_EPISODE, SCOPE_MOVIE, SCOPE_SERIES, SCOPE_UNKNOWN, TV,
                         MediaContext)
from core.matching import is_latin
from core.moviehash import movie_hash
from core.names import one, parse, parse_path

from .common import L, choose, jsonrpc, log

STREAMS = ("http", "https", "plugin", "rtmp", "rtsp", "pvr", "upnp", "udp")
WEBDAV = ("dav", "davs")     # folders that can be listed, with percent-encoded names


def from_file(path):
    """MediaContext of an unscraped file, by its name and those of its folders."""
    name = parse_path(path)
    season, episode = one(name.seasons), name.episodes[0] if name.episodes else None
    is_tv = bool(name.seasons or name.episodes)
    return MediaContext(TV if is_tv else None, " ".join(name.titles), year=name.year,
                        season=season, episode=episode, video_filename=os.path.basename(path),
                        # "Title - 28" does not say whether 28 counts from season 1
                        absolute_episode=None if name.seasons else episode)


def _unique_ids(tag, scope, **fields):
    ids = (make_id(namespace, tag.getUniqueID(namespace), scope=scope, source="kodi", **fields)
           for namespace in ("imdb", "tmdb", "douban"))
    return [i for i in ids if i]


def _show_details():
    """The playing show's library entry: the episode tag has neither its
    original title nor its year nor its ids. {} when it is not in the library."""
    dbid = xbmc.getInfoLabel("VideoPlayer.TvShowDBID")
    if not dbid or not dbid.isdigit():
        return {}
    return jsonrpc("VideoLibrary.GetTVShowDetails",
                   {"tvshowid": int(dbid), "properties": ["originaltitle", "year", "uniqueid"]}
                   ).get("tvshowdetails", {})


def playing_path():
    """Path of the playing file, "" when nothing plays; the first part of a stack."""
    try:
        path = xbmc.Player().getPlayingFile()
    except RuntimeError:
        return ""
    if path.startswith("stack://"):
        path = path[len("stack://"):].split(" , ")[0].replace(",,", ",")
    return path


def plain_path(path):
    """A path with its names as people read them: those of a URL are
    percent-encoded, and a query or Kodi's |options may follow."""
    if "://" in path and path.split("://")[0] in STREAMS + WEBDAV:
        path = urllib.parse.unquote(urllib.parse.urlsplit(path.split("|")[0]).path)
    return path.rstrip("/")


def file_name(path):
    return os.path.basename(plain_path(path))


def _release_title(name, *known):
    """[the Latin title in a file's name], when Kodi knows none: many libraries
    are all Chinese, and sites translate titles in different ways. Only of a
    name that reads like a release, unlike "movie" and "01 - Pilot"."""
    if any(map(is_latin, known)) or not (name.year or name.seasons or name.release.resolution):
        return []
    return list(filter(is_latin, name.titles))[:1]


def current():
    """MediaContext of the playing video, or None when nothing plays."""
    path = playing_path()
    if not path:
        return None
    try:
        tag = xbmc.Player().getVideoInfoTag()
    except RuntimeError:  # playback has just ended
        return None
    filename = file_name(path)
    tvshow = tag.getTVShowTitle().strip()
    title, original = tag.getTitle().strip(), tag.getOriginalTitle().strip()
    # unscraped: no titles at all, or Kodi echoed the file name back as the
    # title (its label for non-library items)
    names = ("", filename, os.path.splitext(filename)[0])
    if not tvshow and not original and (title in names or urllib.parse.unquote(title) in names):
        return from_file(plain_path(path))
    year, named = tag.getYear() or None, parse(filename)
    if not tvshow:
        # sites list bilingual titles, so both names matter
        return MediaContext(MOVIE, title or original, original, _release_title(named, title, original),
                            year=year, video_filename=filename,
                            external_ids=_unique_ids(tag, SCOPE_MOVIE))
    season, episode = tag.getSeason(), tag.getEpisode()
    episode = episode if episode > 0 else None
    season = season if season > 0 or (season == 0 and episode) else None
    show = _show_details()
    # outside the library an add-on may have put the series' id on the episode
    ids = _unique_ids(tag, SCOPE_EPISODE if show else SCOPE_UNKNOWN, season=season,
                      episode=episode)
    ids += filter(None, (make_id(k, v, scope=SCOPE_SERIES, source="kodi")
                         for k, v in show.get("uniqueid", {}).items()
                         if k in ("imdb", "tmdb", "douban")))
    original = show.get("originaltitle", "").strip()
    absolute = None if named.seasons or one(named.episodes) == episode else one(named.episodes)
    return MediaContext(TV, tvshow, original, _release_title(named, tvshow, original),
                        year=show.get("year") or year, season=season, episode=episode,
                        absolute_episode=absolute, video_filename=filename,
                        external_ids=ids)


def with_hash(media):
    """Media with the OpenSubtitles hash when the file allows cheap random reads."""
    path = playing_path()
    if not path or path.split("://")[0] in STREAMS:
        return media
    file = xbmcvfs.File(path)
    try:
        def read_range(offset, length):
            file.seek(offset, 0)
            return bytes(file.readBytes(length))

        return replace(media, movie_hash=movie_hash(file.size(), read_range) or "")
    except Exception as e:
        log(f"no movie hash: {type(e).__name__}")
        return media
    finally:
        file.close()


# ---- corrections ----

def from_text(text, playing):
    """MediaContext for a title the user typed, which may carry a year and
    "S02E05". What it leaves out comes from the playing item."""
    name = parse(text)
    playing = playing or MediaContext()
    title, season, episode = " ".join(name.titles), one(name.seasons), one(name.episodes)
    if name.weak:       # "The 100" is typed as a title, not as an episode
        title, episode = text.strip(), None
    typed = playing if season is episode is None else replace(
        playing, media_type=TV, season=playing.season if season is None else season,
        episode=playing.episode if episode is None else episode, absolute_episode=None)
    if not title:
        return typed
    return replace(typed, title=title, original_title="", aliases=[], year=name.year,
                   external_ids=[])


def correct(media):
    """Let the user fix title, kind, year, season and episode; None on cancel."""
    dialog = xbmcgui.Dialog()
    kinds = {MOVIE: L(30721), TV: L(30722), None: L(30723)}
    fixed = replace(media, external_ids=[], original_title="", aliases=[])

    def shown(value):
        return "—" if value is None else value

    while True:
        tv = fixed.media_type == TV
        rows = [(L(30724), "search"), (f"{L(30725)}: {fixed.title}", "title"),
                (f"{L(30726)}: {kinds[fixed.media_type]}", "kind"),
                (f"{L(30727)}: {shown(fixed.year)}", "year")]
        if tv:
            rows += [(f"{L(30728)}: {shown(fixed.season)}", "season"),
                     (f"{L(30729)}: {shown(fixed.episode)}", "episode"),
                     (f"{L(30730)}: {shown(fixed.absolute_episode)}", "absolute_episode")]
        index = choose(L(30720), [label for label, _ in rows])
        if index is None:
            return None
        field = rows[index][1]
        if field == "search":
            if fixed.title:
                return fixed
        elif field == "title":
            fixed.title = dialog.input(L(30725), fixed.title).strip() or fixed.title
        elif field == "kind":
            picked = choose(L(30726), [kinds[MOVIE], kinds[TV]])
            if picked == 0:
                fixed = replace(fixed, media_type=MOVIE, season=None, episode=None,
                                absolute_episode=None)
            elif picked == 1:
                fixed.media_type = TV
        else:
            value = getattr(fixed, field)
            # season 0 holds the specials; the others are cleared by a 0
            heading = rows[index][0] if field == "season" else L(30731) % rows[index][0]
            typed = dialog.input(heading, "" if value is None else str(value),
                                 type=xbmcgui.INPUT_NUMERIC)
            if typed.isdigit():     # Back returns ""
                setattr(fixed, field, int(typed) if field == "season" else int(typed) or None)
