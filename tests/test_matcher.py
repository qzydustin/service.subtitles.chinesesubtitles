# -*- coding: utf-8 -*-
"""The former interface over core/names.py, whose rules test_names.py covers."""
from core.http import filename_from_headers
from core.matcher import (Coverage, coverage, episode_marker, parse_filename, parse_release,
                          release_titles, season_of)


def test_season_of():
    assert season_of("绝命毒师 第二季 Breaking Bad") == 2
    assert season_of("神秘博士 第十一季") == 11 and season_of("老友记 第十季 Friends  (2003)") == 10
    assert season_of("星际穿越 (2014)") is None and season_of("第百季") is None
    assert season_of("绝命毒师 第1-5季") is None


def test_release_titles():
    assert release_titles(["鱿鱼游戏", "오징어 게임", "Squid Game"]) == ["Squid Game", "鱿鱼游戏", "오징어 게임"]
    assert release_titles(["天使爱美丽", "Amélie"])[0] == "Amélie"


def test_parse_filename():
    assert parse_filename("Movie.Name.2010.1080p.BluRay.mkv") == {
        "title": "Movie Name", "year": "2010", "season": "", "episode": ""}
    assert parse_filename("某剧.第二季.第05集.mkv") == {
        "title": "某剧", "year": "", "season": "2", "episode": "5"}
    assert parse_filename("漫长的季节.The.Long.Season.S01E03")["title"] == "漫长的季节 The Long Season"
    # a trailing year is no extension, and specials carry no season
    assert parse_filename("Movie.Name.2010")["year"] == "2010"
    assert parse_filename("Show.S00E05.Special")["season"] == ""
    assert set(parse_filename(None).values()) == {""}


def test_coverage():
    assert coverage("[Title][01-03][1080P]") == Coverage((), (1, 2, 3), False)
    assert coverage("Show.S00E03") == Coverage((0,), (3,), True)
    assert episode_marker("Show.S02E05-E06") == (2, 5) and episode_marker("Show") == (None, None)


def test_parse_release():
    r = parse_release("Gone.with.the.Wind.1939.1080p.BluRay.x264-WiKi.chs.srt")
    assert (r.source, r.resolution, r.group) == ("bluray", "1080", "wiki")
    assert parse_release("Movie.2014.BluRay.AAC-RARBG.Chs&Eng公映国配A").group == "rarbg"
    assert parse_release("Show S02E05-1080p").group == ""


# ---- http helpers ----

def test_filename_from_headers():
    assert filename_from_headers('attachment; filename="a.srt"') == "a.srt"
    assert filename_from_headers("attachment; filename*=UTF-8''%E4%B8%AD.srt") == "中.srt"
    latin1 = 'attachment; filename="' + "猫眼.rar".encode("utf-8").decode("latin-1") + '"'
    assert filename_from_headers(latin1) == "猫眼.rar"
    assert filename_from_headers('attachment; filename="caf\xe9.srt"') == "caf\xe9.srt"
    assert filename_from_headers(None, url="http://x/y/sub.zip") == "sub.zip"
    assert filename_from_headers(None) is None
    assert filename_from_headers(None, url="http://x/", default="f.bin") == "f.bin"
