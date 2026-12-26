# -*- coding: utf-8 -*-
"""SubHD provider. The fixtures are excerpts of pages saved on 2026-12-24."""
import os
import urllib.parse

import pytest

from core import identity
from core.http import Budget, Response
from core.models import (CHALLENGE_REQUIRED, MOVIE, OK, PARSE_ERROR, SCOPE_MOVIE, SCOPE_SEASON,
                         SCOPE_UNKNOWN, TV, ExternalId, MediaContext, ProviderError, WorkCandidate)
from core.providers import subhd
from core.providers.subhd import SubHD

SITE = "https://subhd.tv"
EPISODE = MediaContext(TV, "Breaking Bad", season=4, episode=13)
FILM = MediaContext(MOVIE, "Interstellar", year=2014)


def fixture(name):
    path = os.path.join(os.path.dirname(__file__), "fixtures", "subhd", name)
    with open(path, encoding="utf-8") as f:
        return f.read()


class FakeHttp:
    """Answers from {path: body or (status, body)} and keeps what was asked."""

    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def get(self, url):
        path = url.replace(SITE, "")
        self.calls.append(path)
        page = self.pages.get(path, (404, "Page not found"))
        status, body = page if isinstance(page, tuple) else (200, page)
        return Response(status, {}, body.encode(), url)


def provider(pages):
    site = SubHD({}, Budget(30))
    site.http = FakeHttp(pages)
    return site


# ---- search ----

EMPTY = "<h4>x 的搜索结果 共 0 条</h4>"
S4 = "/search/Breaking%20Bad%20" + urllib.parse.quote("第四季")


def results(*titles, following=None):
    rows = "".join(f'<div class="mb-4"><a href="/d/{100 + i}"><img alt="{title}"></a></div>'
                   for i, title in enumerate(titles))
    more = f'<ul class="pagination"><a href="{following}">next</a></ul>' if following else ""
    return f"<h4>搜索结果</h4>{rows}{more}"


def found(site, media, ids=()):
    """The titles on each result page."""
    return [[w.title for w in works] for works in site.discover_works(media, ids)]


def test_search_collects_works_from_rows_only():
    # its rows are subtitles: page 2 may repeat page 1, and page 3 still add a work
    base = "/search/Breaking%20Bad"
    site = provider({S4: EMPTY, base: fixture("search_tv.html"),
                     base + "/2": results("A", following=base + "/3"), base + "/3": results("A")})
    nothing, works, *more = site.discover_works(EPISODE, [])
    assert nothing == [] and [w.provider_work_id for w in works] == \
        ["25779043", "3586996", "2373195", "30372377", "4927382"]  # not a sidebar link
    assert [[w.provider_work_id for w in page] for page in more] == [["100"], ["100"]]
    assert site.http.calls == [S4, base, base + "/2", base + "/3"]
    season4 = works[4]
    assert (season4.title, season4.season, season4.media_type) == \
        ("绝命毒师 第四季 Breaking Bad", 4, TV)
    assert [(i.namespace, i.value, i.scope) for i in season4.external_ids] == \
        [("douban", "4927382", SCOPE_SEASON)]
    # a row without 第N季 states neither season nor kind
    assert (works[0].season, works[0].media_type) == (None, None)


def test_three_pages_of_a_query_and_six_of_a_search():
    pages = {f"/search/{title}{page}": results(title, following=f"/search/{title}/{number}")
             for title in "ab" for number, page in enumerate(("", "/2", "/3", "/4"), 2)}
    site = provider(pages)
    media = MediaContext(title="a", original_title="b", aliases=["c"])
    assert found(site, media) == [["a"]] * 3 + [["b"]] * 3    # and two titles at most
    assert site.http.calls == ["/search/a", "/search/a/2", "/search/a/3",
                               "/search/b", "/search/b/2", "/search/b/3"]
    assert found(site, media) == [] and len(site.http.calls) == 6


def test_the_season_is_asked_for_first():
    site = provider({S4: results("绝命毒师 第四季 Breaking Bad")})
    assert next(site.discover_works(EPISODE, []))[0].season == 4
    assert site.http.calls == [S4]      # the next page waits until it is asked for


@pytest.mark.parametrize("number, mark", [
    (1, "第一季"), (10, "第十季"), (12, "第十二季"), (20, "第二十季"), (35, "第三十五季"),
    (2019, "第2019季")])
def test_season_mark(number, mark):
    assert subhd._season_mark(number) == mark


def test_every_title_is_searched_with_and_without_the_season():
    mark = "%20" + urllib.parse.quote("第四季")
    site = provider({"/search/a" + mark: EMPTY, "/search/a": results("A 第一季"),
                     "/search/b%2Fc" + mark: results("B 第四季"), "/search/b%2Fc": EMPTY})
    media = MediaContext(TV, "a", original_title="b/c", season=4)
    assert found(site, media) == [[], ["A 第一季"], ["B 第四季"], []]


def test_a_page_without_a_season_mark_states_none():
    page = fixture("work_tv.html").replace("绝命毒师 第四季 Breaking Bad", "鬼灭之刃 锻刀村篇")
    site = provider({"/d/100": page})
    work = site.verify_work(WorkCandidate("subhd", "100"))
    assert (work.season, work.media_type) == (None, TV)
    assert {i.scope for i in work.external_ids} == {SCOPE_UNKNOWN}   # which season's is not known
    assert {s.season for s in site.search_subtitles(EPISODE, work, [])} == {None}


@pytest.mark.parametrize("second", [(503, ""), "<p>maintenance</p>"])
def test_a_failing_later_page_comes_after_the_first(second):
    pages = {"/search/a": results("A", following="/search/a/2"), "/search/a/2": second}
    pages = provider(pages).discover_works(MediaContext(title="a"), [])
    assert [w.title for w in next(pages)] == ["A"]
    with pytest.raises(ProviderError):
        next(pages)     # find_work goes on with what it has


def test_unknown_search_page_is_a_parse_error():
    with pytest.raises(ProviderError) as e:
        found(provider({"/search/a": "<p>maintenance</p>"}), MediaContext(title="a"))
    assert e.value.status == PARSE_ERROR


def test_cloudflare_points_at_the_page_it_guards():
    with pytest.raises(ProviderError) as e:
        found(provider({"/search/a": (403, "window._cf_chl_opt = {}")}), MediaContext(title="a"))
    assert (e.value.status, e.value.page_url) == (CHALLENGE_REQUIRED, SITE + "/search/a")


# ---- work page ----

def test_season_page_by_douban_id_costs_one_request():
    site = provider({"/d/4927382": fixture("work_tv.html")})
    douban = ExternalId("douban", "4927382", SCOPE_SEASON, season=4)
    work, = next(site.discover_works(EPISODE, [douban]))
    work = site.verify_work(work)
    subs = site.search_subtitles(EPISODE, work, [douban])
    assert site.http.calls == ["/d/4927382"]

    assert (work.title, work.year, work.media_type, work.season) == \
        ("绝命毒师 第四季 Breaking Bad (2011)", 2011, TV, 4)
    assert work.aliases == ["制毒师 第四季", "超越罪恶 第四季", "绝命毒师 第四季"]
    ids = {i.namespace: i for i in work.external_ids}
    assert (ids["douban"].value, ids["douban"].scope, ids["douban"].season) == \
        ("4927382", SCOPE_SEASON, 4)
    # the series' IMDb id: never the season's, never handed to other sites
    assert (ids["imdb"].value, ids["imdb"].scope) == ("tt0903747", SCOPE_UNKNOWN)
    assert identity.shareable(work.external_ids, EPISODE) == [ids["douban"]]

    assert [(s.provider_subtitle_id, s.episode, s.is_pack) for s in subs] == \
        [("UK4z0L", 13, False), ("bqPkmZ", 12, False), ("86Cx2R", None, True),
         ("s6qY98", None, True)]
    single, pack = subs[0], subs[2]
    assert {s.season for s in subs} == {None}     # that is the page's, which work.season has
    assert (single.title, single.langs, single.bilingual, single.formats) == \
        ("Breaking.Bad.S04E13.1080p.BluRay.REMUX.AVC.DTS-HD.MA.5.1-NOGRP[rartv]",
         ["chs", "eng"], True, ["sup"])
    assert (single.group, single.origins, single.downloads) == ("kevin_sy", [], 2553)
    assert (pack.group, pack.origins, pack.downloads) == ("YYeTs字幕组", ["original"], 21171)
    assert (single.download_ref, single.page_url) == ("UK4z0L", SITE + "/a/UK4z0L")


def test_movie_page():
    site = provider({"/d/1889243": fixture("work_movie.html")})
    work, = next(site.discover_works(FILM, [ExternalId("douban", "1889243", SCOPE_MOVIE)]))
    assert (work.title, work.year, work.media_type, work.season) == \
        ("星际穿越 Interstellar (2014)", 2014, MOVIE, None)
    assert work.aliases == ["星际启示录(港)", "星际效应(台)", "星际空间", "星际之间", "星际远航",
                            "星际", "Flora's Letter"]
    assert {(i.value, i.scope) for i in work.external_ids} == \
        {("1889243", SCOPE_MOVIE), ("tt0816692", SCOPE_MOVIE)}
    subs = site.search_subtitles(FILM, work, [])
    assert [(s.provider_subtitle_id, s.episode, s.is_pack) for s in subs] == \
        [("setAL8", None, None), ("gXILlH", None, None), ("Cm0tsS", None, None)]
    assert (subs[2].origins, subs[2].formats) == (["official"], ["ass"])


def test_unknown_douban_id_falls_back_to_the_search():
    site = provider({S4: EMPTY, "/search/Breaking%20Bad": EMPTY})
    assert found(site, EPISODE, [ExternalId("douban", "9", SCOPE_SEASON, season=4)]) == [[], []]
    assert site.http.calls == ["/d/9", S4, "/search/Breaking%20Bad"]


def test_work_without_subtitles():
    head = "<h1>绝命毒师 第四季</h1><div><span>电视</span></div>"
    work = WorkCandidate("subhd", "1")
    assert provider({"/d/1": head}).search_subtitles(EPISODE, work, []) == []
    with pytest.raises(ProviderError) as e:     # rows in an unknown layout are not "none"
        provider({"/d/1": head + '<a class="link-dark" href="/a/x">x</a>'}).search_subtitles(
            EPISODE, work, [])
    assert e.value.status == PARSE_ERROR


# ---- download and health ----

def test_a_download_is_handed_to_a_person_at_once():
    site = provider({})
    with pytest.raises(ProviderError) as e:
        site.download("abc")
    assert (e.value.status, e.value.page_url) == (CHALLENGE_REQUIRED, SITE + "/a/abc")
    assert site.http.calls == []


def test_health_checks_search_and_page():
    site = provider({"/search/Interstellar": results("星际穿越"),
                     "/d/1889243": fixture("work_movie.html")})
    assert [(s.stage, s.status) for s in site.health_check()] == [("search", OK), ("detail", OK)]


def test_the_client_is_polite_and_patient():
    http = SubHD({"timeout": 30}, Budget(1)).http
    assert (http.interval, http.timeout) == (0.5, 30)


# ---- live ----

@pytest.fixture
def live():
    site = SubHD({"timeout": 20}, Budget(120), log=print)
    site.http.interval = 2.5
    return site


@pytest.mark.live
def test_live_interstellar(live):
    film = next(w for works in live.discover_works(FILM, []) for w in works if w.provider_work_id == "1889243")
    film = live.verify_work(film)
    assert ("imdb", "tt0816692", SCOPE_MOVIE) in \
        [(i.namespace, i.value, i.scope) for i in film.external_ids]
    assert live.search_subtitles(FILM, film, [])


@pytest.mark.live
def test_live_breaking_bad_s04e13(live):
    season = next(w for works in live.discover_works(EPISODE, []) for w in works if w.season == 4)
    assert season.provider_work_id == "4927382"
    subs = live.search_subtitles(EPISODE, season, [])
    assert {s.is_pack for s in subs} == {True, False}
    assert any(s.episode == 13 for s in subs)
    shared = identity.shareable(season.external_ids, EPISODE)
    assert [(i.namespace, i.value) for i in shared] == [("douban", "4927382")]


@pytest.mark.live
def test_live_health(live):
    steps = live.health_check()
    print(steps)
    assert [s.status for s in steps] == [OK, OK]
