# -*- coding: utf-8 -*-
"""The subtitle window's side: list search results, hand over a download.

Kodi fetches one complete listing per search (CGUIDialogSubtitles runs a
CSubtitlesJob and assigns its finished items), so results cannot appear one
provider at a time: they are returned together, grouped by provider.
"""
import io
import os
import shutil
import sys
import urllib.parse
from datetime import timedelta
from functools import lru_cache
from types import SimpleNamespace

import xbmc
import xbmcgui
import xbmcplugin
import xbmcvfs

from core import archive, matching
from core.autosave import fanout_names, playback_candidates, rename_map, writable
from core.cache import media_key
from core.handoff import HandoffSession, lan_address
from core.models import (AUTH_FAILED, CANCELLED, CHALLENGE_REQUIRED, DOWNLOAD_UNAVAILABLE,
                         INVALID_FILE, LANGS, NETWORK_ERROR, NO_RESULTS, NOT_CONFIGURED, OK,
                         PARSE_ERROR, RATE_LIMITED, UNDECIDED, MediaContext, build_label)
from core.names import VIDEO_EXTS
from core.providers.registry import PROVIDERS
from core.service import Service

from . import config, handoff_dialog, media
from .common import ADDON_ID, TEMP, L, choose, kodi_setting, log, notify, status_text


PATIENCE = 4        # seconds of waiting before the user is told for whom


class Waiting:
    """Says once which sites are slow: one that often is can be switched off.
    A note, as skins hide Kodi's background progress bar while a video plays."""
    _told = False

    def __call__(self, names, seconds):
        if seconds >= PATIENCE and not self._told:
            self._told = True
            notify(L(30716) % " / ".join(PROVIDERS[name].label for name in names))


def make_service(cancelled):
    return Service(config.load(), config.cache(), log=log, cancelled=cancelled, waiting=Waiting())


def canceller():
    """Callable: whether to stop, because Kodi quits or the user has closed
    the subtitle window (Kodi lets the script run on then). Somebody else
    may call the add-on without that window, so it must have been open."""
    window, monitor = "Window.IsActive(subtitlesearch)", xbmc.Monitor()
    opened = xbmc.getCondVisibility(window)
    return lambda: monitor.abortRequested() or bool(opened and not xbmc.getCondVisibility(window))


# ---- search ----

def search(text=None):
    """Subtitles for the playing video, or for a title the user typed. That is a
    look-up apart, unless it names the playing item: then its works are to be
    chosen again. Only the dialog's corrections are remembered."""
    cancelled = canceller()
    service = make_service(cancelled)
    playing = media.current()
    item = playing and media_key(playing)
    wanted = playing and service.recall(item, playing)
    if text:
        typed = media.from_text(text, wanted)
        if wanted and matching.means(typed, wanted):
            service.cache.forget_works(item)
        else:
            item = media_key(typed)
        wanted = typed
    if not wanted:
        return []
    if any(PROVIDERS[name].capabilities.file_hash for name in service.config.enabled):
        wanted = media.with_hash(wanted)
    while True:
        if wanted.title:
            report = service.search(wanted, item, choose_work)
            if cancelled():
                return []
            report_failures(report)
            # when no site answered, the title is not what is wrong
            if report.subtitles or not report.answered:
                return report.subtitles
            found = [s for r in report.results for s in r.subtitles]
            if matching.rank_subtitles(wanted, found, {}, service.config.enabled):
                notify(L(30715))    # there are some, but the user's filters hide them
                return []
        if not xbmcgui.Dialog().yesno(L(30720), L(30702)):
            return []
        wanted = media.correct(wanted)
        if not wanted:
            return []
        service.correct(item, wanted)


def choose_work(works):
    return choose(L(30700), [
        w.title + (f" ({w.year})" if w.year and str(w.year) not in w.title else "")
        + f"  [{PROVIDERS[w.provider].label}]" for w in works])


def report_failures(report):
    """One passing note about providers that failed; the others' results stay."""
    failed = [f"{PROVIDERS[r.provider].label}: {status_text(r.status)}" for r in report.results
              if r.status not in (OK, NO_RESULTS, UNDECIDED, NOT_CONFIGURED)]
    if failed:
        notify("  ".join(failed))


def list_subtitles(handle, subtitles):
    for sub in subtitles:
        english = sub.langs == ["eng"] and not sub.bilingual
        item = xbmcgui.ListItem(label="English" if english else "Chinese",
                                label2=f"[{PROVIDERS[sub.provider].label}]{build_label(sub)}")
        item.setArt({"icon": str(max(0, min(5, round(sub.match_score / 20)))),
                     "thumb": "en" if english else "zh"})
        item.setProperty("sync", "true" if sub.hash_match else "false")
        item.setProperty("hearing_imp", "true" if sub.hearing_impaired else "false")
        url = f"plugin://{ADDON_ID}/?" + urllib.parse.urlencode({
            "action": "download", "provider": sub.provider, "ref": sub.download_ref,
            "title": sub.title, "page": sub.page_url,
            "season": "" if sub.season is None else sub.season})
        xbmcplugin.addDirectoryItem(handle=handle, url=url, listitem=item, isFolder=False)
    # Last, and not alone when Kodi downloads the first row by itself
    if media.playing_path() and (subtitles or not kodi_setting("subtitles.downloadfirst")):
        # Kodi takes the label for the language and puts it into the saved file's name
        item = xbmcgui.ListItem(label="Chinese", label2=L(30748))
        item.setArt({"thumb": "zh"})
        xbmcplugin.addDirectoryItem(handle=handle, url=f"plugin://{ADDON_ID}/?action=upload",
                                    listitem=item, isFolder=False)


# ---- download ----

def packed_files(path):
    """Yield (name, readable stream) of every file in a rar or 7z archive,
    names with their folders, read through Kodi's vfs add-ons. Those of no use
    get an empty stream: vfs.rar unpacks a file whole when it is opened."""
    protocol = "rar" if path.lower().endswith(".rar") else "archive"
    root = f"{protocol}://{urllib.parse.quote_plus(path)}"
    folders = [""]
    for folder in folders:      # grows on the way
        # without the slash at the end, vfs.libarchive puts the folder before each name
        dirs, files = xbmcvfs.listdir(f"{root}/{folder}")
        # a name nobody could decode segfaults Kodi when handed back to it
        folders += [f"{folder}{d}/" for d in dirs if archive.safe_name(folder + d)]
        for name in filter(archive.safe_name, (folder + f for f in files)):
            if name.lower().endswith(archive.USEFUL_EXTS):
                with xbmcvfs.File(f"{root}/{name}") as file:
                    # Kodi sets aside as much memory as it is asked for; a size of 0
                    # may only mean that the archive add-on does not know it
                    size = file.size()
                    yield name, SimpleNamespace(
                        read=lambda limit: file.readBytes(min(limit, size or limit)))
            else:
                yield name, io.BytesIO()


def download(params):
    """Path of the subtitle to load, "" when there is none."""
    shutil.rmtree(TEMP, ignore_errors=True)     # what earlier downloads left
    os.makedirs(TEMP, exist_ok=True)
    video = media.playing_path()
    result = from_phone() if params.get("action") == "upload" else fetch(params)
    if not result:
        return ""
    # Kodi saves the subtitle for what plays now, which may be the next episode
    # after a slow download or a long look at a dialog
    season = int(params["season"]) if params.get("season") else None
    path = pick_file(result, season) if media.playing_path() == video else ""
    if media.playing_path() != video:
        notify(L(30710))
        return ""
    return path


def fetch(params):
    """DownloadResult of a site's subtitle, over a phone where the site wants a
    person; None without a usable file, which the user has been told."""
    cancelled = canceller()
    label = PROVIDERS[params["provider"]].label
    result = make_service(cancelled).download(params["provider"], params["ref"], TEMP,
                                              packed_files)
    if cancelled():
        return None
    if result.status == OK:
        return result
    page_url = result.page_url or params.get("page", "")
    # Not when an archive could be read and holds no subtitle (entries): it is the
    # same from a phone. One that is damaged here may arrive whole there.
    if page_url and not result.entries and result.status in (
            CHALLENGE_REQUIRED, RATE_LIMITED, AUTH_FAILED, DOWNLOAD_UNAVAILABLE, PARSE_ERROR,
            INVALID_FILE):
        if xbmcgui.Dialog().yesno(L(30740), L(30707) % (label, explain(result))):
            return from_phone(params.get("title", ""), page_url)
    elif result.entries:
        notify(L(30703) % ", ".join(result.entries[:5]))
    else:
        notify(f"{label}: {explain(result)}")
    return None


def explain(result):
    """What to show of a failed DownloadResult; the reason goes to the log."""
    log(f"download: {result.status} {result.reason}")
    return status_text(result.status)


def from_phone(title="", page_url=""):
    """DownloadResult of a file the user sends from a phone, None without one: the
    subtitle `title` of a site's page, or without these any the user has."""
    address = lan_address()
    if not address:
        notify(L(30708))
        return None
    playing = media.current()
    details = [title] if title else []
    if playing and playing.episode is not None:
        season = "" if playing.season is None else f"S{playing.season:02d}"
        details.insert(0, f"{season}E{playing.episode:02d}")
    session = HandoffSession(address, playing.title if playing else title, details, page_url)
    strings = {key: L(30740 + n) for n, key in enumerate(
        ("heading", "scan", "network", "waiting", "receiving", "checking", "remaining", "cancel"))}
    if not page_url:
        strings["heading"] = L(30748)
    received = []

    def check(file):
        result = archive.unpack(file, TEMP, packed_files)
        if result.status != OK:
            return explain(result)
        received.append(result)
        return ""

    try:
        status = handoff_dialog.receive(session, check, strings, TEMP)
    except OSError as e:
        log(f"phone download: {type(e).__name__}", xbmc.LOGWARNING)
        status = NETWORK_ERROR
    if status not in (OK, CANCELLED):
        notify(f"{strings['heading']}: {status_text(status)}")
    return received[0] if received else None


def pick_file(result, filed=None):
    """Path of the file to load, "" when the user wants none. Along with one
    that fits, a pack's other episodes are saved. `filed` is the season under
    which the site lists the download."""
    video = media.playing_path()
    paths = dict(zip(result.files, result.paths))
    fitting, others = match(result.files, video, filed)
    duration = playing_time()

    @lru_cache(maxsize=None)
    def doubt(name):
        """What speaks against a file, "" when nothing does."""
        # a lone file is only left out when its name contradicts the video
        elsewhere = name in others or not fitting and len(paths) == 1
        reasons = [L(30714)] if elsewhere else []
        last = archive.misfit(paths[name], duration)
        if last is not None:
            reasons.append(L(30713) % tuple(timedelta(seconds=int(t)) for t in (last, duration)))
        return " / ".join(reasons)

    if len(fitting) == 1 and not doubt(fitting[0]):
        picked = fitting[0]
    elif len(paths) == 1:
        picked = result.files[0]
        if not xbmcgui.Dialog().yesno(L(30711), L(30712) % doubt(picked)):
            return ""
    else:
        # variants of one version, or a pack in which nothing fits for certain
        names = sorted(fitting if len(fitting) > 1 else result.files, key=lambda n: doubt(n) != "")
        index = choose(L(30701), [(f"[{doubt(name)}] " if doubt(name) else "") + shown
                                  for name, shown in zip(names, archive.shorten_names(names))])
        if index is None:
            return ""
        picked = names[index]
    if others and picked in fitting and config.flag("pack_distribute"):
        save_others({others[name]: paths[name] for name in
                     fanout_names(others, picked, preferred=preferred_languages())},
                    fanout_folder(os.path.dirname(video)))
    return paths[picked]


def playing_time():
    """Length of the video in seconds, 0 when it is unknown."""
    try:
        return xbmc.Player().getTotalTime()
    except RuntimeError:        # nothing plays any more
        return 0


def preferred_languages():
    return tuple(config.languages()) or LANGS


def fanout_folder(video_folder):
    """Where the other episodes' copies go, mirroring the player's subtitle
    storage mode: the custom subtitle folder when chosen (usually because the
    video folder is read-only), else next to the video. Both places are
    scanned for external subtitles at playback."""
    custom = kodi_setting("subtitles.storagemode") == 1
    return xbmcvfs.translatePath("special://subtitles") if custom else video_folder


def match(files, path, filed=None):
    """(files for the video at `path`, best first; {file: video name} of those
    for the other videos in its folder). Files that cannot be placed with
    certainty are in neither."""
    video_folder, stem = os.path.dirname(path), os.path.splitext(media.file_name(path))[0]
    if not stem:    # nothing plays any more, so no name contradicts it
        return files, {}
    siblings = []
    if path.split("://")[0] not in media.STREAMS:
        siblings = [os.path.splitext(f)[0] for f in file_names(video_folder)
                    if f.lower().endswith(VIDEO_EXTS)]
    playing = media.current() or MediaContext()
    mapping = rename_map(files, stem, siblings, playing.season, playing.episode, filed)
    fitting = playback_candidates(mapping, stem, preferred=preferred_languages())
    return fitting, {name: target for name, target in mapping.items() if name not in fitting}


def file_names(folder):
    """Names of a folder's files, decoded like that of the playing video."""
    return [media.file_name(f"{folder}/{name}") for name in xbmcvfs.listdir(folder)[1]]


def save_others(sources, folder):
    """Copy {target stem: source} into the folder, falling back to Kodi's
    subtitle folder when it is not writable. Files that are already there
    are left alone."""
    targets = {stem + os.path.splitext(source)[1].lower(): source
               for stem, source in sources.items()}
    fallback = xbmcvfs.translatePath("special://subtitles")
    for place in dict.fromkeys(f for f in (folder, fallback) if f):
        encode = urllib.parse.quote if place.split("://")[0] in media.WEBDAV else str
        address = {name: place.rstrip("/\\") + "/" + encode(name) for name in targets}
        # asked again one by one, since a listing that fails looks empty
        allowed = [name for name in writable(list(targets), file_names(place))
                   if not xbmcvfs.exists(address[name])]
        if len(allowed) < len(targets):
            notify(L(30709) % (len(targets) - len(allowed)))
        if all(copy(targets[name], address[name]) for name in allowed):
            return


def copy(source, target):
    """Copy one subtitle; a VobSub .sub takes its .idx along."""
    if not xbmcvfs.copy(source, target):
        log("saving a pack's subtitle failed", xbmc.LOGWARNING)
        return False
    index = os.path.splitext(source)[0] + ".idx"
    if source.lower().endswith(".sub") and xbmcvfs.exists(index):
        xbmcvfs.copy(index, os.path.splitext(target)[0] + ".idx")
    return True


# ---- entry ----

def run():
    handle = int(sys.argv[1])
    params = dict(urllib.parse.parse_qsl(sys.argv[2].lstrip("?"), keep_blank_values=True))
    config.migrate()
    action = params.get("action")
    try:
        if action in ("search", "manualsearch"):
            list_subtitles(handle, search(params.get("searchstring")))
        elif action in ("download", "upload"):
            path = download(params)
            if path:
                xbmcplugin.addDirectoryItem(handle=handle, url=path, isFolder=False,
                                            listitem=xbmcgui.ListItem(label=path))
    finally:
        xbmcplugin.endOfDirectory(handle)
