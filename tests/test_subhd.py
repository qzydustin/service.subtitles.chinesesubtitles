# -*- coding: utf-8 -*-
"""SubHD provider. The fixtures are excerpts of pages saved on 2026-12-24."""
import json
import os
import urllib.parse

import pytest

from core import identity
from core.http import Budget, Response
from core.models import (CHALLENGE_REQUIRED, DOWNLOAD_UNAVAILABLE, MOVIE, NETWORK_ERROR, OK,
                         PARSE_ERROR, RATE_LIMITED, SCOPE_MOVIE, SCOPE_SEASON, SCOPE_UNKNOWN, TV,
                         ExternalId, MediaContext, ProviderError, WorkCandidate)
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

    def get(self, url, **kwargs):
        return self._answer(url)

    def post(self, url, json=None, **kwargs):
        return self._answer(url)

    def _answer(self, url):
        path = url.replace(SITE, "")
        self.calls.append(path)
        page = self.pages.get(path, (404, "Page not found"))
        status, body = page if isinstance(page, tuple) else (200, page)
        if isinstance(body, dict):
            body = json.dumps(body)
        return Response(status, {}, body if isinstance(body, bytes) else body.encode(), url)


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


def found(site, media):
    return [w.title for w in site.discover_works(media, [])]


def test_search_collects_works_from_rows_only():
    # page 2 repeats page 1 and season 4 is there, so page 3 is not asked for
    site = provider({S4: EMPTY, "/search/Breaking%20Bad": fixture("search_tv.html"),
                     "/search/Breaking%20Bad/2": fixture("search_tv.html")})
    works = site.discover_works(EPISODE, [])
    assert [w.provider_work_id for w in works] == \
        ["25779043", "3586996", "2373195", "30372377", "4927382"]    # not 6952149, a sidebar link
    assert site.http.calls == [S4, "/search/Breaking%20Bad", "/search/Breaking%20Bad/2"]
    season4 = works[-1]
    assert (season4.title, season4.season, season4.media_type) == \
        ("绝命毒师 第四季 Breaking Bad", 4, TV)
    assert [(i.namespace, i.value, i.scope) for i in season4.external_ids] == \
        [("douban", "4927382", SCOPE_SEASON)]
    assert (works[0].season, works[0].media_type) == (1, None)    # no 第N季 on the row


def test_search_stops_after_three_pages():
    def page(n):
        return (f'<h4>搜索结果</h4><div class="mb-4"><a href="/d/{n}"><img alt="W{n}"></a></div>'
                f'<ul class="pagination"><a href="/search/a/{n + 1}">{n + 1}</a></ul>')
    site = provider({"/search/a": page(1), **{f"/search/a/{n}": page(n) for n in range(2, 6)}})
    assert len(site.discover_works(MediaContext(title="a"), [])) == 3
    assert len(site.http.calls) == 3


def test_the_season_is_asked_for_first():
    site = provider({S4: results("绝命毒师 第四季 Breaking Bad")})
    assert found(site, EPISODE) == ["绝命毒师 第四季 Breaking Bad"]
    assert site.http.calls == [S4]


@pytest.mark.parametrize("number, mark", [
    (1, "第一季"), (10, "第十季"), (12, "第十二季"), (20, "第二十季"), (35, "第三十五季"),
    (2019, "第2019季")])
def test_season_mark(number, mark):
    assert subhd._season_mark(number) == mark


def test_search_goes_on_until_the_season_is_listed():
    # a page that adds nothing new does not end it
    site = provider({S4: EMPTY,
                     "/search/Breaking%20Bad": results("A 第一季", following="/search/x/2"),
                     "/search/x/2": results("A 第一季", following="/search/x/3"),
                     "/search/x/3": results("A 第一季", "A 第四季")})
    assert found(site, EPISODE) == ["A 第一季", "A 第四季"]


def test_the_second_title_is_tried_when_the_first_lacks_the_season():
    media = MediaContext(TV, "a", original_title="b", season=4)
    mark = "%20" + urllib.parse.quote("第四季")
    site = provider({"/search/a" + mark: EMPTY, "/search/a": results("A 第一季"),
                     "/search/b" + mark: results("B 第四季")})
    assert found(site, media) == ["B 第四季"]


def test_a_series_without_a_season_mark_is_its_first_season():
    title = "鱿鱼游戏 Squid Game"
    page = fixture("work_tv.html").replace("绝命毒师 第四季 Breaking Bad", title)
    later = MediaContext(TV, "鱿鱼游戏", season=3, episode=1)
    first = MediaContext(TV, "鱿鱼游戏", season=1, episode=1)
    base = "/search/" + urllib.parse.quote("鱿鱼游戏")
    pages = {base + "%20" + urllib.parse.quote(mark): EMPTY for mark in ("第一季", "第三季")}
    pages.update({base: results(title), "/d/100": page})
    assert found(provider(pages), later) == []
    work, = provider(pages).discover_works(first, [])
    assert (work.season, provider(pages).verify_work(work).season) == (1, 1)


@pytest.mark.parametrize("second", [(503, ""), "<p>maintenance</p>"])
def test_a_failing_later_page_keeps_the_first(second):
    pages = {"/search/a": results("A 第一季", following="/search/a/2"), "/search/a/2": second}
    assert found(provider(pages), MediaContext(title="a")) == ["A 第一季"]
    # ... but not when the wanted season was not among them
    pages["/search/a%20" + urllib.parse.quote("第四季")] = EMPTY
    with pytest.raises(ProviderError) as e:
        found(provider(pages), MediaContext(TV, "a", season=4))
    assert e.value.status in (NETWORK_ERROR, PARSE_ERROR)


def test_search_tries_two_titles_at_most():
    site = provider({"/search/a": EMPTY, "/search/b%2Fc": EMPTY})
    media = MediaContext(title="a", original_title="b/c", aliases=["d"])
    assert site.discover_works(media, []) == []
    assert site.http.calls == ["/search/a", "/search/b%2Fc"]


def test_unknown_search_page_is_a_parse_error():
    with pytest.raises(ProviderError) as e:
        provider({"/search/a": "<p>maintenance</p>"}).discover_works(MediaContext(title="a"), [])
    assert e.value.status == PARSE_ERROR


# ---- work page ----

def test_season_page_by_douban_id_costs_one_request():
    site = provider({"/d/4927382": fixture("work_tv.html")})
    douban = ExternalId("douban", "4927382", SCOPE_SEASON, season=4, confidence=0.9)
    work, = site.discover_works(EPISODE, [douban])
    work = site.verify_work(work)
    subs = site.search_subtitles(EPISODE, work, [douban])
    assert site.http.calls == ["/d/4927382"]

    assert (work.title, work.year, work.media_type, work.season) == \
        ("绝命毒师 第四季 Breaking Bad", 2011, TV, 4)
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
    assert (single.title, single.season, single.langs, single.bilingual, single.formats) == \
        ("Breaking.Bad.S04E13.1080p.BluRay.REMUX.AVC.DTS-HD.MA.5.1-NOGRP[rartv]", 4,
         ["chs", "eng"], True, ["sup"])
    assert (single.group, single.origins, single.downloads) == ("kevin_sy", [], 2553)
    assert (pack.group, pack.origins, pack.downloads) == ("YYeTs字幕组", ["original"], 21171)
    assert (single.download_ref, single.page_url) == ("UK4z0L", SITE + "/a/UK4z0L")


def test_movie_page():
    site = provider({"/d/1889243": fixture("work_movie.html")})
    work, = site.discover_works(FILM, [ExternalId("douban", "1889243", SCOPE_MOVIE)])
    assert (work.title, work.year, work.media_type, work.season) == \
        ("星际穿越 Interstellar", 2014, MOVIE, None)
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
    assert site.discover_works(EPISODE, [ExternalId("douban", "9", SCOPE_SEASON, season=4)]) == []
    assert site.http.calls == ["/d/9", S4, "/search/Breaking%20Bad"]


def test_work_without_subtitles():
    head = "<h1>绝命毒师 第四季</h1><div><span>电视</span></div>"
    work = WorkCandidate("subhd", "1")
    assert provider({"/d/1": head}).search_subtitles(EPISODE, work, []) == []
    with pytest.raises(ProviderError) as e:     # rows in an unknown layout are not "none"
        provider({"/d/1": head + '<a class="link-dark" href="/a/x">x</a>'}).search_subtitles(
            EPISODE, work, [])
    assert e.value.status == PARSE_ERROR


# ---- download ----

def gates(wechat=None, turnstile=None):
    """The /down page's script: its text names Turnstile whether it is wanted or not."""
    return (f"<script>\n const turnstileConfig = {json.dumps(turnstile)};\n"
            f" const wechatConfig = {json.dumps(wechat)};\n"
            ' script.src = "https://challenges.cloudflare.com/turnstile/v0/api.js";</script>'
            )


def flow(down=gates(), reply=None, prepare=None, detail="人机验证 for the preview"):
    return provider({"/a/abc": detail,
                     "/api/sub/prepare-download": prepare or {"success": True, "url": "/down/abc"},
                     "/down/abc": down, "/api/sub/down": reply or {},
                     "/files/x.srt?key=1": b"1\n"})


def failure(site):
    with pytest.raises(ProviderError) as e:
        site.download("abc")
    return e.value


@pytest.fixture(autouse=True)
def phoenix(monkeypatch):
    local_time(monkeypatch, -7)


def local_time(monkeypatch, hours):
    class Now:
        tm_gmtoff = hours * 3600
    monkeypatch.setattr(subhd.time, "localtime", lambda: Now)


def test_download():
    site = flow(gates({"required": False}, {"required": False}),
                {"success": True, "pass": True, "url": "/files/x.srt?key=1"})
    got = site.download("abc")
    assert (got.filename, got.data) == ("x.srt", b"1\n")
    assert site.http.calls == ["/a/abc", "/api/sub/prepare-download", "/down/abc",
                               "/api/sub/down", "/files/x.srt?key=1"]


@pytest.mark.parametrize("down", [
    gates(turnstile={"required": True}), gates(wechat={"required": True}),
    (403, "<script>window._cf_chl_opt = {}</script>")])
def test_requested_verification_ends_the_download(down):
    site = flow(down)
    error = failure(site)
    assert (error.status, error.page_url) == (CHALLENGE_REQUIRED, SITE + "/a/abc")
    assert "/api/sub/down" not in site.http.calls


def test_an_unreadable_gate_leaves_it_to_the_final_call(monkeypatch):
    down = "const turnstileConfig = {required: true};\nconst wechatConfig = {required: true};"
    site = flow(down, {"success": False, "turnstileRequired": True})
    error = failure(site)
    assert (error.status, error.page_url) == (CHALLENGE_REQUIRED, SITE + "/a/abc")
    assert site.http.calls[-1] == "/api/sub/down"
    local_time(monkeypatch, 8)      # the WeChat rule for Chinese time zones still holds
    site = flow(down)
    assert failure(site).status == CHALLENGE_REQUIRED
    assert "/api/sub/down" not in site.http.calls


def test_wechat_check_applies_in_chinese_time_zones(monkeypatch):
    local_time(monkeypatch, 8)
    assert failure(flow(gates(wechat={"required": False}))).status == CHALLENGE_REQUIRED


@pytest.mark.parametrize("reply, status", [
    ((403, {"success": False, "turnstileRequired": True, "msg": "请先完成人机验证"}),
     CHALLENGE_REQUIRED),
    ({"success": False, "wechatRequired": True}, CHALLENGE_REQUIRED),
    ({"success": True, "pass": False, "msg": "下载频率过高，请不要再试"}, RATE_LIMITED),
    ((429, {"success": False, "dailyLimitReached": True, "msg": "请明天再来"}), RATE_LIMITED),
    ({"success": False, "msg": "该字幕下载次数较多，请完成人机验证"}, CHALLENGE_REQUIRED),
    ({"success": False, "msg": "文件不存在"}, DOWNLOAD_UNAVAILABLE),
    ((403, "Forbidden"), DOWNLOAD_UNAVAILABLE)])
def test_refused_downloads(reply, status):
    site = flow(reply=reply)
    error = failure(site)
    assert error.status == status
    assert site.http.calls.count("/api/sub/down") == 1
    body = reply[1] if isinstance(reply, tuple) else reply
    if status == RATE_LIMITED:
        assert error.reason == body["msg"]


def test_plain_403_is_not_a_challenge():
    assert failure(flow(detail=(403, "Forbidden"))).status == DOWNLOAD_UNAVAILABLE
    assert failure(flow(down=(403, "下载页面已失效"))).status == DOWNLOAD_UNAVAILABLE


# ---- live ----

@pytest.fixture
def live():
    site = SubHD({"timeout": 20}, Budget(120), log=print)
    site.http.interval = 2.5
    return site


@pytest.mark.live
def test_live_interstellar(live):
    film = next(w for w in live.discover_works(FILM, []) if w.provider_work_id == "1889243")
    film = live.verify_work(film)
    assert ("imdb", "tt0816692", SCOPE_MOVIE) in \
        [(i.namespace, i.value, i.scope) for i in film.external_ids]
    assert live.search_subtitles(FILM, film, [])


@pytest.mark.live
def test_live_breaking_bad_s04e13(live):
    season = next(w for w in live.discover_works(EPISODE, []) if w.season == 4)
    assert season.provider_work_id == "4927382"
    subs = live.search_subtitles(EPISODE, season, [])
    assert {s.is_pack for s in subs} == {True, False}
    assert any(s.episode == 13 for s in subs)
    shared = identity.shareable(season.external_ids, EPISODE)
    assert [(i.namespace, i.value) for i in shared] == [("douban", "4927382")]


@pytest.mark.live
def test_live_download(live):
    """Either a file or a named refusal; which one is printed."""
    try:
        got = live.download("Cm0tsS")
        print("downloaded", got.filename, len(got.data))
        assert got.data
    except ProviderError as e:
        print("refused:", e, e.page_url)
        assert e.status in (CHALLENGE_REQUIRED, RATE_LIMITED)


@pytest.mark.live
def test_live_health(live):
    steps = {s.stage: s for s in live.health_check()}
    print(steps)
    assert steps["search"].status == steps["detail"].status == OK
    assert steps["download"].status in (OK, CHALLENGE_REQUIRED, RATE_LIMITED)
