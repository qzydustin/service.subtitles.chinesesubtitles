# -*- coding: utf-8 -*-
"""The Kodi layer: metadata, settings, listing, saving packs (needs Kodistubs)."""
import dataclasses
import io
import json
import os
import re
import xml.etree.ElementTree as ET

import pytest

pytest.importorskip("xbmc")  # Kodistubs provides the xbmc modules

import xbmc
import xbmcvfs

from core import archive
from core.cache import Cache
from core.http import NO_PROXY
from core.models import (CHALLENGE_REQUIRED, INVALID_FILE, MOVIE, OK, TV, DownloadedFile,
                         DownloadResult, MediaContext, ProviderResult, SubtitleCandidate,
                         WorkCandidate)
from core.service import SearchReport
from kodi import actions, common, config, media, plugin

RESOURCES = os.path.join(os.path.dirname(__file__), "..", "resources")


class Settings(dict):
    """Stands in for xbmcaddon.Addon with the defaults of settings.xml."""
    def __init__(self, **values):
        tree = ET.parse(os.path.join(RESOURCES, "settings.xml"))
        super().__init__({s.get("id"): s.findtext("default") or "" for s in tree.iter("setting")})
        self.update(values)

    def getSetting(self, key):
        return self.get(key, "")

    setSetting = dict.__setitem__


class Tag:
    def __init__(self, title="", tvshow="", season=-1, episode=-1, year=0, original="", ids=()):
        self.values = dict(Title=title, TVShowTitle=tvshow, Season=season, Episode=episode,
                           Year=year, OriginalTitle=original)
        self.ids = dict(ids)

    def __getattr__(self, name):
        return lambda: self.values[name[3:]]

    def getUniqueID(self, key):
        return self.ids.get(key, "")


@pytest.fixture
def settings(monkeypatch):
    s = Settings()
    monkeypatch.setattr(config, "ADDON", s)
    return s


@pytest.fixture
def play(monkeypatch):
    def start(path, tag=None, show=None):
        class Player:
            def getPlayingFile(self):
                if not path:
                    raise RuntimeError("nothing plays")
                return path

            def getVideoInfoTag(self):
                return tag or Tag()

            def getTotalTime(self):
                return 6000.0

        monkeypatch.setattr(xbmc, "Player", Player)
        monkeypatch.setattr(media, "_show_details", lambda: show or {})
        return media.current()
    return start


# ---- metadata ----

def test_library_movie(play):
    m = play("/m/x.mkv", Tag("盗梦空间", original="Inception", year=2010, ids={"imdb": "tt1375666"}))
    assert (m.media_type, m.titles, m.year) == (MOVIE, ["盗梦空间", "Inception"], 2010)
    assert [(i.value, i.scope) for i in m.external_ids] == [("tt1375666", "movie")]


def test_library_episode_keeps_episode_and_series_ids_apart(play):
    m = play("/tv/bb.s04e13.mkv", Tag("Face Off", "绝命毒师", 4, 13, 2011, ids={"imdb": "tt1683088"}),
             {"originaltitle": "Breaking Bad", "year": 2008, "uniqueid": {"imdb": "tt0903747"}})
    assert (m.media_type, m.titles, m.year, m.season, m.episode) == \
        (TV, ["绝命毒师", "Breaking Bad"], 2008, 4, 13)
    assert [(i.value, i.scope, i.season) for i in m.external_ids] == \
        [("tt1683088", "episode", 4), ("tt0903747", "series", None)]


def test_the_id_of_an_episode_outside_the_library_is_not_trusted(play):
    """An add-on may have put the series' id on the episode."""
    m = play("/tv/x.mkv", Tag("Face Off", "绝命毒师", 4, 13, 2011, ids={"imdb": "tt0903747"}))
    assert [(i.value, i.scope) for i in m.external_ids] == [("tt0903747", "unknown")]


def test_absolute_number_from_the_file_name(play):
    tag = Tag("x", "Show", 2, 3)
    assert play("/tv/[G] Show - 28 [1080p].mkv", tag).absolute_episode == 28
    assert play("/tv/[G] Show - 03 [1080p].mkv", tag).absolute_episode is None


def test_specials_are_season_zero(play):
    m = play("/tv/x.mkv", Tag("x", "神秘博士", 0, 3))
    assert (m.season, m.episode) == (0, 3)


@pytest.mark.parametrize("path, title, year, season, episode", [
    ("/m/Show.Name.S02E05.720p.x264-GRP.mkv", "Show Name", None, 2, 5),
    ("/media/TV/电锯人 第一季/bd26e8f2b1ee9c.mkv", "电锯人", None, 1, None),
    ("/media/TV/动物的秘密生活.2024.S01/1234567890abcdef.WEB-DL.DV.H265.DDP.5.1.strm",
     "动物的秘密生活", 2024, 1, None),
    ("/Downloads/bd26e8f2b1ee9c.mkv", "bd26e8f2b1ee9c", None, None, None),
    ("/m/1917.2019.1080p.mkv", "1917", 2019, None, None),
])
def test_unscraped_files(play, path, title, year, season, episode):
    for tag in (Tag(), Tag(os.path.splitext(os.path.basename(path))[0])):  # Kodi may echo the name
        m = play(path, tag)
        assert (m.title, m.year, m.season, m.episode) == (title, year, season, episode)


def test_nothing_plays(play):
    assert play("") is None


def test_stream_urls_and_stacks(play):
    play("https://host/dav/%E7%89%87.2020.mkv?token=secret")
    assert media.file_name(media.playing_path()) == "片.2020.mkv"
    # a folder name is encoded too, and rescues a meaningless file name
    m = play("https://h/%E7%94%B5%E9%94%AF%E4%BA%BA%20%E7%AC%AC%E4%B8%80%E5%AD%A3/"
             "bd26e8f2b1ee9c.mkv")
    assert (m.title, m.season) == ("电锯人", 1)
    play("stack:///m/a.cd1.avi , /m/a.cd2.avi")
    assert media.playing_path() == "/m/a.cd1.avi"


@pytest.mark.parametrize("title", [
    "", "狂飙.S01E05.2023.mkv", "狂飙.S01E05.2023", "%E7%8B%82%E9%A3%99.S01E05.2023.mkv"])
@pytest.mark.parametrize("options", ["", "|User-Agent=a/b"])
def test_webdav_names_are_decoded(play, title, options):
    m = play("davs://nas/tv/%E7%8B%82%E9%A3%99.S01E05.2023.mkv" + options, Tag(title))
    assert (m.media_type, m.title, m.season, m.episode) == (TV, "狂飙", 1, 5)
    assert m.video_filename == "狂飙.S01E05.2023.mkv"


def test_a_percent_sign_in_a_plain_path_stays():
    assert media.file_name("smb://nas/100%25.mkv") == "100%25.mkv"


def test_playback_ending_halfway(monkeypatch, play):
    play("/m/x.mkv")

    def ended(self):
        raise RuntimeError("Kodi is not playing any media file")

    monkeypatch.setattr(xbmc.Player, "getVideoInfoTag", ended)
    assert media.current() is None


def test_number_pad(monkeypatch):
    """Back keeps the number, 0 clears it, except that season 0 are the specials."""
    typed = {"30728": "", "30729": "", "30727": "0", "30730": "7"}
    picks = iter([3, 4, 5, 6, 0])
    monkeypatch.setattr(media, "L", lambda n: "%s" if n == 30731 else str(n))
    monkeypatch.setattr(media, "choose", lambda *a: next(picks))
    monkeypatch.setattr(media.xbmcgui.Dialog, "input",
                        lambda self, heading, *a, **k: typed[heading.split(":")[0]])
    playing = MediaContext(TV, "Show", year=2008, season=4, episode=13)
    m = media.correct(playing)
    assert (m.year, m.season, m.episode, m.absolute_episode) == (None, 4, 13, 7)
    picks, typed["30728"] = iter([4, 0]), "0"
    assert media.correct(playing).season == 0


def test_typed_title_keeps_the_playing_episode():
    playing = MediaContext(TV, "Wrong", "Falsch", year=2001, season=4, episode=13)
    m = media.from_text("Breaking Bad", playing)
    assert (m.titles, m.season, m.episode, m.year) == (["Breaking Bad"], 4, 13, None)
    m = media.from_text("Breaking Bad S02E05", playing)
    assert (m.title, m.season, m.episode) == ("Breaking Bad", 2, 5)
    assert media.from_text("Interstellar 2014", None).year == 2014


# ---- settings ----

def test_defaults(settings):
    c = config.load()
    assert c.enabled == ["zimuku", "assrt", "subhd", "opensubtitles"]
    assert c.prefs["langs"] == ["chs", "cht", "yue", "eng"] and not c.prefs["bilingual_only"]
    assert c.prefs["origins"] == ["official", "reprint", "original"]
    assert (c.search_time, c.providers["zimuku"]["timeout"]) == (25, 10)


def test_proxy_modes_leave_the_environment_alone(settings, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://kodi:1")
    before = dict(os.environ)
    settings["proxy_url"] = "http://u:p@h:1"
    for mode, expected in (("0", ""), ("1", NO_PROXY), ("2", "http://u:p@h:1")):
        settings["proxy_mode"] = mode
        assert config.load().proxy == expected
    assert dict(os.environ) == before


def test_order_survives_duplicates(settings):
    settings.update(provider_order_1="subhd", provider_order_2="subhd", zimuku_enabled="false")
    assert config.provider_order() == ["subhd", "opensubtitles", "zimuku", "assrt"]
    assert config.load().enabled == ["subhd", "opensubtitles", "assrt"]


def test_migration_runs_once(settings):
    settings.update(proxy_server="http://u:p@h:1", filter_lang_chs="false", assrt_token="new")
    config.migrate()
    assert settings["proxy_server"] == settings["filter_lang_chs"] == ""
    assert (settings["settings_version"], settings["assrt_token"]) == ("2", "new")
    settings["proxy_server"] = "kept"
    config.migrate()
    assert settings["proxy_server"] == "kept"


def test_versions_agree():
    from core.providers.opensubtitles import VERSION
    root = ET.parse(os.path.join(RESOURCES, "..", "addon.xml")).getroot()
    assert root.get("version") == VERSION


def test_v2_reuses_no_v1_setting():
    assert not set(config.V1_SETTINGS) & set(Settings())


def test_every_string_exists():
    used = {int(n) for n in re.findall(r"\b30\d{3}\b", open(
        os.path.join(RESOURCES, "settings.xml"), encoding="utf-8").read())}
    lib = os.path.join(RESOURCES, "lib", "kodi")
    for name in os.listdir(lib):
        if name.endswith(".py"):
            text = open(os.path.join(lib, name), encoding="utf-8").read()
            used |= {int(n) for n in re.findall(r"\b30\d{3}\b", text)}
    for lang in ("en_GB", "zh_CN"):
        po = open(os.path.join(RESOURCES, "language", f"resource.language.{lang}", "strings.po"),
                  encoding="utf-8").read()
        defined = {int(n) for n in re.findall(r'msgctxt "#(\d+)"', po)}
        assert not used - defined, lang
    from core import models
    statuses = {v for k, v in vars(models).items() if k.isupper() and isinstance(v, str)
                and not k.startswith("SCOPE_")} - {MOVIE, TV}
    statuses.remove(models.UNDECIDED)       # the question, not a note, tells the user
    assert statuses == set(common.STATUS_STRINGS)
    assert set(actions.STAGES) >= {"search", "detail", "auth", "download"}


# ---- the listing ----

def test_listing(monkeypatch):
    rows = []
    monkeypatch.setattr(plugin.xbmcplugin, "addDirectoryItem", lambda **k: rows.append(k["url"]))
    plugin.list_subtitles(1, [SubtitleCandidate("subhd", "abc", "a&b 片.srt", "abc",
                                                "https://subhd.tv/a/abc", ["chs"])])
    query = dict(plugin.urllib.parse.parse_qsl(rows[0].split("?", 1)[1]))
    assert query == {"action": "download", "provider": "subhd", "ref": "abc",
                     "title": "a&b 片.srt", "page": "https://subhd.tv/a/abc"}


class Dialogs:
    """Answers dialogs from a script and records what was shown."""
    def __init__(self, monkeypatch, yes=False, pick=0):
        self.notes, self.lists = [], []
        monkeypatch.setattr(plugin, "notify", self.notes.append)
        monkeypatch.setattr(plugin, "choose", lambda title, rows: self.lists.append(rows) or pick)
        monkeypatch.setattr(plugin.xbmcgui.Dialog, "yesno", lambda *a: yes)
        monkeypatch.setattr(plugin, "status_text", lambda status, reason="": f"{status}|{reason}")
        monkeypatch.setattr(plugin, "L", lambda n: {30703: "only %s", 30709: "kept %d",
                                                    30707: "%s %s"}.get(n, str(n)))


def test_failed_providers_are_mentioned_and_missing_keys_are_not(monkeypatch):
    d = Dialogs(monkeypatch)
    plugin.report_failures(SearchReport([], [
        ProviderResult("zimuku", "timeout"), ProviderResult("assrt", "not_configured"),
        ProviderResult("subhd", "undecided"), ProviderResult("opensubtitles", "no_results")]))
    assert d.notes == ["Zimuku: timeout|"]


# ---- search ----

@pytest.fixture
def searches(monkeypatch, play, settings, tmp_path):
    """Searches by a Service with a real cache, whose reports are scripted:
    a list of statuses, "ok" with one subtitle. Records what was searched."""
    asked = []

    def start(*reports):
        waiting = list(reports)

        def search(self, wanted, item, choose):
            asked.append((wanted, item))
            statuses = waiting.pop(0)
            return SearchReport([SubtitleCandidate("subhd", "1", "x")] * ("ok" in statuses),
                                [ProviderResult("subhd", s) for s in statuses])

        monkeypatch.setattr(plugin.Service, "search", search)
        monkeypatch.setattr(config, "cache", lambda: Cache(str(tmp_path / "cache.db")))
        monkeypatch.setattr(xbmc.Monitor, "abortRequested", lambda self: False)
        monkeypatch.setattr(xbmc, "getCondVisibility", lambda condition: False)
        monkeypatch.setattr(media, "with_hash", lambda m: dataclasses.replace(m, movie_hash="h"))
        return asked
    return start


def test_a_typed_title_is_remembered_for_the_playing_item(monkeypatch, searches, play):
    Dialogs(monkeypatch)
    asked = searches(["ok"], ["ok"])
    play("/tv/a.mkv", Tag("x", "Wrong", 1, 1))
    assert len(plugin.search("Breaking Bad S04E01")) == 1
    play("/tv/b.mkv", Tag("x", "Wrong", 1, 2))
    plugin.search()
    assert [(m.title, m.season, m.episode, m.movie_hash) for m, _ in asked] == [
        ("Breaking Bad", 4, 1, "h"), ("Breaking Bad", 4, 2, "h")]
    assert len({item for _, item in asked}) == 1 and "wrong" in asked[0][1]


def test_a_correction_in_the_dialog_is_searched_and_remembered(monkeypatch, searches, play):
    Dialogs(monkeypatch, yes=True)
    asked = searches(["no_results", "timeout"], ["ok"], ["ok"])
    play("/m/x.mkv", Tag("Wrong"))
    monkeypatch.setattr(media, "correct", lambda m: dataclasses.replace(m, title="Right"))
    assert len(plugin.search()) == 1
    plugin.search()
    assert [m.title for m, _ in asked] == ["Wrong", "Right", "Right"]


@pytest.mark.parametrize("statuses, asks", [
    (["timeout", "network_error", "not_configured"], False), ([], False),
    (["timeout", "no_results"], True), (["undecided"], True)])
def test_the_title_is_only_doubted_when_a_site_answered(monkeypatch, searches, play, statuses,
                                                        asks):
    Dialogs(monkeypatch)
    questions = []
    monkeypatch.setattr(plugin.xbmcgui.Dialog, "yesno", lambda *a: questions.append(a))
    searches(statuses)
    play("/m/x.mkv", Tag("Film"))
    assert plugin.search() == [] and bool(questions) == asks


def test_a_file_without_a_title_is_asked_about_and_not_searched(monkeypatch, searches, play):
    Dialogs(monkeypatch)
    asked = searches()
    monkeypatch.setattr(media, "current", lambda: MediaContext(video_filename="1.mkv"))
    assert plugin.search() == [] and not asked


def test_the_question_names_year_and_site(monkeypatch):
    d = Dialogs(monkeypatch)
    plugin.choose_work([WorkCandidate("zimuku", "1", "片 (2012)", year=2012),
                        WorkCandidate("subhd", "2", "片", year=1998)])
    assert d.lists == [["片 (2012)  [Zimuku]", "片 (1998)  [SubHD]"]]


# ---- download ----

@pytest.fixture
def folder(monkeypatch, tmp_path):
    """Real files behind xbmcvfs."""
    temp = tmp_path / "temp"
    monkeypatch.setattr(plugin, "TEMP", str(temp))
    monkeypatch.setattr(xbmcvfs, "delete", os.remove)
    monkeypatch.setattr(xbmcvfs, "exists", os.path.exists)
    monkeypatch.setattr(xbmcvfs, "translatePath", lambda p: str(tmp_path / "subs"))
    monkeypatch.setattr(xbmcvfs, "listdir", lambda p: (
        [], sorted(os.listdir(p)) if os.path.isdir(p) else []))

    def copy(a, b):
        try:
            with open(a, "rb") as x, open(b, "wb") as y:
                y.write(x.read())
            return True
        except OSError:
            return False
    monkeypatch.setattr(xbmcvfs, "copy", copy)
    monkeypatch.setattr(plugin, "jsonrpc", lambda *a: {"value": 0})
    monkeypatch.setattr(xbmc.Monitor, "abortRequested", lambda self: False)
    return tmp_path


PARAMS = {"provider": "subhd", "ref": "1", "title": "t", "page": "https://subhd.tv/a/1"}


def provide(monkeypatch, call):
    """call(folder) takes the place of a provider's download."""
    class Service:
        def download(self, name, ref, folder, backend):
            return call(folder)

    monkeypatch.setattr(plugin, "make_service", lambda cancelled: Service())


def pack(folder, *names):
    paths = []
    for n, name in enumerate(names):
        path = folder / f"{n}{os.path.splitext(name)[1]}"
        path.write_text(name)
        paths.append(str(path))
    return DownloadResult(files=list(names), paths=paths)


def test_every_download_unpacks_under_a_new_path(monkeypatch, folder, play, settings):
    """vfs.rar answers from memory for a path it has seen before."""
    Dialogs(monkeypatch)
    play("/m/Film.mkv")
    seen = []

    def call(target):
        assert os.listdir(plugin.TEMP) == [os.path.basename(target)]    # the last one is gone
        assert not os.listdir(target)
        seen.append(target)
        return pack(folder, "a.srt")

    provide(monkeypatch, call)
    assert plugin.download(PARAMS) and plugin.download(PARAMS)
    assert len(set(seen)) == 2


def test_every_file_from_the_phone_unpacks_under_a_new_path(monkeypatch, folder, play):
    play("/m/Film.mkv")
    os.makedirs(plugin.TEMP)
    seen = []
    monkeypatch.setattr(plugin, "status_text", lambda *a: "bad")
    monkeypatch.setattr(plugin, "lan_address", lambda: "192.168.1.2")
    monkeypatch.setattr(plugin.archive, "unpack", lambda file, target, backend: seen.append(target)
                        or DownloadResult(INVALID_FILE if file == "bad" else OK))
    monkeypatch.setattr(plugin.handoff_dialog, "receive", lambda session, check, *a:
                        check("bad") == "bad" and not check("good") and OK)
    assert plugin.from_phone("t", "https://subhd.tv/a/1").status == OK
    assert len(set(seen)) == 2


@pytest.mark.parametrize("when", ["downloading", "choosing"])
def test_a_subtitle_is_not_given_to_the_next_episode(monkeypatch, folder, play, settings, when):
    play("/tv/Show.S01E01.mkv")
    d = Dialogs(monkeypatch)

    def step(name, answer):
        if name == when:
            play("/tv/Show.S01E02.mkv")
        return answer

    provide(monkeypatch, lambda target: step("downloading", pack(folder, "a.srt", "b.srt")))
    monkeypatch.setattr(plugin, "choose", lambda *a: step("choosing", 0))
    assert plugin.download(PARAMS) == "" and d.notes == ["30710"]


@pytest.fixture
def window(monkeypatch):
    """The subtitle window: [True] while open."""
    state = [True]
    monkeypatch.setattr(xbmc, "getCondVisibility", lambda condition: state[0])
    monkeypatch.setattr(xbmc.Monitor, "abortRequested", lambda self: False)
    return state


def test_closing_the_window_cancels(window):
    cancelled = plugin.canceller()
    assert cancelled() is False
    window[0] = False
    assert cancelled() is True
    assert plugin.canceller()() is False    # called without the window: nothing to close


def test_a_closed_window_asks_nothing_more(monkeypatch, folder, play, settings, window):
    play("/m/Film.mkv")
    asked = []
    monkeypatch.setattr(plugin.xbmcgui.Dialog, "yesno", lambda *a: asked.append(a))
    monkeypatch.setattr(plugin, "notify", asked.append)

    def search(self, *args):
        window[0] = False
        return SearchReport([], [ProviderResult("subhd", "timeout"),
                                 ProviderResult("zimuku", "no_results")])

    monkeypatch.setattr(plugin.Service, "search", search)
    monkeypatch.setattr(config, "cache", lambda: Cache(str(folder / "cache.db")))
    assert plugin.search() == []

    def closing(target):
        window[0] = False
        return DownloadResult(CHALLENGE_REQUIRED, "check")

    window[0] = True
    provide(monkeypatch, closing)
    assert plugin.download(PARAMS) == "" and not asked


def pack_from_webdav(monkeypatch, play, storage_mode):
    names = ["%E7%8B%82%E9%A3%99%20S01E0" + n for n in ("1.mkv", "2.mkv", "3.mkv", "3.srt")]
    play("davs://nas/tv/" + names[0], Tag("x", "狂飙", 1, 1))
    copies = {}
    monkeypatch.setattr(xbmcvfs, "listdir", lambda p: ([], names if "nas" in p else []))
    monkeypatch.setattr(xbmcvfs, "copy", lambda a, b: copies.update({b: a}) or True)
    monkeypatch.setattr(xbmcvfs, "translatePath", lambda p: "/subs/")
    monkeypatch.setattr(plugin, "jsonrpc", lambda *a: {"value": storage_mode})
    monkeypatch.setattr(archive, "misfit", lambda *a: None)
    files = ["S01E01.srt", "S01E02.srt", "S01E03.srt"]
    assert plugin.pick_file(DownloadResult(files=files, paths=files)) == files[0]
    return copies


def test_pack_beside_webdav_videos(monkeypatch, folder, play, settings):
    d = Dialogs(monkeypatch)
    assert pack_from_webdav(monkeypatch, play, 0) == {
        "davs://nas/tv/%E7%8B%82%E9%A3%99%20S01E02.srt": "S01E02.srt"}
    assert d.notes == ["kept 1"]
    assert pack_from_webdav(monkeypatch, play, 1) == {
        "/subs/狂飙 S01E02.srt": "S01E02.srt", "/subs/狂飙 S01E03.srt": "S01E03.srt"}


def test_pack_is_distributed_without_overwriting(monkeypatch, folder, play, settings):
    d = Dialogs(monkeypatch)
    tv = folder / "tv"
    tv.mkdir()
    for n in (1, 2, 3):
        (tv / f"Show.S01E0{n}.mkv").write_text("")
    (tv / "Show.S01E03.srt").write_text("mine")
    play(str(tv / "Show.S01E01.mkv"), Tag("x", "Show", 1, 1))
    result = pack(folder, "Show.S01E01.srt", "Show.S01E02.srt", "Show.S01E03.srt")
    assert plugin.pick_file(result) == result.paths[0]
    assert (tv / "Show.S01E02.srt").read_text() == "Show.S01E02.srt"
    assert (tv / "Show.S01E03.srt").read_text() == "mine" and d.notes == ["kept 1"]
    settings["overwrite_subtitles"] = "true"
    plugin.pick_file(result)
    assert (tv / "Show.S01E03.srt").read_text() == "Show.S01E03.srt"


def test_a_failed_listing_overwrites_nothing(monkeypatch, folder, play, settings):
    Dialogs(monkeypatch)
    (folder / "Show.S01E02.srt").write_text("mine")
    monkeypatch.setattr(xbmcvfs, "listdir", lambda p: ([], []))
    source = folder / "0001.srt"
    source.write_text("new")
    plugin.save_others({"Show.S01E02": str(source)}, str(folder))
    assert (folder / "Show.S01E02.srt").read_text() == "mine"


@pytest.mark.parametrize("accepted", [True, False])
def test_a_subtitle_of_another_length_is_asked_about(monkeypatch, folder, play, settings, accepted):
    tv = folder / "tv"
    tv.mkdir()
    for n in (1, 2):
        (tv / f"Show.S01E0{n}.mkv").write_text("")
    play(str(tv / "Show.S01E01.mkv"), Tag("x", "Show", 1, 1))
    result = pack(folder, "Show.S01E01.srt", "Show.S01E02.srt")
    asked = []
    Dialogs(monkeypatch)
    monkeypatch.setattr(archive, "misfit", lambda path, duration: 2454)
    monkeypatch.setattr(plugin.xbmcgui.Dialog, "yesno",
                        lambda self, *a: asked.append(a) or accepted, raising=False)
    monkeypatch.setattr(plugin, "L", lambda n: "%s of %s" if n == 30712 else str(n))
    assert plugin.pick_file(result) == (result.paths[0] if accepted else "")
    assert asked == [("30711", "0:40:54 of 1:40:00")]
    assert (tv / "Show.S01E02.srt").exists() is accepted    # the pack's others wait for the answer


def test_distribution_can_be_switched_off(monkeypatch, folder, play, settings):
    Dialogs(monkeypatch)
    settings["pack_distribute"] = "false"
    tv = folder / "tv"
    tv.mkdir()
    for n in (1, 2):
        (tv / f"Show.S01E0{n}.mkv").write_text("")
    play(str(tv / "Show.S01E01.mkv"), Tag("x", "Show", 1, 1))
    result = pack(folder, "Show.S01E01.srt", "Show.S01E02.srt")
    assert plugin.pick_file(result) == result.paths[0]
    assert sorted(os.listdir(tv)) == ["Show.S01E01.mkv", "Show.S01E02.mkv"]


def test_an_uncertain_pack_asks_and_cancel_loads_nothing(monkeypatch, folder, play, settings):
    play(str(folder / "Show.S01E09.mkv"), Tag("x", "Show", 1, 9))
    result = pack(folder, "Show.S01E01.srt", "Show.S01E02.srt")
    d = Dialogs(monkeypatch, pick=1)
    assert plugin.pick_file(result) == result.paths[1] and len(d.lists) == 1
    Dialogs(monkeypatch, pick=None)
    assert plugin.pick_file(result) == ""


def test_download_failures(monkeypatch, folder, settings):
    outcome, params = [], PARAMS
    provide(monkeypatch, lambda target: outcome[0])
    d = Dialogs(monkeypatch)
    outcome[:] = [DownloadResult(INVALID_FILE, "no", entries=["a.doc"])]
    assert plugin.download(params) == "" and d.notes == ["only a.doc"]
    outcome[:] = [DownloadResult(CHALLENGE_REQUIRED, "check")]
    assert plugin.download(params) == "" and len(d.notes) == 1      # the user said no
    offered = []
    Dialogs(monkeypatch, yes=True)
    monkeypatch.setattr(plugin, "from_phone", lambda *a: offered.append(a))
    assert plugin.download(params) == "" and offered == [("t", "https://subhd.tv/a/1")]
    settings["phone_download"] = "false"
    d = Dialogs(monkeypatch, yes=True)
    assert plugin.download(params) == "" and len(offered) == 1 and d.notes


@pytest.fixture
def packed(monkeypatch):
    """{vfs address: bytes} of a stand-in for vfs.rar and vfs.libarchive."""
    contents = {}

    class File(io.BytesIO):
        def __init__(self, url):
            super().__init__(contents[url])
        readBytes = io.BytesIO.read

    monkeypatch.setattr(xbmcvfs, "File", File)
    return contents


def test_extract_archive_copies_subtitles_out(monkeypatch, tmp_path, packed):
    path = str(tmp_path / "p.rar")
    root = "rar://" + plugin.urllib.parse.quote_plus(path)
    tree = {root: (["Subs"], ["readme.txt", "\udcd6.srt"]), root + "/Subs": ([], ["ep01.srt"])}
    packed[root + "/Subs/ep01.srt"] = b"text"
    monkeypatch.setattr(xbmcvfs, "listdir", tree.__getitem__)
    entries = dict(plugin.extract_archive(path))
    assert list(entries) == ["readme.txt", "\udcd6.srt", "Subs/ep01.srt"]
    with open(entries["Subs/ep01.srt"], "rb") as f:
        assert f.read() == b"text"
    assert entries["readme.txt"] == root + "/readme.txt"
    monkeypatch.setattr(xbmcvfs, "listdir", lambda url: 1 / 0)
    assert plugin.extract_archive(str(tmp_path / "p.7z")) == []


@pytest.mark.parametrize("limit", ["MAX_FILE_BYTES", "MAX_TOTAL_BYTES"])
def test_oversized_packed_file_is_refused_before_it_fills_the_disk(
        monkeypatch, tmp_path, packed, limit):
    monkeypatch.setattr(archive, limit, 100)
    monkeypatch.setattr(archive, "MIN_ALLOWANCE", 100)
    monkeypatch.setattr(xbmcvfs, "listdir", lambda url: packed.update(
        {url + "/a.srt": b"1\n00:00:01,000 --> 00:00:02,000\n" + bytes(10 ** 6)})
        or ([], ["a.srt"]))
    copied = []

    def backend(path):
        found = plugin.extract_archive(path)
        copied.extend(os.path.getsize(p) for _, p in found)
        return found

    result = archive.unpack(DownloadedFile("p.rar", b"Rar!\x1a\x07\x01\0"), str(tmp_path), backend)
    assert (result.status, result.files, copied) == (INVALID_FILE, [], [101])
    assert "too much" in result.reason


def test_show_details(monkeypatch):
    monkeypatch.setattr(xbmc, "getInfoLabel", lambda label: "42")
    monkeypatch.setattr(xbmc, "executeJSONRPC", lambda request: json.dumps(
        {"result": {"tvshowdetails": {"originaltitle": "Friends"}}}))
    assert media._show_details() == {"originaltitle": "Friends"}
    monkeypatch.setattr(xbmc, "executeJSONRPC", lambda request: "not json")
    assert media._show_details() == {}
