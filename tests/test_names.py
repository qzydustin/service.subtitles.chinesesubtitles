# -*- coding: utf-8 -*-
"""The name parser: what each rule of core/names.py is for."""
import time

import pytest

from core.names import key, languages, number, parse, parse_path


def test_numbers():
    assert [number(n) for n in ("2", "二", "十", "十一", "二十", "二十九", "九十九", "一百零四",
                                "一百二十", "IV", "Two")] == [2, 2, 10, 11, 20, 29, 99, 104, 120, 4, 2]
    # garbage stays unread, it is not taken for a nearby value
    assert not any(map(number, ("十x", "x十", "百", "十一一", "", "movie")))


# ---- seasons, episodes, specials ----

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
    # titles with a special word, and packs that add specials to the episodes
    ("Law.and.Order.Special.Victims.Unit.S25E05.1080p.WEB", (25,), (5,), False),
    ("SP.S01E03.720p", (1,), (3,), False), ("Show.S01E05.番外", (1,), (5,), True),
    ("Show.S01.Complete.Specials", (1,), (), True), ("Show S00", (0,), (), True),
    ("[约会大作战][01-12+OVA][1080P]", (), tuple(range(1, 13)), False),
    # episode forms
    ("庆余年EP05.mp4", (), (5,), False), ("Title_EP05_1080p", (), (5,), False),
    ("The.Wire.S03.Ep.05", (3,), (5,), False), ("The Wire Season 3 Episode 05", (3,), (5,), False),
    ("神探夏洛克 第二季 第一集", (2,), (1,), False), ("Title 第十二集", (), (12,), False),
    ("[KTXP][Title][05话][GB]", (), (5,), False), ("[KTXP][Title][13_END]", (), (13,), False),
    ("[SweetSub][86][05][WebRip]", (), (5,), False), ("[Title][05][2023]", (), (5,), False),
    ("奔跑吧 第十季 第05期", (10,), (5,), False), ("Star.Wars.Episode.1.1999", (), (), False),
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
def test_numbering(name, seasons, episodes, special):
    found = parse(name)
    assert (found.seasons, found.episodes, found.special) == (seasons, episodes, special)


@pytest.mark.parametrize("name, seasons, episodes", [
    # lists and ranges
    ("Show.S04E05E09", (4,), (5, 9)), ("Show 1x02x03x04", (1,), (2, 3, 4)),
    ("Show - 1x02-03-04", (1,), (2, 3, 4)), ("Show.S01E01-S01E03", (1,), (1, 2, 3)),
    ("Show.S01E01-E12END", (1,), tuple(range(1, 13))),
    ("Show EP01-EP12END", (), tuple(range(1, 13))),
    ("第1-9999集", (), (1,)), ("Show EP03v2", (), (3,)),
    ("怪奇物语.S01.S02.S03.2160p", (1, 2, 3), ()), ("大江大河.第1季+第2季", (1, 2), ()),
    ("Coupling Season 1 - 4 Complete", (1, 2, 3, 4), ()), ("Show Season 3 - 11", (3,), (11,)),
    ("Show Season 1 & 3", (1, 3), ()), ("Show Seasons 1 to 5", (1, 2, 3, 4, 5), ()),
    ("白色巨塔 1-21集全", (), tuple(range(1, 22))), ("隐秘的角落.全12集", (), ()),
    ("Show 5of9 720p", (), (5,)),
    # counters and seasons of other languages; 回 and 条 also begin words
    ("[X][13完][720P]", (), (13,)), ("[X][国漫][215 Fin][GB]", (), (215,)),
    ("第一百零四集", (), (104,)), ("第七回合.2015.1080p", (), ()), ("第二十条.2024", (), ()),
    ("신서유기.시즌8.E03", (8,), (3,)), ("アニメ シーズン2 第3話", (2,), (3,)), ("Show Saison 2 E05", (2,), (5,)),
    ("庆余年 第二季 第5集中英字幕", (2,), (5,)),
    # the season stands before other marks than a dash
    ("如果国宝会说话.第四季.EP20", (4,), (20,)), ("[G][Kaguya-sama S3][01]", (3,), (1,)),
    ("Show S01 - E05.mkv", (1,), (5,)),
    ("[G][Yuru_Camp][S2][13_END]", (2,), (13,)),
    # bare numbers
    ("[SweetSub][86][05][WebRip]", (), (5,)), ("[X][Show][2019][215][AVC]", (), (215,)),
    ("One_Piece_679_[720p]", (), (679,)), ("秦时明月 01", (), (1,)), ("大明王朝1566.01", (), (1,)),
    ("[Erai-raws] One Piece - 1085 [1080p]", (), (1085,)), ("[X] One Piece 1085 [1080p]", (), ()),
    ("Show - 100 Years Quest - 05 (1080p)", (), (5,)), ("12 12 12 12", (), ()),
    ("OSS 117 Nest of Spies", (), ()), ("Blade Runner 2049 1080p", (), ()), ("Paddington 2", (),
    ()),
    ("Fantastic.4.2005.1080p", (), ()), ("Stephen King - 1408 (2007)", (), ()), ("9-1-1", (), ()),
    ("Mob Psycho 100 S2 1080p", (2,), ()), ("[Show][05][BIG5][1920X1080]", (), (5,)),
    ("Star Wars Ep 4 A New Hope 1977", (), ()), ("10x10.2018.1080p", (), ()),
    # dates are no episodes
    ("Show.2024.05.24.1080p", (), ()), ("Show.20240524", (), ()), ("E09.220727.1080p-NEXT", (),
    (9,)),
])
def test_numbering_forms(name, seasons, episodes):
    found = parse(name)
    assert (found.seasons, found.episodes) == (seasons, episodes)


def test_bare_numbers_are_weak():
    found = parse("Show 13")
    assert (found.episodes, found.weak, found.alt) == ((13,), True, ())
    assert parse("new.girl.117.hdtv").alt == ((1, 17),) and parse("Show.0307").alt == ((3, 7),)
    for name in ("Show.S01E13", "Show S2 - 05", "Show EP13"):
        assert not parse(name).weak and not parse(name).alt


def test_issues_mean_what_the_name_leaves_open():
    assert parse("奔跑吧 第八季 第05期").episodes == (5,) and not parse("奔跑吧 第八季 第05期").weak
    assert parse("进击的巨人 第二期 第05话").seasons == (2,)
    assert parse("葬送的芙莉莲 第二季 葬送のフリーレン 第2期").episodes == ()
    alone = parse("歌手2024.第03期.20240524")
    assert (alone.episodes, alone.weak, alone.alt) == ((3,), True, ((3, None),))


def test_parts_are_only_another_reading():
    assert parse("Chernobyl.2019.Part.3.1080p").alt == ((None, 3),)
    film = parse("Dune.Part.Two.2024.2160p")
    assert film.titles == ("Dune Part Two",) and film.alt == ()


@pytest.mark.parametrize("name, special, extras", [
    ("进击的巨人 第三季+OVA合集", False, True), ("某番 第三季 全集 含特典", False, True),
    ("Show S03+SPs", False, True), ("Show S03 特典映像付", False, True), ("Show - 05 特典付", False, True),
    ("[DBD-Raws][钢之炼金术师FA][01-64TV全集+OVA][1080P]", False, True), ("X.全12集+番外", False, True),
    ("Show.S01+SP.1080p", False, True), ("[SP字幕组] Show - 05", False, False),
    ("[Hyouka][11.5]", True, False), ("[X] Show [11.5(OVA)][1080p]", True, False),
    ("Show OVA - 05", True, False), ("Show SP - 05", True, False), ("番外 第05集", True, False),
    ("Show.S01.Special.1080p", True, False), ("Special A - 05", False, False),
    ("Law.and.Order.Special.Victims.Unit.S20", False, False),
    ("Special.Ops.Lioness.S01.1080p.WEB-DL", False, False),
    ("Black.Books.S03E05.Christmas.Special.DVDRip", False, False),
    ("名侦探柯南 剧场版 第26部", True, False),
])
def test_specials_and_added_extras(name, special, extras):
    found = parse(name)
    assert (found.special, found.extras) == (special, extras)


def test_complete():
    assert all(parse(n).complete for n in ("某剧 全集", "隐秘的角落.全12集", "Friends.S01.Complete.720p"))
    assert not parse("A.Complete.Unknown.2024").complete and not parse("叶问4：完结篇").complete


# ---- titles and years ----

@pytest.mark.parametrize("name, titles, year", [
    ("Hidden.Figures.2016.1080p", ("Hidden Figures",), 2016),
    ("2001.A.Space.Odyssey.1968", ("2001 A Space Odyssey",), 1968),
    ("Blade.Runner.2049.2017.BluRay", ("Blade Runner 2049",), 2017),
    ("1917.2019", ("1917",), 2019), ("2012 (2009)", ("2012",), 2009),
    ("1923.S01E05", ("1923",), None),
    ("[300][2006][1080p]", ("300",), 2006), ("[盗梦空间][2010][1080p]", ("盗梦空间",), 2010),
    ("[REC] 2 (2009)", ("[REC] 2",), 2009), ("9.2009.BluRay", ("9",), 2009),
    ("(2010) Inception", ("Inception",), 2010),
    # tags never stay in the title, but plain words of it do
    ("Friends.BluRay.S01E05", ("Friends",), None),
    ("Friends.WEBRip.HEVC.S01E05", ("Friends",), None),
    ("星际穿越1080p", ("星际穿越",), None), ("让子弹飞4K", ("让子弹飞",), None),
    ("Some.Show.WEB-DL.2160p", ("Some Show",), None),
    ("The.Movie.LiMiTED.PROPER.720p", ("The Movie",), None),
    ("A.Complete.Unknown.2024", ("A Complete Unknown",), 2024),
    ("Charlottes.Web.2006.720p", ("Charlottes Web",), 2006),
    # a bracket is the group unless nothing else is a title
    ("[老友记]S01E05", ("老友记",), None), ("【狂飙】EP05", ("狂飙",), None),
    ("[Inception] BluRay 1080p", ("Inception",), None), ("[盗梦空间]BD1080P", ("盗梦空间",), None),
    ("[Sakurato][Sousou no Frieren][05][1080P]", ("Sousou no Frieren",), None),
    ("[VCB-Studio] 86 [05][1080p]", ("86",), None),
    ("[LoliHouse] Frieren - 03 [1080p]", ("Frieren",), None),
    # two languages
    ("绝命毒师 第四季 Breaking Bad (2011)", ("绝命毒师", "Breaking Bad"), 2011),
    ("[星际穿越].Interstellar.2014.1080p", ("星际穿越", "Interstellar"), 2014),
    ("[X] 盾之勇者成名录 / Shield Hero S02 - 03", ("盾之勇者成名录", "Shield Hero"), None),
    ("功夫熊猫 4 Kung Fu Panda 4 (2024)", ("功夫熊猫 4", "Kung Fu Panda 4"), 2024),
    ("大明王朝1566.Ming.Dynasty.1566.S01E08.2007", ("大明王朝1566", "Ming Dynasty 1566"), 2007),
    # sites, seasons
    ("阳光电影www.ygdy8.com.奥本海默.2023.BD.1080P", ("奥本海默",), 2023),
    ("【喵萌奶茶】★10月新番★[葬送的芙莉莲/Frieren][05]", ("葬送的芙莉莲", "Frieren"), None),
    # a year after the episode, and one that may be part of the title
    ("笑傲江湖.S01E03.2013.1080p", ("笑傲江湖",), 2013), ("Reply.1988.S01E20", ("Reply",), 1988),
    ("歌手2024.第03期", ("歌手2024",), None), ("Show [1920x1080]", ("Show",), None),
])
def test_titles_and_years(name, titles, year):
    found = parse(name)
    assert (found.titles, found.year) == (titles, year)


def test_sequel():
    assert [parse(n).sequel for n in ("半泽直树2", "Ip Man 4", "Infernal Affairs II", "Friends",
        "Fast X")] \
        == [2, 4, 2, None, 10]


# ---- languages and release ----

def test_languages():
    assert parse("[SBSUB][CONAN][1132][CHS]").langs == ("chs",)
    assert parse("[X][Show][05][BIG5]").langs == ("cht",) and parse("Movie.en").langs == ("eng",)
    assert parse("Chi.Raq.2015").langs == () and parse("[X][Show][05][JPSC]").langs == ("chs",
        "jpn")
    assert all(parse(n).bilingual for n in ("Movie.chs&eng", "Movie.简英", "Movie.中英双语",
        "Movie.eng.cht"))
    assert not parse("Movie.chs").bilingual
    assert languages("繁體中文") == ("cht",) and languages("description") == ()


def test_joined_words_are_one_bilingual_tag():
    assert parse("X.简体中文&英文.srt").bilingual and parse("X.中文&英文.srt").bilingual
    assert languages("English字幕") == ("eng",)


def test_release():
    found = parse("Show.S01E01.2160p.AMZN.WEB-DL.DDP5.1.H.265-FLUX.chs.srt").release
    assert (found.source, found.platform, found.resolution, found.group) == ("web", "amzn",
        "2160", "flux")
    # tags may stand before the episode; the group may be a bracket
    found = parse("[VCB-Studio][Title][BDRip][01][1920x1080]").release
    assert (found.source, found.resolution, found.group) == ("bluray", "1080", "vcb-studio")
    assert parse("Movie.2002.Extended.BluRay").release.edition == {"extended"}
    # words of the title are neither platform, source nor group
    assert parse("Mad.Max.Fury.Road.2015").release.platform == ""
    assert parse("Charlottes.Web.2006.HDTV").release.source == "hdtv"
    assert parse("Spider-Man").release.group == "" == parse("Movie.2160p.WEB-DL").release.group


# ---- paths and comparison ----

@pytest.mark.parametrize("path, titles, seasons, episodes, special", [
    ("Season 2/E05.ass", (), (2,), (5,), False),
    ("电视剧/某剧 第二季/03.mkv", ("某剧",), (2,), (3,), False),
    ("D:\\TV\\Show Name\\Season 1\\01.srt", ("Show Name",), (1,), (1,), False),
    ("S01-S03/Show.S02E05.ass", ("Show",), (2,), (5,), False), ("S01-S03/05.ass", (), (),
    (5,), False),
    ("SPs/05.ass", (), (), (5,), True), ("番外篇/Show S01E05.ass", ("Show",), (1,), (5,), False),
    ("第一季(含番外篇)/05.ass", (), (1,), (5,), False),
    ("Movies/Inception (2010)/a1b2c3d4e5f6.mkv", ("Inception",), (), (), False),
    ("Movies/X/Arrival.mkv", ("Arrival",), (), (), False),
    ("", (), (), (), False),
    # a hash is no title, a film named like a year has one
    ("TV/某剧 S01/1234567890abcdef.WEB-DL.strm", ("某剧",), (1,), (), False),
    ("m/1917.2019.1080p.mkv", ("1917",), (), (), False),
    ("Season 1 Specials/05.ass", (), (1,), (5,), True),
])
def test_paths(path, titles, seasons, episodes, special):
    found = parse_path(path)
    assert (found.titles, found.seasons, found.episodes, found.special) == (
        titles, seasons, episodes, special)


@pytest.mark.parametrize("path, titles", [
    ("/storage/emulated/0/Download/01.mkv", ()), ("/home/alice/Videos/01.mkv", ()),
    ("smb://nas/share/电影/01.mkv", ()), ("nfs://192.168.1.5/volume1/video/01.mkv", ()),
    ("D:\\Videos\\TV\\5.mkv", ()), ("/home/alice/TV Shows/Season 2/05.mkv", ()),
    ("/home/alice/Videos/Show/Season 2/05.mkv", ("Show",))])
def test_nothing_above_a_folder_for_all_videos_is_a_title(path, titles):
    assert parse_path(path).titles == titles


def test_a_folder_gives_the_year_with_its_title():
    assert parse_path("Inception (2010)/a1b2c3d4e5f6.mkv").year == 2010


@pytest.mark.parametrize("a, b", [
    ("功夫熊猫 4", "功夫熊猫4"), ("Ip Man IV", "ip man 4"), ("Amélie", "AMELIE"),
    ("Mr. & Mrs. Smith", "Mr and Mrs Smith"), ("Ocean’s Eleven", "Oceans Eleven"), ("Ｒｅ：Zero",
    "Re Zero"),
])
def test_keys_of_one_title(a, b):
    assert key(a) == key(b)


def test_a_roman_number_after_a_chinese_title():
    assert key("无间道Ⅲ：终极无间") == key("无间道3 终极无间")


def test_keys_of_other_titles():
    assert key("Ip Man 3") != key("Ip Man IV") and key("教父") != key("教父 2") and key("X") == "x"


# ---- speed ----

@pytest.mark.parametrize("name", [
    "[" * 500, "[]" * 500, "[1]" * 500, "1" * 5000, "1." * 2000,
    "01-02-" * 300, "S01E01" * 300, "1x1x" * 500,
    "-11x1" * 300, "一" * 3000, "第一" * 500,
    "第一季" * 300, " " * 5000, "_-" * 2000, "2020 " * 300, "chs&" * 300,
    "season 1 & " * 100, " / " * 500, "SP " * 300, "ep 1 " * 300, "(" * 300 + "a" * 300],
    ids=lambda name: name[:9].strip() or "blank")
def test_hostile_names_are_read_at_once(name):
    start = time.perf_counter()
    parse.__wrapped__(name)
    assert time.perf_counter() - start < 0.02
