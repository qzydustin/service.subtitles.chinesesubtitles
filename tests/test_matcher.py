# -*- coding: utf-8 -*-
"""Title, filename and release-name parsing."""
import pytest

from core.http import filename_from_headers
from core.matcher import (Coverage, coverage, episode_marker, parse_filename, parse_meta,
                          parse_release, season_number)


def test_parse_meta_season_and_year():
    season, year = parse_meta("绝命毒师 第二季 Breaking Bad")
    assert season == "2" and year == ""


def test_parse_meta_compound_numeral_season():
    # Chinese-numeral compounds through 九十九 parse like their digit forms
    season, _ = parse_meta("神秘博士 第十一季")
    assert season == "11"


def test_season_number_compounds():
    assert season_number("2") == 2 and season_number("二") == 2
    assert season_number("十") == 10 and season_number("十一") == 11
    assert season_number("二十") == 20 and season_number("二十九") == 29
    assert season_number("九十九") == 99
    # garbage numerals stay unparsable, not misread as a nearby value
    assert season_number("十x") == 0 and season_number("x十") == 0
    assert season_number("百") == 0 and season_number("十一一") == 0


def test_parse_meta_year_bracket():
    season, year = parse_meta("老友记 第十季 Friends  (2003)")
    assert season == "10" and year == "2003"

def test_parse_filename_scene_tv():
    out = parse_filename("Show.Name.S02E05.720p.x264-GRP.mkv")
    assert out == {"title": "Show Name", "year": "", "season": "2", "episode": "5"}


def test_parse_filename_movie_year():
    out = parse_filename("Movie.Name.2010.1080p.BluRay.mkv")
    assert out == {"title": "Movie Name", "year": "2010", "season": "", "episode": ""}
    # a trailing year is not an extension (season-stripped folder "Show.2024")
    assert parse_filename("Movie.Name.2010")["year"] == "2010"


def test_parse_filename_chinese_season_episode():
    out = parse_filename("某剧.第二季.第05集.mkv")
    assert out == {"title": "某剧", "year": "", "season": "2", "episode": "5"}


def test_parse_filename_lowercase_marker():
    out = parse_filename("show.name.s1e2.mkv")
    assert out["title"] == "show name" and out["season"] == "1" and out["episode"] == "2"


def test_parse_filename_lone_episode_markers():
    out = parse_filename("[LoreLoli] Cat's Eye - 03 [BDRip 1440x1080 x264 Hi10P FLAC].mkv")
    assert out == {"title": "[LoreLoli] Cat's Eye", "year": "", "season": "", "episode": "3"}
    assert parse_filename("someone.EP3.x264")["episode"] == "3"
    assert parse_filename("Show.S00E05.Special")["season"] == ""  # specials carry no season


def test_parse_filename_strips_release_tags_best_effort():
    out = parse_filename("Some.Show.2160p.HDTV.x265")
    assert out["title"] == "Some Show"
    # dot-free junk spellings all strip, longest tag first (WEBDL goes whole,
    # HDR10 is not half-stripped by HDR)
    assert parse_filename("Show.10bit.HDR10.WEBDL.DDP51.x264")["title"] == "Show"
    # files without a year or episode marker keep some tag residue ("DL");
    # acceptable for a fallback path, both sites' search tolerates it
    assert parse_filename("Some.Show.WEB-DL.2160p")["title"] == "Some Show DL"


def test_parse_filename_no_markers():
    out = parse_filename("plainname")
    assert out == {"title": "plainname", "year": "", "season": "", "episode": ""}
    assert parse_filename("")["title"] == ""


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


def test_parse_filename_titles_that_are_years():
    for name, title, year in (("2001.A.Space.Odyssey.1968.1080p", "2001 A Space Odyssey", "1968"),
                              ("Blade.Runner.2049.2017.BluRay", "Blade Runner 2049", "2017"),
                              ("Blade Runner 2049", "Blade Runner 2049", ""), ("1917.2019.mkv", "1917", "2019")):
        out = parse_filename(name)
        assert (out["title"], out["year"]) == (title, year), name


@pytest.mark.parametrize("name, seasons, episodes, special", [
    ("Breaking.Bad.S04E13.1080p.BluRay.DTS-HD.MA.5.1-GRP[rartv]", (4,), (13,), False),
    ("Show.S01-S05.COMPLETE.BluRay", (1, 2, 3, 4, 5), (), False),
    ("第一至四季 合集", (1, 2, 3, 4), (), False),
    ("绝命毒师 第四季 全13集", (4,), (), False),
    ("Show.S01E01-E03.WEB-DL", (1,), (1, 2, 3), False),
    ("Show.S01E01E02", (1,), (1, 2), False),
    ("Show S02E05-1080p", (2,), (5,), False),
    ("Show.1x05.HDTV", (1,), (5,), False),
    ("第1-13集", (), tuple(range(1, 14)), False),
    ("[VCB] Title [01-12 Fin]", (), tuple(range(1, 13)), False),
    ("[Nekomoe kissaten][Sousou no Frieren][28][1080p][JPSC].ass", (), (28,), False),
    ("[LoliHouse] Show - 03 [WebRip 1080p HEVC-10bit AAC].mkv", (), (3,), False),
    ("[Group] One Piece - 1071 [1080p].mkv", (), (), False),   # four bare digits may be a year
    ("Show.S00E03.Special", (0,), (3,), True),
    ("进击的巨人 OVA 03", (), (), True),
    ("Respect.2021.1080p", (), (), False),       # "sp" inside a word is no special
    ("1920x1080 movie", (), (), False),
    ("Movie.2014.2160p.x265.10bit.DTS-HD.MA.5.1", (), (), False),
])
def test_coverage(name, seasons, episodes, special):
    assert coverage(name) == Coverage(seasons, episodes, special)


def test_parse_release():
    r = parse_release("Gone.with.the.Wind.1939.1080p.BluRay.x264-WiKi.chs.srt")
    assert (r.source, r.resolution, r.group) == ("bluray", "1080", "wiki")
    r = parse_release("Show.S01E01.2160p.AMZN.WEB-DL.DDP5.1.H.265-FLUX.mkv")
    assert (r.source, r.platform, r.resolution, r.group) == ("web", "amzn", "2160", "flux")
    assert parse_release("[VCB-Studio] Title [01][1080p]").group == "vcb-studio"
    assert parse_release("Movie.2002.Extended.BluRay").edition == {"extended"}
    assert parse_release("Movie.2160p.WEB-DL").group == ""
    assert parse_release("Show S02E05-1080p").group == ""
