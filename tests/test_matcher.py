# -*- coding: utf-8 -*-
"""Title, filename and release-name parsing."""
import pytest

from core.http import filename_from_headers
from core.matcher import (Coverage, coverage, episode_marker, parse_filename, parse_release,
                          release_titles, season_number, season_of)


def test_season_of():
    assert season_of("绝命毒师 第二季 Breaking Bad") == 2
    assert season_of("神秘博士 第十一季") == 11 and season_of("老友记 第十季 Friends  (2003)") == 10
    assert season_of("星际穿越 (2014)") is None and season_of("第百季") is None


def test_release_titles():
    assert release_titles(["鱿鱼游戏", "오징어 게임", "Squid Game"]) == ["Squid Game", "鱿鱼游戏", "오징어 게임"]
    assert release_titles(["天使爱美丽", "Amélie"])[0] == "Amélie"


def test_season_number_compounds():
    assert season_number("2") == 2 and season_number("二") == 2
    assert season_number("十") == 10 and season_number("十一") == 11
    assert season_number("二十") == 20 and season_number("二十九") == 29
    assert season_number("九十九") == 99
    # garbage numerals stay unparsable, not misread as a nearby value
    assert season_number("十x") == 0 and season_number("x十") == 0
    assert season_number("百") == 0 and season_number("十一一") == 0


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
    assert out == {"title": "Cat's Eye", "year": "", "season": "", "episode": "3"}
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


@pytest.mark.parametrize("name, title, year", [
    ("Hidden.Figures.2016.1080p", "Hidden Figures", "2016"),
    ("A.Complete.Unknown.2024.2160p", "A Complete Unknown", "2024"),
    ("Paddington.1080p.BluRay", "Paddington", ""), ("Adventure.Time.S01E05", "Adventure Time", ""),
    ("狂飙.2160p.EP05.mp4", "狂飙", ""),
    ("Dune (2021) [1080p].mkv", "Dune", "2021"), ("2012 (2009).mkv", "2012", "2009"),
    ("(2010) Inception.mkv", "2010 Inception", ""),     # never an empty title
    ("[LoliHouse] Frieren - 03 [1080p].mkv", "Frieren", ""), ("[REC] 2 (2009)", "[REC] 2", "2009"),
])
def test_parse_filename_titles(name, title, year):
    out = parse_filename(name)
    assert (out["title"], out["year"]) == (title, year)


@pytest.mark.parametrize("name", ["[S] JJK S2 - 05.mkv", "JJK 2nd Season - 05.mkv"])
def test_parse_filename_season_before_the_dash(name):
    assert parse_filename(name) == {"title": "JJK", "year": "", "season": "2", "episode": "5"}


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
    ("[Group] One Piece - 1071 [1080p].mkv", (), (1071,), False),
    ("Movie - 2019 [1080p].mkv", (), (), False), ("Movie - 1080 [x265]", (), (), False),
    ("[Sub][名侦探柯南][1101][1080P]", (), (1101,), False),
    ("One.Piece.E1071.1080p", (), (1071,), False),
    # titles with a special word, and packs that hold more than specials
    ("Law.and.Order.Special.Victims.Unit.S25E05.1080p.WEB", (25,), (5,), False),
    ("SP.S01E03.720p", (1,), (3,), False), ("Show.S01E05.番外", (1,), (5,), True),
    ("Show.S01.Complete.Specials", (1,), (), True), ("Show S00", (0,), (), True),
    ("[约会大作战][01-12+OVA][1080P]", (), tuple(range(1, 13)), True),
    # episode forms
    ("庆余年EP05.mp4", (), (5,), False), ("Title_EP05_1080p", (), (5,), False),
    ("The.Wire.S03.Ep.05", (3,), (5,), False), ("The Wire Season 3 Episode 05", (3,), (5,), False),
    ("神探夏洛克 第二季 第一集", (2,), (1,), False), ("Title 第十二集", (), (12,), False),
    ("[KTXP][Title][05话][GB]", (), (5,), False), ("[KTXP][Title][13_END]", (), (13,), False),
    ("[SweetSub][86][05][WebRip]", (), (5,), False), ("[Title][05][2023]", (), (5,), False),
    ("奔跑吧 第十季 第05期", (10,), (), False), ("Star.Wars.Episode.1.1999", (), (), False),
    # seasons
    ("[SubsPlease] JJK S2 - 05 (1080p)", (2,), (5,), False),
    ("[Erai-raws] Mob Psycho 100 Season 2 - 05", (2,), (5,), False),
    ("Title 2nd Season - 05 [1080p]", (2,), (5,), False), ("Show.S01 - S03", (1, 2, 3), (), False),
    ("绝命毒师 第一季至第五季", (1, 2, 3, 4, 5), (), False), ("第一季-第三季", (1, 2, 3), (), False),
    ("Friends.Season.4.1080p", (4,), (), False), ("Friends.Season.1-3.1080p", (1, 2, 3), (), False),
    ("The Final Season 2013", (), (), False),
    # episode ranges
    ("[Title][01-03 精校合集]", (), (1, 2, 3), False), ("第01～03集", (), (1, 2, 3), False),
    ("第5、6集", (), (5, 6), False), ("Show E01-03", (), (1, 2, 3), False),
    ("Lost.S06E17.E18.1080p", (6,), (17, 18), False), ("S01E01E02E03", (1,), (1, 2, 3), False),
    ("Show.S01E05-10bit", (1,), (5,), False), ("Show [09-11-2001]", (), (), False),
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
    # words of the title are no tags
    assert parse_release("Mad.Max.Fury.Road.2015.1080p.BluRay").platform == ""
    assert parse_release("Charlottes.Web.2006.720p.HDTV").source == "hdtv"
    assert parse_release("Movie.2014.BluRay.AAC-RARBG.Chs&Eng公映国配A").group == "rarbg"
    assert parse_release("Show S02E05-1080p").group == ""
