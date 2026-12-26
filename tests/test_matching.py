# -*- coding: utf-8 -*-
"""Judging works and subtitles, and what external ids may say to each other."""
import pytest

from core import identity
from core.matching import (DOUBTED, EXACT, LIKELY, NO, PACK, POSSIBLE, SAME, SPAN, UNSURE, belongs,
                           answer_among, covers, episode_fit, is_latin, judge_works, means,
                           rank_subtitles, release_titles, same_listing, verdict)
from core.models import (MOVIE, SCOPE_EPISODE, SCOPE_MOVIE, SCOPE_SEASON, SCOPE_SERIES,
                         SCOPE_UNKNOWN, TV, MediaContext, SubtitleCandidate, WorkCandidate)
from core.names import parse


def eid(namespace, raw, scope, **fields):
    return identity.make_id(namespace, raw, scope=scope, **{"confidence": 0.9, **fields})


def work(title, provider="zimuku", wid="1", **fields):
    return WorkCandidate(provider, wid, title, **fields)


def sub(title, provider="zimuku", sid=None, **fields):
    return SubtitleCandidate(provider, sid or title, title, **fields)


INTERSTELLAR = MediaContext(MOVIE, "星际穿越", "Interstellar", year=2014)
BREAKING_BAD = MediaContext(TV, "绝命毒师", "Breaking Bad", year=2008, season=4, episode=13)

# ---- identity: the ids measured on 2026-12-24 (prompt section 7) ----

SUBHD_S4 = identity.page_ids(["https://movie.douban.com/subject/4927382",
                              "https://www.imdb.com/title/tt0903747"], "subhd", TV, 4)
ZIMUKU_S4 = identity.page_ids(["https://movie.douban.com/subject/4927382/",
                               "https://www.imdb.com/title/tt1683084/"], "zimuku", TV, 4)


def test_normalize():
    assert identity.normalize("imdb", 816692) == "tt0816692"
    assert identity.normalize("imdb", "tt0816692") == "tt0816692"
    assert identity.normalize("imdb", "https://www.imdb.com/title/tt0816692/?ref_=x1") == "tt0816692"
    assert identity.normalize("tmdb", "0157336") == "157336"
    assert identity.normalize("imdb", "n/a") == "" and identity.make_id("imdb", None) is None


def test_id_from_url_reads_host_and_path_only():
    assert identity.id_from_url("https://movie.douban.com/subject/1889243/").value == "1889243"
    assert identity.id_from_url("https://evil.example/imdb.com/title/tt0816692") is None
    assert identity.id_from_url("https://notimdb.com/title/tt0816692") is None


def test_page_ids_scopes():
    for ids in (SUBHD_S4, ZIMUKU_S4):
        assert {i.namespace: i.scope for i in ids} == {"douban": SCOPE_SEASON, "imdb": SCOPE_UNKNOWN}
    movie = identity.page_ids(["https://www.imdb.com/title/tt0816692/"], "subhd", MOVIE, None)
    assert movie[0].scope == SCOPE_MOVIE


def test_same_season_with_different_imdb_links_is_one_work():
    a, b = work("x", external_ids=SUBHD_S4), work("y", external_ids=ZIMUKU_S4)
    relations = {identity.relation(i, j) for i in SUBHD_S4 for j in ZIMUKU_S4}
    assert relations == {"same", None}   # the IMDb links neither agree nor conflict
    media = MediaContext(TV, "绝命毒师", season=4, episode=13, external_ids=a.external_ids)
    assert verdict(media, b) == SAME


def test_shareable_never_contains_an_id_of_unknown_scope():
    pool = SUBHD_S4 + ZIMUKU_S4 + [eid("imdb", "tt0903747", SCOPE_SERIES, source="kodi"),
                                   eid("imdb", "tt1683088", SCOPE_EPISODE, season=4, episode=13)]
    shared = {(i.namespace, i.scope, i.value) for i in identity.shareable(pool, BREAKING_BAD)}
    assert shared == {("douban", SCOPE_SEASON, "4927382"), ("imdb", SCOPE_SERIES, "tt0903747"),
                      ("imdb", SCOPE_EPISODE, "tt1683088")}


def test_shareable_drops_conflicts_and_other_seasons():
    a = eid("imdb", "1", SCOPE_MOVIE, source="subhd")
    b = eid("imdb", "2", SCOPE_MOVIE, source="zimuku")
    kodi = eid("imdb", "3", SCOPE_MOVIE, source="kodi")
    assert identity.shareable([a, b], INTERSTELLAR) == []
    assert identity.shareable([a, b, kodi], INTERSTELLAR) == [kodi]
    other = eid("douban", "9", SCOPE_SEASON, season=3)
    assert identity.shareable([other], BREAKING_BAD) == []
    # nor an id of another episode, or one that is too uncertain
    assert identity.shareable([eid("imdb", 1, SCOPE_EPISODE, season=4, episode=12)],
                              BREAKING_BAD) == []
    assert identity.shareable([eid("imdb", 1, SCOPE_MOVIE, confidence=0.5)], INTERSTELLAR) == []


# ---- works: the rules of design 2.1, first match wins ----

KODI = {"source": "kodi"}
SERIES_ID = eid("imdb", "tt0903747", SCOPE_SERIES, **KODI)
UNPLACED_LINK = eid("imdb", "tt0903747", SCOPE_UNKNOWN)


def film(title="某片", *names, **fields):
    return MediaContext(MOVIE, title, *names, **fields)


def show(season=None, title="某剧", *names, **fields):
    return MediaContext(TV, title, *names, season=season, **fields)


@pytest.mark.parametrize("media, listed, expected", [
    # 1: the kind, a trusted id or the season conflicts, whatever else agrees
    (film(), work("某片", media_type=TV), NO),
    (film(), work("某片", season=1), NO),
    (show(4), work("某剧", media_type=MOVIE), NO),
    (film(external_ids=[eid("imdb", 1, SCOPE_MOVIE, **KODI)]),
     work("某片", external_ids=[eid("imdb", 2, SCOPE_MOVIE)]), NO),
    (show(4, external_ids=[SERIES_ID]), work("某剧", season=3, external_ids=[UNPLACED_LINK]), NO),
    # 2: the same id, whatever the title says
    (film(external_ids=[eid("imdb", 1, SCOPE_MOVIE)]),
     work("别的", external_ids=[eid("imdb", 1, SCOPE_MOVIE)]), SAME),
    (show(3, external_ids=[eid("douban", 1, SCOPE_SEASON, season=3)]),
     work("某剧 锻刀村篇", external_ids=[eid("douban", 1, SCOPE_UNKNOWN)]), SAME),
    # 3 and 4: a link of unknown scope to the series that plays
    (show(4, external_ids=[SERIES_ID]), work("别的", season=4, external_ids=[UNPLACED_LINK]), SAME),
    (show(1, external_ids=[SERIES_ID]), work("别的", external_ids=[UNPLACED_LINK]), LIKELY),
    (show(external_ids=[SERIES_ID]), work("别的", external_ids=[UNPLACED_LINK]), LIKELY),
    (show(4, external_ids=[SERIES_ID]), work("别的", external_ids=[UNPLACED_LINK]), DOUBTED),
    # 5 and 6: another title, or one within the other
    (film(), work("别的"), NO),
    (film(year=2014), work("某片中的科学", year=2014), POSSIBLE),
    (film(year=2014), work("某片中的科学"), POSSIBLE),
    (film(year=2014), work("某片中的科学", year=2019), NO),
    (show(2, year=2010), work("某剧外传", year=2007), NO),
    # 7: the title is equal, but the year or a site's id speaks against it
    (film(year=2012), work("某片", year=1998), DOUBTED),
    (show(1, year=2005), work("某剧", season=1, year=2008), DOUBTED),
    (show(4, year=2008), work("某剧", season=4, year=2000), DOUBTED),
    (show(5, year=1963), work("某剧", season=5, year=2010), DOUBTED),
    (film(external_ids=[eid("imdb", 1, SCOPE_MOVIE, source="subhd")]),
     work("某片", external_ids=[eid("imdb", 2, SCOPE_MOVIE)]), DOUBTED),
    # 8: which season an unmarked listing is
    (show(3), work("某剧"), DOUBTED),
    # 9: anything else
    (film(year=2012), work("某片", year=2013), LIKELY),
    (film(), work("某片", year=1998), LIKELY),
    (show(1), work("某剧"), LIKELY),
    (show(4, year=2008), work("某剧", season=4, year=2011), LIKELY),
    (show(), work("某剧", season=3), LIKELY),
    (MediaContext(None, "某剧"), work("某剧", season=3), LIKELY),
])
def test_verdict(media, listed, expected):
    assert verdict(media, listed) == expected


def test_an_id_of_kodi_outweighs_one_of_a_site():
    def media(*sources):
        return film(external_ids=[eid("imdb", n, SCOPE_MOVIE, source=s)
                                  for n, s in enumerate(sources, 1)])
    second = work("某片", external_ids=[eid("imdb", 2, SCOPE_MOVIE)])
    assert verdict(media("kodi", "subhd"), second) == NO
    assert verdict(media("subhd", "kodi"), second) == SAME


@pytest.mark.parametrize("media, title, season, expected", [
    # one title in several spellings
    (show(1, "Law & Order"), "Law and Order", 1, LIKELY),
    (film("Ocean's Eleven"), "Oceans Eleven", None, LIKELY),
    (film("战狼 2"), "战狼2 Wolf Warrior 2 (2017)", None, LIKELY),
    (film("教父 II"), "教父2", None, LIKELY),
    (film("功夫熊猫 4", year=2024), "功夫熊猫 4 Kung Fu Panda 4 (2024)", None, LIKELY),
    (film("无间道Ⅲ：终极无间"), "无间道3：终极无间", None, LIKELY),
    (show(5, "The Office"), "办公室 第五季 The Office US", 5, LIKELY),
    (show(1, "The Flash (2014)"), "闪电侠 第一季 The Flash", 1, LIKELY),
    (film("The Office (US)"), "The Office (UK)", None, NO),
    # both names, in one script or two, apart or joined
    (show(1, "葬送的芙莉莲", "葬送のフリーレン"), "葬送的芙莉莲 葬送のフリーレン (2023)", None, LIKELY),
    (show(2, "鱿鱼游戏", "Squid Game"), "鱿鱼游戏 第二季 오징어 게임 시즌2", 2, LIKELY),
    (show(1, "老友记 Friends"), "老友记 第一季", 1, LIKELY),
    # numbers that belong to the title
    (film("十二猴子", "12 Monkeys"), "十二猴子 12 Monkeys", None, LIKELY),
    (film("12 Monkeys"), "十二猴子 12 Monkeys", None, LIKELY),
    (film("10x10"), "10x10", None, LIKELY),
    (film("Room"), "Room 104", None, POSSIBLE),
    (film("战狼 2"), "唐人街探案 2 (2018)", None, NO),
    (film("教父 2"), "教父 (1972)", None, POSSIBLE),
    # a title of one letter is only ever the whole title
    (film("X"), "X", None, LIKELY), (film("X"), "Malcolm X", None, NO),
    (film("9"), "9 (2009)", None, LIKELY), (film("9"), "District 9", None, NO),
    # a film whose title states a season
    (film("丛林大反攻3", "Open Season 3"), "丛林大反攻3 Open Season 3 (2010)", 3, LIKELY),
    # a later season as a work of its own, and the other way round
    (show(5, "爱情公寓"), "爱情公寓5", None, LIKELY),
    (show(5, "爱情公寓"), "爱情公寓", None, DOUBTED),
    (show(1, "地球脉动 第三季", "Planet Earth III"), "地球脉动 第三季", 3, LIKELY),
    (show(1, "Planet Earth III"), "地球脉动 第三季 Planet Earth", 3, LIKELY),
    (show(1, "Planet Earth III"), "地球脉动 Planet Earth", None, DOUBTED),
    (show(1, "Planet Earth III"), "地球脉动 第二季 Planet Earth", 2, NO),
])
def test_titles_of_works(media, title, season, expected):
    assert verdict(media, work(title, season=season)) == expected


def ids_of(found):
    return [w.provider_work_id for w in found]


def judged(media, *listed):
    """(id of the chosen work or None, ids of the plausible ones)."""
    chosen, choices = judge_works(media, listed)
    return chosen and chosen.provider_work_id, ids_of(choices)


def test_one_likely_work_is_chosen_and_two_are_asked_about():
    a, b = work("悲惨世界 (2012)", wid="a", year=2012), work("悲惨世界 (1998)", wid="b", year=1998)
    assert judged(film("悲惨世界", year=2012), b, a) == ("a", ["a", "b"])
    assert judged(film("悲惨世界"), a, b) == (None, ["a", "b"])
    # within a year of it, both may be the film
    near = work("悲惨世界", wid="b", year=2013)
    assert judged(film("悲惨世界", year=2012), a, near) == (None, ["a", "b"])
    # two pages for one work: nothing tells which one is better
    twin = work("悲惨世界", wid="b", year=2012)
    assert judged(film("悲惨世界", year=2012), twin, work("悲惨世界", wid="a", year=2012))[0] is None


def test_a_stated_year_or_season_outweighs_one_left_out():
    known, silent = work("某片", wid="a", year=2012), work("某片", wid="b")
    assert judged(film(year=2012), silent, known) == ("a", ["a", "b"])
    marked, unmarked = work("某剧", wid="a", season=1), work("某剧", wid="b")
    assert judged(show(1), unmarked, marked) == ("a", ["a", "b"])


def test_the_same_id_comes_before_an_equal_title():
    link = eid("imdb", 1, SCOPE_MOVIE)
    assert judged(film(external_ids=[link]), work("某片", wid="a"),
                  work("别的", wid="b", external_ids=[link])) == ("b", ["b", "a"])


def test_the_season_among_others():
    listed = [work("绝命毒师 第三季 Breaking Bad", wid="3", season=3, year=2010),
              work("绝命毒师 第四季 Breaking Bad", wid="4", season=4, year=2011),
              work("绝命毒师大电影 El Camino", wid="m", year=2019, media_type=MOVIE)]
    assert judged(BREAKING_BAD, *listed) == ("4", ["4"])
    assert judged(show(None, "绝命毒师"), *listed) == (None, ["3", "4"])
    # 半泽直树2 is not taken for certain, but it is offered
    assert "2" in judged(show(2, "半泽直树", "半沢直樹", year=2013),
                         work("半泽直树 半沢直樹", wid="1", year=2013),
                         work("半泽直树2 半沢直樹2", wid="2", year=2020))[1]


def test_which_listings_of_two_sites_are_one():
    a = work("悲惨世界", year=2012, external_ids=[eid("imdb", 1, SCOPE_MOVIE)])
    assert same_listing(a, work("别的", external_ids=[eid("imdb", 1, SCOPE_MOVIE)]))
    assert same_listing(a, work("悲惨世界 Les Misérables", year=2012))
    assert not same_listing(a, work("悲惨世界"))
    assert not same_listing(work("老友记", season=3), work("老友记", season=4))


def test_which_of_a_sites_works_is_the_answer():
    first, second = work("葬送的芙莉莲", year=2023), work("葬送的芙莉莲 第二季", season=2, year=2026)
    unknown = show(None, "葬送的芙莉莲")
    assert answer_among(unknown, first, [second, first]) is first
    assert answer_among(unknown, second, [first, second]) is second
    assert answer_among(unknown, first, [second, work("别的")]) is None
    # one that states no year fits, unless there are two
    silent, old = work("某片", wid="a"), work("某片", year=1950)
    assert answer_among(film(), work("某片", year=2012), [old, silent]) is silent
    assert answer_among(film(), work("某片", year=2012), [silent, work("某片", wid="b")]) is None
    # listed under another title, the year of the answer tells them apart
    media, dated = film("某片", "Something"), work("Something", year=2012)
    assert answer_among(media, work("某片", year=2012), [work("Something", wid="b"), dated]) is dated
    # doubted for the media, but the user has said so
    arc = work("鬼灭之刃 锻刀村篇", year=2023)
    assert answer_among(show(3, "鬼灭之刃", year=2019), arc, [arc, work("鬼灭之刃")]) is arc


@pytest.mark.parametrize("typed, same", [
    (show(4, "breaking bad"), True), (show(4, "绝命毒师"), True),
    (show(4, "Breaking Bad", year=2008), True), (show(4, "Breaking Bad", year=1990), False),
    (show(2, "Breaking Bad"), False), (show(None, "Breaking Bad"), False),
    (show(4, "Better Call Saul"), False), (film("Breaking Bad"), False)])
def test_what_a_typed_title_means(typed, same):
    media = show(4, "绝命毒师", "Breaking Bad", year=2008)
    assert means(typed, media) is same
    assert not means(typed, MediaContext(TV, season=4))     # nothing is known of it


def test_a_typed_season_is_not_that_of_a_file_without_one():
    assert not means(show(3, "Breaking Bad"), show(None, "Breaking Bad"))
    assert means(show(None, "Breaking Bad"), show(None, "Breaking Bad"))


# ---- subtitles: the rules of design 2.2 ----

@pytest.mark.parametrize("name, season, episode, fit", [
    # a special, unless it adds extras to regular episodes
    ("Show OVA - 03", 1, 3, 0), ("Show.S04.OVA", 4, 3, 0), ("Show 第四季+OVA", 4, 3, PACK),
    # another season, but "S01E28" can be the number across all seasons
    ("Show.S03E13", 4, 13, 0), ("Show.S01-S03", 4, 13, 0), ("Show.S01E28", 2, 3, UNSURE),
    ("Show.S01E29", 2, 3, 0),
    # no episode
    ("Show.S04", 4, 13, PACK), ("Show.S01-S05", 4, 13, PACK), ("Show 全集", 1, 3, PACK),
    ("Show", 1, 3, UNSURE),
    # the episode among those stated
    ("Show.S04E13", 4, 13, EXACT), ("第13集", 1, 13, EXACT), ("第13集", None, 13, EXACT),
    ("第13集", 4, 13, UNSURE), ("Show.S04E12-E13", 4, 13, SPAN), ("Show.S04E11-E13", 4, 13, SPAN),
    ("Show.S04E01-E13", 4, 13, PACK), ("Show.S04E12", 4, 13, 0),
    # the number across all seasons
    ("[G] Show - 28 [1080p]", 2, 3, EXACT), ("[G][Show][25-48][1080p]", 2, 3, PACK),
    ("[G] Show - 27 [1080p]", 2, 3, 0),
    # another reading of the name
    ("某剧 第05期", 5, 1, UNSURE), ("Show.117", 1, 17, UNSURE), ("Show.Part.3", 1, 3, UNSURE),
    ("Show.Part.2", 1, 3, 0),
])
def test_covers(name, season, episode, fit):
    assert covers(parse(name), season, episode, absolute=28) == fit


@pytest.mark.parametrize("fields, fit", [
    ({"season": 4, "episode": 13}, EXACT), ({"season": 4}, PACK), ({"season": 3}, 0),
    ({"is_pack": True}, PACK), ({"episode": 13}, UNSURE), ({"episode": 12}, 0), ({}, UNSURE)])
def test_what_the_site_states_counts_like_the_name(fields, fit):
    assert episode_fit(BREAKING_BAD, sub("无标记", **fields)) == fit


def test_a_file_the_site_puts_under_another_season_than_its_name():
    assert episode_fit(BREAKING_BAD, sub("Show.S03E13", season=4, episode=13)) == UNSURE
    assert episode_fit(BREAKING_BAD, sub("Show.S03", season=4)) == UNSURE


def test_a_pack_of_the_site_may_hold_specials():
    s1e5 = show(1, episode=5)
    assert episode_fit(s1e5, sub("Show OVA", is_pack=True)) == PACK
    assert not episode_fit(s1e5, sub("Show OVA"))


def test_without_an_episode_only_the_season_counts():
    assert episode_fit(show(2), sub("Show.S02E05")) and not episode_fit(show(2), sub("Show.S01"))


@pytest.mark.parametrize("name, fit", [
    ("Film.2012.1080p", EXACT), ("Film.S01E02", 0), ("Film.S02", 0), ("Film - 01-12", 0)])
def test_a_series_is_no_subtitle_of_a_film(name, fit):
    assert episode_fit(film("Film", year=2012), sub(name)) == fit


def test_a_file_without_numbers_is_most_likely_a_film():
    unknown = MediaContext(None, "Interstellar")
    assert episode_fit(unknown, sub("Interstellar.2014.1080p")) == EXACT
    for other in (sub("Interstellar.S01E02"), sub("Interstellar.E01-E03"), sub("x", season=1)):
        assert episode_fit(unknown, other) == UNSURE


def test_absolute_numbers_match_only_when_known():
    s2e3 = MediaContext(TV, "Show", season=2, episode=3)
    assert not episode_fit(s2e3, sub("[G] Show - 28 [1080p]"))
    s2e3.absolute_episode = 28
    exact = episode_fit(s2e3, sub("[G] Show - 28 [1080p]"))
    unsure = episode_fit(s2e3, sub("[G] Show - 03 [1080p]"))   # which season's third?
    assert exact > unsure > 0
    assert episode_fit(s2e3, sub("[G] Show - 28 [1080p]", season=2)) == exact


def test_specials_match_only_specials():
    special = MediaContext(TV, "Show", season=0, episode=3)
    assert episode_fit(special, sub("Show.S00E03")) and not episode_fit(special, sub("Show.S01E03"))
    assert not episode_fit(MediaContext(TV, "Show", season=1, episode=3), sub("Show OVA - 03"))


def test_names_with_special_words_and_packs_with_specials():
    svu = MediaContext(TV, "Law & Order: Special Victims Unit", season=25, episode=5)
    assert ranked(svu, [sub("Law.and.Order.Special.Victims.Unit.S25E05.1080p.WEB")])
    s1e5 = MediaContext(TV, "Show", season=1, episode=5)
    assert episode_fit(s1e5, sub("[Show][01-12+OVA]"))
    assert episode_fit(s1e5, sub("Show.S01-S05.+.Specials"))


def test_numbers_of_ova_do_not_follow_season_0():
    special = MediaContext(TV, "Show", season=0, episode=3)
    exact = episode_fit(special, sub("Show.S00E03"))
    unsure = episode_fit(special, sub("Show OVA - 03"))
    assert exact > unsure > 0
    assert episode_fit(special, sub("无标记", season=0, episode=3)) == exact
    assert not episode_fit(special, sub("Show.S00E04"))


@pytest.mark.parametrize("media, hit, expected", [
    # a film is of its year
    (film("Dune", year=2021), sub("Dune.1984.1080p"), False),
    (film("Dune", year=2021), sub("Dune", work_year=1984), False),
    (film("Dune", year=2021), sub("Dune.2021.1080p"), True),
    # a site may give the year of the episode, a name that of the series
    (show(1, "One Piece", year=1999), sub("One.Piece.S01E1000", work_year=2021), True),
    (show(5, "The Flash", year=2018), sub("The.Flash.2014.S05E01"), True),
    (show(1, "Battlestar Galactica", year=2004), sub("Battlestar.Galactica.1978.S01E05"), False),
    # a number in the title is no year, nor is a picture size
    (show(1, "1923", year=2022), sub("1923.S01E05"), True),
    (film("Blade Runner 2049", year=2017), sub("Blade.Runner.2049.1080p"), True),
    (film("Wonder Woman 1984", year=2020), sub("Wonder.Woman.1984.1080p"), True),
    (show(1, "Show", year=2020), sub("[G][Show][05][BIG5][1920X1080]"), True),
    # titles of one letter and with numbers
    (film("X", year=2022), sub("X.2022.1080p"), True), (film("X"), sub("Malcolm X"), False),
    (film("9", year=2009), sub("9.2009.1080p.BluRay"), True), (film("9"), sub("District 9"), False),
    (film("10x10", year=2018), sub("10x10.2018.1080p"), True),
    (film("教父2"), sub("教父20周年"), False), (film("战狼 2"), sub("战狼2.2017"), True),
    (film("战狼 2", year=2017), sub("战狼 2015"), False),
    (film("千与千寻"), sub("[千与千寻][Spirited.Away][2001][BDRip]"), True),
])
def test_belongs_checks_titles_and_years(media, hit, expected):
    assert belongs(media, hit) is expected


def test_longer_titles_rank_below_equal_ones():
    media = MediaContext(TV, "Dexter", year=2006, season=1, episode=5)
    subs = [sub("Dexter.Resurrection.S01E05.1080p", downloads=999), sub("Dexter.S01E05.720p"),
            sub("b.S01E05", work_title="Dexter: Resurrection", downloads=999)]
    assert ranked(media, subs)[0] == "Dexter.S01E05.720p" and len(ranked(media, subs)) == 3


def test_no_penalty_for_the_longer_title_of_the_video_itself():
    media = MediaContext(TV, "The Office", season=3, episode=10,
                         video_filename="The.Office.US.S03E10.720p.BluRay.x264-REWARD.mkv")
    subs = [sub("The.Office.S03E10.WEB.x264-OTHER", downloads=999),
            sub("The.Office.US.S03E10.720p.BluRay.x264-REWARD")]
    assert ranked(media, subs)[0] == subs[1].title


def test_another_year_ranks_a_series_lower():
    media = show(1, "The Office", year=2005, episode=1)
    subs = [sub("The.Office.S01E01.a", work_year=2001, downloads=9), sub("The.Office.S01E01.b")]
    assert ranked(media, subs) == [subs[1].title, subs[0].title]


def test_belongs_filters_text_hits():
    assert belongs(INTERSTELLAR, sub("Interstellar.2014.1080p.BluRay"))
    assert not belongs(INTERSTELLAR, sub("Interstellar.Wars.2016.1080p"))
    assert not belongs(INTERSTELLAR, sub("Gravity.2013"))
    assert belongs(INTERSTELLAR, sub("cd1.srt", work_title="Interstellar"))
    right = eid("imdb", 816692, SCOPE_MOVIE, source="kodi")
    media = MediaContext(MOVIE, "Interstellar", external_ids=[right])
    assert belongs(media, sub("whatever", external_ids=[right]))
    assert not belongs(media, sub("Interstellar", external_ids=[eid("imdb", 7, SCOPE_MOVIE)]))


ORDER = ["zimuku", "subhd"]


def ranked(media, subs, **prefs):
    return [s.title for s in rank_subtitles(media, subs, prefs, ORDER)]


def test_rank_groups_by_provider_then_episode_then_release():
    media = MediaContext(TV, "Show", season=1, episode=2,
                         video_filename="Show.S01E02.1080p.WEB-DL.H264-GRP.mkv")
    subs = [sub("Show.S01E02.WEB-DL-GRP", "subhd"),
            sub("Show.S01.Pack.WEB-DL-GRP", downloads=99999),
            sub("Show.S01E02.BluRay-X", downloads=5000), sub("Show.S01E02.WEB-DL-GRP", downloads=1),
            sub("Show.S01E03.WEB-DL-GRP", downloads=99999)]
    assert ranked(media, subs) == ["Show.S01E02.WEB-DL-GRP", "Show.S01E02.BluRay-X",
                                   "Show.S01.Pack.WEB-DL-GRP", "Show.S01E02.WEB-DL-GRP"]


def test_rank_prefers_language_then_origin_and_drops_twins():
    subs = [sub("a", langs=["cht"]), sub("b", langs=["chs"], origins=["machine"]),
            sub("c", langs=["chs"], origins=["official"]), sub("d", langs=["chs", "eng"], bilingual=True),
            sub("c", langs=["chs"], origins=["official"])]
    assert ranked(INTERSTELLAR, subs) == ["d", "c", "b", "a"]


def test_filters_pass_what_is_unknown():
    subs = [sub("a", langs=["cht"]), sub("b"), sub("c", langs=["chs"], machine_translated=True),
            sub("d", langs=["chs", "eng"], bilingual=True)]
    assert ranked(INTERSTELLAR, subs, langs=["chs"], origins=["official"]) == ["d", "b"]
    assert ranked(INTERSTELLAR, subs, bilingual_only=True) == ["d"]


def test_an_unnamed_chinese_half_passes_and_ranks_with_the_bilingual():
    subs = [sub("a", langs=["eng"]), sub("b", langs=["chs"]), sub("c", langs=["eng"], bilingual=True),
            sub("d", bilingual=True), sub("e", langs=["chs", "eng"], bilingual=True)]
    assert ranked(INTERSTELLAR, subs, langs=["chs"]) == ["c", "d", "e", "b"]
    assert ranked(INTERSTELLAR, subs, langs=["cht"], bilingual_only=True) == ["c", "d"]


def test_origins_are_filtered():
    subs = [sub("a", ai_translated=True), sub("b", machine_translated=True)]
    assert ranked(INTERSTELLAR, subs, origins=["official"]) == []
    assert ranked(INTERSTELLAR, subs, origins=["ai"]) == ["a"]


@pytest.mark.parametrize("video, better, worse", [
    ("Film.2012.BluRay", "Film", "Film.2012.WEB-DL"),       # another source is worse than none
    ("Film.2012.Extended.BluRay", "Film.2012.Extended.BluRay", "Film.2012.BluRay"),
    ("Film.2012.1080p", "Film.1080p", "Film.720p"),
    ("Film.2012.AMZN.WEB-DL", "Film.2012.AMZN.WEB-DL", "Film.2012.WEB-DL"),
    ("Film.2012.BluRay-GRP", "Film.2012.BluRay-GRP", "Film.2012.BluRay-X")])
def test_the_release_of_the_video_comes_first(video, better, worse):
    media = MediaContext(MOVIE, "Film", video_filename=video + ".mkv")
    assert ranked(media, [sub(worse, downloads=9), sub(better)]) == [better, worse]


def test_the_score_follows_the_order():
    media = MediaContext(TV, "Show", season=1, episode=2, video_filename="Show.S01E02.WEB-DL-G.mkv")
    subs = [sub("Show.S01E02", sid="hash", hash_match=True), sub("Show.S01E02.WEB-DL-G"),
            sub("Show.S01E02.BluRay-X"), sub("Show.Extra.S01E02.WEB-DL-G"), sub("Show.S01E01-E02"),
            sub("Show.S01"), sub("Show")]
    found = rank_subtitles(media, subs[::-1], {}, ORDER)
    assert [s.title for s in found] == [s.title for s in subs]
    scores = [s.match_score for s in found]
    assert scores == sorted(set(scores), reverse=True) and 80 <= scores[0] <= 100


def test_downloads_decide_last_and_a_repeated_entry_counts_once():
    subs = [sub("a", sid="1", downloads=1), sub("b", downloads=9), sub("c", sid="1")]
    assert ranked(INTERSTELLAR, subs) == ["b", "a"]


def test_latin_titles_come_first_for_release_names():
    assert release_titles(["鱿鱼游戏", "오징어 게임", "Squid Game"]) == ["Squid Game", "鱿鱼游戏", "오징어 게임"]
    assert is_latin("Amélie – L’été") and not is_latin("1984") and not is_latin("Привет")
