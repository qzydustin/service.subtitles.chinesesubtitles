# -*- coding: utf-8 -*-
"""Judging works and subtitles, and what external ids may say to each other."""
import pytest

from core import identity
from core.matching import belongs, episode_fit, judge_works, rank_subtitles, score_work
from core.models import (MOVIE, SCOPE_EPISODE, SCOPE_MOVIE, SCOPE_SEASON, SCOPE_SERIES,
                         SCOPE_UNKNOWN, TV, MediaContext, SubtitleCandidate, WorkCandidate)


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
    assert score_work(media, b) == 1.0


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


# ---- works ----

def test_movie_against_documentaries_and_years():
    works = [work("星际穿越 Interstellar (2014)", wid="1", year=2014),
             work("《星际穿越》中的科学 The Science of Interstellar (2014)", wid="2", year=2014)]
    chosen, choices = judge_works(INTERSTELLAR, works)
    assert chosen.provider_work_id == "1" and len(choices) == 2


def test_remakes_are_told_apart_by_year_or_asked():
    works = [work("悲惨世界 Les Misérables (2012)", wid="a", year=2012),
             work("悲惨世界 Les Misérables (1998)", wid="b", year=1998)]
    media = MediaContext(MOVIE, "悲惨世界", "Les Misérables", year=2012)
    assert judge_works(media, works)[0].provider_work_id == "a"
    chosen, choices = judge_works(MediaContext(MOVIE, "悲惨世界"), works)
    assert chosen is None and len(choices) == 2


def test_season_decides_and_missing_season_asks():
    works = [work("绝命毒师 第三季 Breaking Bad", wid="3", season=3, year=2010),
             work("绝命毒师 第四季 Breaking Bad", wid="4", season=4, year=2011),
             work("绝命毒师大电影 El Camino", wid="m", year=2019, media_type=MOVIE)]
    assert judge_works(BREAKING_BAD, works)[0].provider_work_id == "4"
    chosen, choices = judge_works(MediaContext(TV, "绝命毒师", episode=13), works)
    assert chosen is None and [w.provider_work_id for w in choices] == ["3", "4"]


def test_conflicting_id_rules_a_work_out():
    media = MediaContext(MOVIE, "Interstellar", external_ids=[eid("imdb", 816692, SCOPE_MOVIE)])
    wrong = work("Interstellar", external_ids=[eid("imdb", 5, SCOPE_MOVIE)])
    assert score_work(media, wrong) == 0.0


def test_series_link_of_unknown_scope_confirms_the_season_page():
    media = MediaContext(TV, "Totally Different", season=4, episode=13,
                         external_ids=[eid("imdb", "tt0903747", SCOPE_SERIES, source="kodi")])
    assert score_work(media, work("绝命毒师 第四季", season=4, external_ids=SUBHD_S4)) == 0.95
    assert score_work(media, work("绝命毒师 第三季", season=3, external_ids=SUBHD_S4)) == 0.0


# ---- subtitles ----

@pytest.mark.parametrize("title, fits", [
    ("Breaking.Bad.S04E13.srt", True), ("Breaking.Bad.S04.Complete", True),
    ("Breaking.Bad.S01-S05", True), ("Breaking.Bad.S04E12-E13", True), ("无标记", True),
    ("Breaking.Bad.S04E12.srt", False), ("Breaking.Bad.S03E13.srt", False),
    ("Breaking.Bad.S01-S03", False), ("Breaking.Bad.S04.OVA", False),
])
def test_episode_fit(title, fits):
    assert bool(episode_fit(BREAKING_BAD, sub(title))) is fits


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


def test_belongs_filters_text_hits():
    assert belongs(INTERSTELLAR, sub("Interstellar.2014.1080p.BluRay"))
    assert not belongs(INTERSTELLAR, sub("Interstellar.Wars.2016.1080p"))
    assert not belongs(INTERSTELLAR, sub("Gravity.2013"))
    assert belongs(INTERSTELLAR, sub("cd1.srt", work_title="Interstellar"))
    right = eid("imdb", 816692, SCOPE_MOVIE)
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
