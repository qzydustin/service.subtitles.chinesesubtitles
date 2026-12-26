# -*- coding: utf-8 -*-
"""kodi.media: what the played file, Kodi and the user say about the item."""
import types
from dataclasses import replace

import pytest
import xbmc
import xbmcvfs

from core import identity
from core.models import MOVIE, TV, MediaContext
from kodi import media

IMDB = identity.make_id("imdb", 903747, scope="series", source="kodi")


@pytest.mark.parametrize("path, kind, title, year, season, episode, absolute", [
    ("/m/Inception.2010.1080p.mkv", None, "Inception", 2010, None, None, None),
    ("/tv/漫长的季节.The.Long.Season.S01E03.mkv", TV, "漫长的季节 The Long Season", None, 1, 3, None),
    ("/tv/[Sakurato][Sousou no Frieren][05][1080P].mkv", TV, "Sousou no Frieren", None, None, 5, 5),
    ("/tv/老友记/Season 2/[老友记]S01E05.mkv", TV, "老友记", None, 1, 5, None),
    ("/tv/Show Name/Season 2/05.mkv", TV, "Show Name", None, 2, 5, None),
    ("/m/Inception (2010)/a1b2c3d4e5f6.mkv", None, "Inception", 2010, None, None, None),
    ("/tv/Show.S01E01-E02.mkv", TV, "Show", None, 1, 1, None),
])
def test_a_file_that_kodi_does_not_know(path, kind, title, year, season, episode, absolute):
    m = media.from_file(path)
    assert (m.media_type, m.title, m.year, m.season, m.episode, m.absolute_episode) == (
        kind, title, year, season, episode, absolute)
    assert m.video_filename == path.rsplit("/", 1)[1]


PLAYING = MediaContext(TV, "Wrong", "Falsch", aliases=["Faux"], year=2001, season=4, episode=13,
                       external_ids=[IMDB])


@pytest.mark.parametrize("text, title, year, season, episode", [
    ("老友记", "老友记", None, 4, 13), ("老友记 第二季 第5集", "老友记", None, 2, 5),
    ("Show 2008 S02E05", "Show", 2008, 2, 5),
    # a number at the end is of the title
    ("The 100", "The 100", None, 4, 13), ("24", "24", None, 4, 13), ("战狼 2", "战狼 2", None, 4, 13),
    ("The 100 S02E05", "The 100", None, 2, 5),
])
def test_typed_text(text, title, year, season, episode):
    m = media.from_text(text, PLAYING)
    assert (m.titles, m.year, m.season, m.episode) == ([title], year, season, episode)
    assert m.media_type == TV and m.external_ids == []      # the ids were the wrong title's


@pytest.mark.parametrize("text, season, episode, absolute", [
    ("S05E01", 5, 1, None), ("第5集", 4, 5, None), ("第五季", 5, 13, None), ("1080p", 4, 13, 46)])
def test_typed_text_without_a_title_means_the_playing_one(text, season, episode, absolute):
    playing = replace(PLAYING, absolute_episode=46)
    m = media.from_text(text, playing)
    assert (m.season, m.episode, m.absolute_episode) == (season, episode, absolute)
    assert (m.titles, m.year, m.external_ids) == (playing.titles, 2001, [IMDB])


def test_the_absolute_number_is_that_of_the_playing_episode():
    playing = replace(PLAYING, absolute_episode=46)
    assert media.from_text("Show", playing).absolute_episode == 46
    assert media.from_text("Show E05", playing).absolute_episode is None


def test_typed_text_with_nothing_playing():
    m = media.from_text("Interstellar 2014", None)
    assert (m.media_type, m.title, m.year) == (None, "Interstellar", 2014)
    assert media.from_text("Show S01E02", None).media_type == TV


# ---- what plays ----

class Tag:
    def __init__(self, title="", show="", season=-1, episode=-1, original="", ids=()):
        self.values = {"Title": title, "TVShowTitle": show, "Season": season, "Episode": episode,
                       "Year": 0, "OriginalTitle": original}
        self.ids = dict(ids)

    def __getattr__(self, name):
        return lambda: self.values[name[3:]]

    def getUniqueID(self, key):
        return self.ids.get(key, "")


@pytest.fixture
def play(monkeypatch):
    def start(path, tag=None, show=None):
        player = types.SimpleNamespace(getPlayingFile=lambda: path,
                                       getVideoInfoTag=lambda: tag or Tag())
        monkeypatch.setattr(xbmc, "Player", lambda: player)
        monkeypatch.setattr(media, "_show_details", lambda: show or {})
        return media.current()
    return start


def test_the_ids_of_the_library_can_be_shared(play):
    m = play("/tv/x.mkv", Tag("x", "Show", 1, 2), {"uniqueid": {"imdb": "tt0903747"}})
    assert identity.shareable(m.external_ids, m)
    m = play("/m/x.mkv", Tag("Film", ids={"imdb": "tt0816692"}))
    assert m.media_type == MOVIE and identity.shareable(m.external_ids, m)


def test_an_original_title_shows_that_kodi_knows_the_film(play):
    m = play("/m/a.2010.mkv", Tag("a.2010", original="Film"))
    assert (m.media_type, m.titles) == (MOVIE, ["a.2010", "Film"])


@pytest.mark.parametrize("path, tag, titles", [
    ("/tv/Cyberpunk.Edgerunners.S01E01.1080p.mkv", Tag("x", "边缘行者", 1, 1),
     ["边缘行者", "Cyberpunk Edgerunners"]),
    ("/m/[老枪].A.Long.Shot.2023.2160p.mkv", Tag("老枪", original="老枪"), ["老枪", "A Long Shot"]),
    # Kodi knows better, or the name is none of a release
    ("/m/Dune.Part.One.2021.mkv", Tag("沙丘", original="Dune"), ["沙丘", "Dune"]),
    ("/m/movie.mkv", Tag("沙丘"), ["沙丘"]), ("/m/VTS_01_1.VOB", Tag("沙丘"), ["沙丘"]),
    ("/tv/01 - Pilot.mkv", Tag("x", "老友记", 1, 1), ["老友记"]),
    ("/tv/三国演义.E01.1994.mkv", Tag("x", "西游记", 1, 1), ["西游记"])])
def test_the_file_name_supplies_a_latin_title(play, path, tag, titles):
    assert play(path, tag).titles == titles


def test_season_zero_without_an_episode_is_no_season(play):
    assert play("/tv/x.mkv", Tag("x", "Show", 0, -1)).season is None


def test_a_comma_in_a_stack_is_doubled(play):
    play("stack:///m/a,, b.cd1.avi , /m/a,, b.cd2.avi")
    assert media.playing_path() == "/m/a, b.cd1.avi"
    assert media.file_name("/m/a.mkv/") == "a.mkv"


def test_streams_are_not_read_for_a_hash(play, monkeypatch):
    m = play("https://h/a.mkv")
    monkeypatch.setattr(xbmcvfs, "File", lambda path: pytest.fail("read"))
    assert media.with_hash(m) is m


@pytest.mark.parametrize("size", [0, None])     # too small, and one that cannot be read
def test_the_file_is_closed_after_the_hash(play, monkeypatch, size):
    def tell():
        if size is None:
            raise OSError
        return size

    m, closed = play("/m/a.mkv"), []
    monkeypatch.setattr(xbmcvfs, "File", lambda path: types.SimpleNamespace(
        size=tell, close=lambda: closed.append(path)))
    assert media.with_hash(m).movie_hash == "" and closed == ["/m/a.mkv"]


def test_a_film_has_neither_season_nor_episode(monkeypatch):
    picks = iter([2, 0, 0])     # the row "kind", "film", "search"
    monkeypatch.setattr(media, "L", str)
    monkeypatch.setattr(media, "choose", lambda *args: next(picks))
    m = media.correct(PLAYING)
    assert (m.media_type, m.season, m.episode, m.external_ids) == (MOVIE, None, None, [])
