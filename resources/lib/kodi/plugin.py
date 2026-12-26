# -*- coding: utf-8 -*-
"""The subtitle window's side: list search results, hand over a download.

Kodi fetches one complete listing per search (CGUIDialogSubtitles runs a
CSubtitlesJob and assigns its finished items), so results cannot appear one
provider at a time: they are returned together, grouped by provider.
"""
import os
import shutil
import sys
import tempfile
import urllib.parse
from datetime import timedelta

import xbmc
import xbmcgui
import xbmcplugin
import xbmcvfs

from core import archive
from core.autosave import fanout_names, playback_candidates, rename_map, writable
from core.cache import media_key
from core.handoff import HandoffSession, lan_address
from core.matcher import VIDEO_EXTS
from core.models import (AUTH_FAILED, CANCELLED, CHALLENGE_REQUIRED, DISABLED,
                         DOWNLOAD_UNAVAILABLE, INVALID_FILE, LANGS, NETWORK_ERROR, NO_RESULTS,
                         NOT_CONFIGURED, OK, RATE_LIMITED, UNDECIDED, build_label)
from core.providers.registry import PROVIDERS
from core.service import Service

from . import config, handoff_dialog, media
from .common import ADDON_ID, TEMP, L, choose, jsonrpc, log, notify, status_text


def make_service(cancelled):
    return Service(config.load(), config.cache(), log=log, cancelled=cancelled)


def canceller():
    """Callable: whether to stop, because Kodi quits or the user has closed
    the subtitle window (Kodi lets the script run on then). Somebody else
    may call the add-on without that window, so it must have been open."""
    window, monitor = "Window.IsActive(subtitlesearch)", xbmc.Monitor()
    opened = xbmc.getCondVisibility(window)
    return lambda: monitor.abortRequested() or bool(opened and not xbmc.getCondVisibility(window))


# ---- search ----

def search(text=None):
    """Subtitles for the playing video, or for a title the user typed. What the
    user says is remembered for the playing item, whatever title it is about."""
    playing = media.current()
    wanted = media.from_text(text, playing) if text else playing
    if not wanted:
        return []
    cancelled = canceller()
    service = make_service(cancelled)
    item = media_key(playing or wanted)
    if text:
        service.correct(item, wanted)
    else:
        wanted = service.recall(item, wanted)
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
              if r.status not in (OK, NO_RESULTS, UNDECIDED, DISABLED, NOT_CONFIGURED,
                                  CANCELLED)]
    if failed:
        notify("  ".join(failed))


def list_subtitles(handle, subtitles):
    for sub in subtitles:
        english = sub.langs == ["eng"]
        item = xbmcgui.ListItem(label="English" if english else "Chinese",
                                label2=f"[{PROVIDERS[sub.provider].label}]{build_label(sub)}")
        item.setArt({"icon": str(max(0, min(5, round(sub.match_score / 20)))),
                     "thumb": "en" if english else "zh"})
        item.setProperty("sync", "true" if sub.hash_match else "false")
        item.setProperty("hearing_imp", "true" if sub.hearing_impaired else "false")
        url = f"plugin://{ADDON_ID}/?" + urllib.parse.urlencode({
            "action": "download", "provider": sub.provider, "ref": sub.download_ref,
            "title": sub.title, "page": sub.page_url})
        xbmcplugin.addDirectoryItem(handle=handle, url=url, listitem=item, isFolder=False)


# ---- download ----

def new_folder():
    """An empty folder whose name was never used before. Until it quits, Kodi
    remembers by path what a folder and, in vfs.rar, an archive held, and
    would hand out the previous download's files."""
    return tempfile.mkdtemp(dir=TEMP)


def extract_archive(path):
    """(name, path) of every file in a rar or 7z archive, names with their
    folders, read through Kodi's vfs add-ons. What may be a subtitle is
    copied out, so that core can check it like the content of a zip; the
    rest keeps its vfs address and is only ever listed.

    The packed sizes are not known beforehand (vfs.libarchive has no Stat),
    so copying stops one byte past core's limits, which then refuses it."""
    protocol = "rar" if path.lower().endswith(".rar") else "archive"
    root = f"{protocol}://{urllib.parse.quote_plus(path)}"

    def walk(folder):
        dirs, files = xbmcvfs.listdir(f"{root}/{folder}".rstrip("/"))
        yield from ((folder + f, f"{root}/{folder}{f}") for f in files)
        for d in dirs:
            if archive.safe_name(folder + d):
                yield from walk(f"{folder}{d}/")

    left = archive.MAX_TOTAL_BYTES + 1

    def fetch(number, name, url):
        nonlocal left
        # a name nobody could decode segfaults Kodi when handed back to it
        if number >= archive.MAX_ENTRIES or not archive.safe_name(name) \
                or not name.lower().endswith(archive.SUBTITLE_EXTS + (".idx",)):
            return name, url
        target = os.path.join(folder, str(number))
        room = min(left, archive.MAX_FILE_BYTES + 1)
        with xbmcvfs.File(url) as source, open(target, "wb") as out:
            while room:
                data = source.readBytes(min(room, 1 << 20))
                if not data:
                    break
                out.write(data)
                room -= len(data)
                left -= len(data)
        return name, target

    folder = path + "_files"
    os.makedirs(folder)
    try:
        return [fetch(n, *entry) for n, entry in enumerate(walk(""))]
    except Exception as e:
        log(f"vfs listing failed: {type(e).__name__}", xbmc.LOGWARNING)
        return []


def download(params):
    """Path of the subtitle to load, "" when there is none."""
    shutil.rmtree(TEMP, ignore_errors=True)     # what earlier downloads left
    os.makedirs(TEMP, exist_ok=True)
    video, cancelled = media.playing_path(), canceller()
    label = PROVIDERS[params["provider"]].label
    result = make_service(cancelled).download(params["provider"], params["ref"], new_folder(),
                                              extract_archive)
    if cancelled():
        return ""
    page_url = result.page_url or params.get("page", "")
    if page_url and config.flag("phone_download") and result.status in (
            CHALLENGE_REQUIRED, RATE_LIMITED, AUTH_FAILED, DOWNLOAD_UNAVAILABLE):
        reason = status_text(result.status, result.reason)
        if not xbmcgui.Dialog().yesno(L(30210), L(30707) % (label, reason)):
            return ""
        result = from_phone(params.get("title", ""), page_url)
        if not result:
            return ""
    if result.status != OK:
        if result.status == INVALID_FILE and result.entries:
            notify(L(30703) % ", ".join(result.entries[:5]))
        else:
            notify(f"{label}: {status_text(result.status, result.reason)}")
        return ""
    # Kodi saves the subtitle for what plays now, which may be the next episode
    # after a slow download or a long look at a dialog
    path = pick_file(result) if media.playing_path() == video else ""
    if media.playing_path() != video:
        notify(L(30710))
        return ""
    return path


def from_phone(title, page_url):
    """DownloadResult of a file the user fetches on a phone, None without one."""
    address = lan_address()
    if not address:
        notify(L(30708))
        return None
    playing = media.current()
    details = [title]
    if playing and playing.episode is not None:
        details.insert(0, f"S{playing.season or 0:02d}E{playing.episode:02d}")
    session = HandoffSession(address, playing.title if playing else title, details, page_url)
    strings = {key: L(30740 + n) for n, key in enumerate(
        ("heading", "scan", "network", "waiting", "receiving", "checking", "remaining", "cancel"))}
    received = []

    def check(file):
        result = archive.unpack(file, new_folder(), extract_archive)
        if result.status != OK:
            return status_text(result.status, result.reason)
        received.append(result)
        return ""

    try:
        status = handoff_dialog.receive(session, check, strings, TEMP)
    except OSError as e:
        log(f"phone download: {type(e).__name__}", xbmc.LOGWARNING)
        status = NETWORK_ERROR
    if status not in (OK, CANCELLED):
        notify(status_text(status))
    return received[0] if received else None


def pick_file(result):
    """The file to load now; a pack's other episodes are saved on the way."""
    paths = dict(zip(result.files, result.paths))
    picked, others = match(result.files)
    if picked is None and len(result.files) == 1:
        picked = result.files[0]
    if picked is None:
        # nothing maps to the playing video with certainty: the user picks,
        # and cancelling loads nothing rather than another episode
        index = choose(L(30701), shown_names(result.files))
        if index is None:
            return ""
        picked = result.files[index]
    if not length_accepted(paths[picked]):
        return ""
    if others:
        save_others({stem: paths[name] for name, stem in others.items()},
                    fanout_folder(os.path.dirname(media.playing_path())))
    return paths[picked]


def length_accepted(path):
    """Whether to load a subtitle whose times do not fit the length of the
    video, a sign of another cut, another film or half a file."""
    try:
        duration = xbmc.Player().getTotalTime()
    except RuntimeError:        # nothing plays any more
        return True
    last = archive.misfit(path, duration)
    if last is None:
        return True
    clock = [str(timedelta(seconds=int(t))) for t in (last, duration)]
    return xbmcgui.Dialog().yesno(L(30711), L(30712) % tuple(clock))


def shown_names(names):
    return archive.shorten_names(names) if config.flag("short_names") else names


def fanout_folder(video_folder):
    """Where the other episodes' copies go, mirroring the player's subtitle
    storage mode: the custom subtitle folder when chosen (usually because the
    video folder is read-only), else next to the video. Both places are
    scanned for external subtitles at playback."""
    mode = jsonrpc("Settings.GetSettingValue",
                   {"setting": "subtitles.storagemode"}).get("value")
    return xbmcvfs.translatePath("special://subtitles") if mode == 1 else video_folder


def match(files):
    """(the file that fits the playing video, {file: video name} of a pack's
    files for other episodes); (None, {}) when no confident pick exists.

    The first one is not copied by us: Kodi stores it under the
    player's own subtitle settings. When several variants fit the video
    (简/繁/双语 twins) the user chooses one, and the same variant goes to the
    other episodes.
    """
    path = media.playing_path()
    video_folder, stem = os.path.dirname(path), os.path.splitext(media.file_name(path))[0]
    if not stem:
        return None, {}
    siblings = []
    if path.split("://")[0] not in media.STREAMS:
        siblings = [os.path.splitext(f)[0] for f in file_names(video_folder)
                    if f.lower().endswith(VIDEO_EXTS)]
    playing = media.current()
    mapping = rename_map(files, stem, siblings, season=playing and playing.season)
    preferred = tuple(config.languages()) or LANGS
    fitting = playback_candidates(mapping, stem, preferred=preferred)
    if not fitting:
        return None, {}
    picked = fitting[0]
    if len(fitting) > 1:
        index = choose(L(30701), shown_names(fitting))
        picked = fitting[index or 0]    # cancelling keeps the best-ranked one
    if not config.flag("pack_distribute"):
        return picked, {}
    return picked, {name: mapping[name] for name in
                    fanout_names(mapping, picked, video_stem=stem, preferred=preferred)}


def file_names(folder):
    """Names of a folder's files, decoded like that of the playing video."""
    return [media.file_name(f"{folder}/{name}") for name in xbmcvfs.listdir(folder)[1]]


def save_others(sources, folder):
    """Copy {target stem: source} into the folder, falling back to Kodi's
    subtitle folder when it is not writable, and leaving files that are
    already there alone unless the user allows overwriting."""
    targets = {stem + os.path.splitext(source)[1].lower(): source
               for stem, source in sources.items()}
    fallback = xbmcvfs.translatePath("special://subtitles")
    for place in dict.fromkeys(f for f in (folder, fallback) if f):
        encode = urllib.parse.quote if place.split("://")[0] in media.WEBDAV else str
        address = {name: place.rstrip("/\\") + "/" + encode(name) for name in targets}
        allowed = list(targets)
        if not config.flag("overwrite_subtitles"):
            # asked again one by one, since a listing that fails looks empty
            allowed = [name for name in writable(allowed, file_names(place))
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
        elif action == "download":
            path = download(params)
            if path:
                xbmcplugin.addDirectoryItem(handle=handle, url=path, isFolder=False,
                                            listitem=xbmcgui.ListItem(label=path))
    finally:
        xbmcplugin.endOfDirectory(handle)
