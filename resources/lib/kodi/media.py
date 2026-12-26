# -*- coding: utf-8 -*-
"""The played item as a MediaContext: Kodi's metadata, the file name, the user."""
import os
import urllib.parse
from dataclasses import replace

import xbmc
import xbmcgui
import xbmcvfs

from core.identity import make_id
from core.matcher import (FOLDER_SEASON_RE, YEAR_TOKEN_RE, coverage, parse_filename,
                          season_number)
from core.models import (MOVIE, SCOPE_EPISODE, SCOPE_MOVIE, SCOPE_SERIES, SCOPE_UNKNOWN, TV,
                         MediaContext)
from core.moviehash import movie_hash

from .common import L, choose, jsonrpc, log

GENERIC_FOLDERS = {"movie", "movies", "tv", "tvshows", "shows", "series",
                   "video", "videos", "media", "download", "downloads", "新建文件夹"}
STREAMS = ("http", "https", "plugin", "rtmp", "rtsp", "pvr", "upnp", "udp")
WEBDAV = ("dav", "davs")     # folders that can be listed, with percent-encoded names


def _hashlike(title):
    """Release-name residue rather than a title: a hash blob ('bd26e8f2b1ee')
    plus whatever tag stripping left beside it ('DL', '5') — digits somewhere
    and no token that reads as a word (3+ letters, or any non-ASCII script)."""
    return (any(c.isdigit() for c in title)
            and not YEAR_TOKEN_RE.match(title)
            and not any(t.isalpha() and (len(t) > 2 or not t.isascii())
                        for t in title.split()))


def _int(value):
    return int(value) if value else None


def from_filename(filename, folder):
    """MediaContext for unscraped items: parse the release name; the parent
    folder (one show per folder, season marker stripped) rescues hash-like
    or empty filenames."""
    stem = os.path.splitext(filename)[0]
    parsed = parse_filename(stem)
    if not parsed["title"] or _hashlike(parsed["title"]):
        folder, season = folder.strip(), ""
        m = FOLDER_SEASON_RE.search(folder)
        if m:
            season = season_number(m.group(1) or m.group(2) or m.group(3)) or ""
            folder = folder[:m.start()].strip(" .-_")
        outer = parse_filename(folder)
        if outer["title"] and outer["title"].lower() not in GENERIC_FOLDERS:
            parsed = {"title": outer["title"], "year": parsed["year"] or outer["year"],
                      "season": parsed["season"] or outer["season"] or season,
                      "episode": parsed["episode"]}
    season, episode = _int(parsed["season"]), _int(parsed["episode"])
    is_tv = season is not None or episode is not None
    return MediaContext(TV if is_tv else None, parsed["title"], year=_int(parsed["year"]),
                        season=season, episode=episode, video_filename=filename,
                        # "Title - 28" does not say whether 28 counts from season 1
                        absolute_episode=episode if season is None else None, source="filename")


def _unique_ids(tag, scope, **fields):
    ids = (make_id(namespace, tag.getUniqueID(namespace), scope=scope, source="kodi",
                   confidence=0.95, **fields) for namespace in ("imdb", "tmdb", "douban"))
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
        return from_filename(filename, os.path.basename(os.path.dirname(plain_path(path))))
    year = tag.getYear() or None
    if not tvshow:
        # sites list bilingual titles, so both names matter
        return MediaContext(MOVIE, title or original, original, year=year, video_filename=filename,
                            external_ids=_unique_ids(tag, SCOPE_MOVIE), source="kodi")
    season, episode = tag.getSeason(), tag.getEpisode()
    episode = episode if episode > 0 else None
    season = season if season > 0 or (season == 0 and episode) else None
    show = _show_details()
    # outside the library an add-on may have put the series' id on the episode
    ids = _unique_ids(tag, SCOPE_EPISODE if show else SCOPE_UNKNOWN, season=season,
                      episode=episode)
    ids += filter(None, (make_id(k, v, scope=SCOPE_SERIES, source="kodi", confidence=0.95)
                         for k, v in show.get("uniqueid", {}).items()
                         if k in ("imdb", "tmdb", "douban")))
    named = coverage(filename)
    absolute = named.episodes[0] if len(named.episodes) == 1 and not named.seasons \
        and named.episodes[0] != episode else None
    return MediaContext(TV, tvshow, show.get("originaltitle", "").strip(),
                        year=show.get("year") or year, season=season, episode=episode,
                        absolute_episode=absolute, video_filename=filename,
                        external_ids=ids, source="kodi")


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
    parsed = parse_filename(text)
    playing = playing or MediaContext()
    season, episode = _int(parsed["season"]), _int(parsed["episode"])
    is_tv = season is not None or episode is not None or playing.media_type == TV
    return replace(
        playing, media_type=TV if is_tv else playing.media_type,
        title=parsed["title"] or text.strip(), original_title="", aliases=[],
        year=_int(parsed["year"]), external_ids=[], source="user",
        season=season if season is not None else playing.season,
        episode=episode if episode is not None else playing.episode)


def correct(media):
    """Let the user fix title, kind, year, season and episode; None on cancel."""
    dialog = xbmcgui.Dialog()
    kinds = {MOVIE: L(30721), TV: L(30722), None: L(30723)}
    fixed = replace(media, external_ids=[], original_title="", aliases=[], source="user")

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
