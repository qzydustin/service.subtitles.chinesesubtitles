# -*- coding: utf-8 -*-
"""Zimuku provider: page parsing, query ladder, firewall loop and download, offline;
the same steps against the real site with --live."""
import os
import urllib.parse

import pytest
from .test_captcha_solvers import bmp_with_digits

from core.http import Budget, Response, filename_from_headers
from core.identity import shareable
from core.models import (AUTH_FAILED, CHALLENGE_REQUIRED, DOWNLOAD_UNAVAILABLE, MOVIE,
                         NETWORK_ERROR, OK, PARSE_ERROR, SCOPE_MOVIE, SCOPE_SEASON, SCOPE_UNKNOWN,
                         TIMEOUT, TV, MediaContext, ProviderError, WorkCandidate)
from core.providers.zimuku import Zimuku, ZimukuSolver, _count, _flag, _is_page

SITE = "https://zimuku.org"
FORM = '<input type="text" name="q">'
CHALLENGE = ('<script>function stringToHex(str){}</script>'
             '<img class="verifyimg" src="data:image/bmp;base64,'
             + bmp_with_digits([(0, range(8))]) + '">')


class FakeHttp:
    """Answers GETs from {url: body, (status, body, headers) or an exception};
    a list is consumed one answer per request."""

    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def get(self, url, params=None, headers=None, max_bytes=None):
        self.calls.append((url, params, headers))
        answer = self.pages.get(url, (404, "<html>404</html>")) if not params else ""
        if isinstance(answer, list):
            answer = answer.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if not isinstance(answer, tuple):
            answer = (200, answer)
        status, body, head = (answer + ({},))[:3]
        return Response(status, head, body if isinstance(body, bytes) else body.encode(), url)

    @property
    def urls(self):
        return [url for url, _, _ in self.calls]


def make(pages):
    provider = Zimuku({}, Budget(30))
    provider.http = FakeHttp(pages)
    return provider


def fixture(name):
    with open(os.path.join(os.path.dirname(__file__), "fixtures", "zimuku", name),
              encoding="utf-8") as f:
        return f.read()


def item(sid, title, href="/subs/{}.html"):
    return ('<div class="item"><div class="title"><p class="tt clearfix">'
            f'<a href="{href.format(sid)}"><b>{title}</b></a></p></div></div>')


class SearchHttp(FakeHttp):
    """Serves one page of items per query and records the queries."""

    def __init__(self, results):
        super().__init__({})
        self.results, self.queries = results, []

    def get(self, url, **kwargs):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        assert query["chost"] == ["zimuku.org"]
        self.queries.append(query["q"][0])
        self.pages = {url: FORM + self.results.get(query["q"][0], "")}
        return super().get(url, **kwargs)


def search(media, results):
    """(the works on each result page, the queries)."""
    provider = make({})
    provider.http = SearchHttp(results)
    return list(provider.discover_works(media, [])), provider.http.queries


# ---- discovery ----

def test_ladder_goes_from_precise_to_loose():
    media = MediaContext(MOVIE, "小丑回魂", "It", year=2017)
    lists, queries = search(media, {"It": item(5, "小丑回魂 It (2017)")})
    assert queries == ["小丑回魂 It 2017", "小丑回魂 It", "小丑回魂", "It"]
    assert [[(w.provider_work_id, w.year, w.season, w.media_type) for w in works]
            for works in lists] == [[], [], [], [("5", 2017, None, None)]]
    many = MediaContext(MOVIE, "a", "b", year=2000, aliases=list("cdef"))
    assert search(many, {})[1] == ["a b 2000", "a b", "a", "b"]


def test_the_season_of_a_row_is_what_it_states():
    media = MediaContext(TV, "黑帮领地", "MobLand", season=2, episode=1)
    second = item(2, "黑帮领地 第二季 MobLand Season 2 (2026)", "//zimuku.org/subs/{}.html")
    lists, queries = search(media, {
        "黑帮领地 MobLand": item(1, "黑帮领地 MobLand (2025)") + second})
    assert [(w.provider_work_id, w.season, w.media_type) for w in lists[0]] == \
        [("1", None, None), ("2", 2, TV)]
    assert not any("季" in q or "S02" in q for q in queries)    # it matches other seasons too


def page(number, following=None):
    """A result page with a work of its own and one that they all repeat."""
    more = f'<a href="/search?q=x&chost=zimuku.org&p={following}">next</a>' if following else ""
    return FORM + item(number, f"Show {number}") + item(0, "Show 0") + more


QUERY = f"{SITE}/search?q=x&chost=zimuku.org"


def ids(pages):
    return [[w.provider_work_id for w in works] for works in pages]


def test_search_follows_the_pages_that_are_linked():
    provider = make({QUERY: page(1, 2), QUERY + "&p=2": page(2)})
    assert ids(provider._search("x")) == [["1", "0"], ["2", "0"]]
    assert provider.http.urls == [QUERY, QUERY + "&p=2"]
    provider = make({QUERY: page(1, 2)})
    assert ids([next(provider._search("x"))]) == [["1", "0"]]
    assert provider.http.urls == [QUERY]        # the next page waits until it is asked for


def test_three_pages_of_a_query_and_six_of_a_search():
    provider = make({QUERY: page(1, 2), **{f"{QUERY}&p={n}": page(n, n + 1) for n in (2, 3, 4)}})
    assert [len(list(provider._search("x"))) for _ in range(3)] == [3, 3, 0]
    assert len(provider.http.calls) == 6


@pytest.mark.parametrize("second", [(502, "bad gateway"), "<p>maintenance</p>"])
def test_a_failing_later_page_comes_after_the_first(second):
    pages = make({QUERY: page(1, 2), QUERY + "&p=2": second})._search("x")
    assert ids([next(pages)]) == [["1", "0"]]
    with pytest.raises(ProviderError):
        next(pages)     # find_work goes on with what it has


def test_an_unknown_search_page_is_not_no_results():
    assert list(make({QUERY: FORM})._search("x")) == [[]]
    with pytest.raises(ProviderError) as e:
        next(make({QUERY: "<p>maintenance</p>"})._search("x"))
    assert e.value.status == PARSE_ERROR


def test_a_later_season_is_not_searched_with_the_year_of_the_first():
    first, second = (MediaContext(TV, "a", year=2008, season=n) for n in (1, 2))
    assert search(first, {})[1] == ["a 2008", "a"] and search(second, {})[1] == ["a"]


# ---- work page ----

WORK_URL = f"{SITE}/subs/27246.html"


def test_season_page_ids_keep_their_scope():
    provider = make({WORK_URL: fixture("work_tv.html")})
    listed = WorkCandidate("zimuku", "27246", "绝命毒师 第四季 Breaking Bad")
    work = provider.verify_work(listed)
    assert (work.year, work.season, work.media_type) == (2011, 4, TV)
    assert work.aliases == ["制毒师", "超越善恶"]
    ids = {(e.namespace, e.value): (e.scope, e.season) for e in work.external_ids}
    assert ids == {("douban", "4927382"): (SCOPE_SEASON, 4),
                   ("imdb", "tt1683084"): (SCOPE_UNKNOWN, None)}
    media = MediaContext(TV, "Breaking Bad", season=4, episode=13)
    provider.search_subtitles(media, work, [])
    assert [e.value for e in shareable(work.external_ids, media)] == ["4927382"]
    assert provider.http.urls == [WORK_URL], "one fetch serves both steps"


def test_rows():
    provider = make({WORK_URL: fixture("work_tv.html")})
    media = MediaContext(TV, "Breaking Bad", season=4, episode=13)
    episode, pack, stray = provider.search_subtitles(
        media, WorkCandidate("zimuku", "27246", season=4, media_type=TV), [])
    assert (episode.title, episode.download_ref, episode.page_url) == (
        "Breaking.Bad.S04E13.720p.HDTV.chs&eng.rar", "101", f"{SITE}/detail/101.html")
    assert (episode.langs, episode.bilingual) == (["chs", "eng"], True)
    assert (episode.formats, episode.group, episode.downloads) == (
        ["srt", "ass", "ssa"], "YYeTs字幕组", 11000)
    assert (pack.langs, pack.bilingual, pack.formats, pack.group) == (["cht"], False, [], "")
    assert pack.downloads == 1464 and pack.season is None     # work.season has the page's
    assert (stray.langs, stray.bilingual, stray.downloads) == ([], None, None)


def test_a_chosen_film_gives_its_ids_the_film_scope():
    page = ('<h1>星际穿越 Interstellar (2014) 字幕下载</h1><div class="subs box clearfix"></div>'
            '<a href="https://movie.douban.com/subject/1889243/"></a>'
            '<a href="http://www.imdb.com/title/tt0816692/"></a>')
    provider = make({f"{SITE}/subs/32225.html": page})
    work = provider.verify_work(WorkCandidate("zimuku", "32225", "星际穿越 Interstellar (2014)"))
    assert work.media_type is None and {e.scope for e in work.external_ids} == {SCOPE_UNKNOWN}
    assert provider.search_subtitles(MediaContext(MOVIE, "Interstellar"), work, []) == []
    assert {(e.value, e.scope) for e in work.external_ids} == {
        ("1889243", SCOPE_MOVIE), ("tt0816692", SCOPE_MOVIE)}


def test_unknown_work_page_is_a_parse_error():
    with pytest.raises(ProviderError) as e:
        make({WORK_URL: "<html>?</html>"}).verify_work(WorkCandidate("zimuku", "27246"))
    assert e.value.status == PARSE_ERROR


@pytest.mark.parametrize("attrs, text", [
    ({"title": "", "alt": "a", "data-original-title": "简体中文"}, "简体中文"),
    ({"title": "", "alt": "繁體中文"}, "繁體中文"),
    ({"title": "English字幕", "alt": ""}, "English字幕"),
    ({"src": "/images/v2/flag/jollyroger.gif", "title": ""}, "双语"),
    ({"src": "/images/v2/flag/other.gif"}, "")])
def test_language_icon(attrs, text):
    assert _flag(attrs) == text


def test_count():
    assert [_count(t) for t in ("9411", "1.1万", " 5.2万 ", "", "—")] == [
        9411, 11000, 52000, None, None]


# ---- firewall ----

@pytest.mark.parametrize("digit, dark, shift", [
    ("1", ((7, 8), (10, 20)), -1), ("4", ((12, 8), (12, 19)), 1)])
def test_a_one_or_a_four_moves_the_digits_after_it(monkeypatch, digit, dark, shift):
    solver, seen = ZimukuSolver(bmp_with_digits([(0, (2, 5))])), []
    monkeypatch.setattr(solver, "_is_foreground", lambda x, y: seen.append(x)
                        or (x, y) in dark)
    assert solver.recognize()[0] == digit and seen[9] == solver.CHAR_WIDTH + 10 + shift


def test_requests_are_spaced():
    assert Zimuku({}, Budget(1)).http.interval == 0.5


def test_challenge_is_answered_and_the_page_read_again():
    provider = make({WORK_URL: [(404, CHALLENGE), fixture("work_tv.html")]})
    assert provider.verify_work(WorkCandidate("zimuku", "27246")).season == 4
    answer = provider.http.calls[1]
    assert answer[0] == WORK_URL
    assert bytes.fromhex(answer[1]["security_verify_img"]).decode().startswith("0")


def test_the_page_that_reloads_itself_is_followed():
    """No image: its script only sends the screen size along."""
    provider = make({WORK_URL: [(404, "<script>function stringToHex(str){}</script>"),
                                fixture("work_tv.html")]})
    assert provider.verify_work(WorkCandidate("zimuku", "27246")).season == 4
    assert provider.http.calls[1][1] == {"security_verify_data": b"1920,1080".hex()}


def test_challenge_stops_after_three_answers():
    detail = f"{SITE}/detail/7.html"
    provider = make({detail: (404, CHALLENGE)})
    with pytest.raises(ProviderError) as e:
        provider.download("7")
    assert (e.value.status, e.value.page_url) == (CHALLENGE_REQUIRED, detail)
    assert sum(1 for _, params, _ in provider.http.calls if params) == 3


@pytest.mark.parametrize("page", [
    '<img class="verifyimg" src="/other.png">',
    '<img class="verifyimg" src="data:image/bmp;base64,Qk0=">'])
def test_an_unreadable_challenge_is_not_answered(page):
    provider = make({WORK_URL: page})
    with pytest.raises(ProviderError) as e:
        provider.verify_work(WorkCandidate("zimuku", "27246"))
    assert e.value.status == CHALLENGE_REQUIRED and len(provider.http.calls) == 1


# ---- download ----

DETAIL, DLD = f"{SITE}/detail/7.html", f"{SITE}/dld/7.html"
# no a#down1; an ad link comes first
DETAIL_PAGE = ('<ul><li class="li dlsub"><a rel="nofollow" href="https://ad.example/">ad</a>'
               '<a rel="nofollow" href="//zimuku.org/dld/7.html">下载字幕</a></li></ul>')
LINES = [f"{SITE}/download/token/svr/{n}" for n in ("dx1", "dx2", "lt1", "lt2", "bk1")]
DLD_PAGE = ('<div class="down clearfix"><a href="http://pianyuan.la">ad</a>'
            '<a rel="nofollow" href="https://ad.example/">ad</a>'
            + "".join(f'<a rel="nofollow" href="{u[len(SITE):]}">x</a>' for u in LINES) + "</div>")
SRT = b"1\n00:00:01,000 --> 00:00:02,000\nHi\n"
HTML_TYPE = {"Content-Type": "text/html; charset=utf-8"}


def lines(*answers):
    return make({DETAIL: DETAIL_PAGE, DLD: DLD_PAGE, **dict(zip(LINES, answers))})


def test_download_skips_pages_and_takes_a_small_file():
    provider = lines((200, "<html>busy</html>", HTML_TYPE), (200, '{"status":0}'),
                     (200, SRT, {"Content-Disposition": 'attachment; filename="a.srt"'}))
    got = provider.download("7")
    assert (got.filename, got.data) == ("a.srt", SRT)
    assert provider.http.urls == [DETAIL, DLD, *LINES[:3]]
    assert [h and h["Referer"] for _, _, h in provider.http.calls] == [None, DETAIL, DLD, DLD, DLD]


def test_a_file_called_html_is_still_a_file():
    assert lines((200, SRT, HTML_TYPE)).download("7").data == SRT


def test_download_survives_a_dead_line():
    provider = lines(ProviderError(TIMEOUT), (502, "bad gateway"), (200, SRT))
    assert provider.download("7").data == SRT


@pytest.mark.parametrize("answers, status", [
    ([(200, "<!DOCTYPE html>")] * 5, DOWNLOAD_UNAVAILABLE),
    ([(200, b"")] * 5, DOWNLOAD_UNAVAILABLE),
    ([(500, "")] * 5, NETWORK_ERROR),
    ([(401, "")] * 5, AUTH_FAILED)])
def test_download_gives_up_after_the_last_line(answers, status):
    provider = lines(*answers)
    with pytest.raises(ProviderError) as e:
        provider.download("7")
    assert e.value.status == status and len(provider.http.calls) <= 2 + len(LINES)


def test_download_challenge_on_a_line_points_at_the_detail_page():
    provider = lines((404, "<script>stringToHex(1)</script>"))
    with pytest.raises(ProviderError) as e:
        provider.download("7")
    assert (e.value.status, e.value.page_url) == (CHALLENGE_REQUIRED, DETAIL)


def test_microdvd_is_a_file():
    assert not _is_page(Response(200, {}, b"{1}{25}Hello", ""))


def test_a_line_that_limits_requests_is_passed_over():
    provider = lines((429, ""), (200, SRT))
    assert provider.download("7").data == SRT


def test_names_of_downloaded_files():
    named = filename_from_headers
    assert named('attachment; filename="a.srt"') == "a.srt"
    assert named("attachment; filename*=UTF-8''%E4%B8%AD.srt") == "中.srt"
    latin1 = 'attachment; filename="' + "猫眼.rar".encode("utf-8").decode("latin-1") + '"'
    assert named(latin1) == "猫眼.rar"
    assert named('attachment; filename="caf\xe9.srt"') == "caf\xe9.srt"
    assert named(None, url="http://x/y/sub.zip") == "sub.zip" and named(None) is None
    assert named(None, url="http://x/", default="f.bin") == "f.bin"


# ---- health ----

def test_health_check_fetches_no_file():
    provider = make({f"{SITE}/search?q=Interstellar&chost=zimuku.org": item(32225, "Interstellar"),
                     f"{SITE}/subs/32225.html": fixture("work_tv.html"),
                     f"{SITE}/detail/13028.html": DETAIL_PAGE, DLD: DLD_PAGE})
    assert [(s.stage, s.status) for s in provider.health_check()] == [
        ("search", OK), ("detail", OK), ("download", OK)]
    assert not set(provider.http.urls) & set(LINES)


# ---- live ----

@pytest.fixture
def live():
    provider = Zimuku({}, Budget(60), log=print)
    provider.http.interval = 2
    return provider


@pytest.mark.live
def test_live_season_search_page_and_rows(live):
    media = MediaContext(TV, "绝命毒师", "Breaking Bad", year=2008, season=4, episode=13)
    work = next(w for works in live.discover_works(media, []) for w in works if w.season == 4)
    work = live.verify_work(work)
    subs = live.search_subtitles(media, work, [])
    print(work, len(subs), subs[0])
    assert ("douban", "4927382", SCOPE_SEASON) in {
        (e.namespace, e.value, e.scope) for e in work.external_ids}
    assert all(e.scope == SCOPE_UNKNOWN for e in work.external_ids if e.namespace == "imdb")
    assert subs and any(s.langs for s in subs)


@pytest.mark.live
def test_live_download(live):
    got = live.download("13028")
    print(got.filename, len(got.data), got.data[:8])
    assert got.data


@pytest.mark.live
def test_live_health(live):
    steps = live.health_check()
    print(steps)
    assert all(s.status == OK for s in steps)
