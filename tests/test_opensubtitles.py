# -*- coding: utf-8 -*-
"""OpenSubtitles provider. Fixtures: a reply excerpt recorded in the requirements (movie) and the
official OpenAPI example (episode), 2026-12-24."""
import json
import os
import time

import pytest

from core.http import Budget, Response
from core.identity import make_id
from core.models import (AUTH_FAILED, DOWNLOAD_UNAVAILABLE, MOVIE, NETWORK_ERROR, OK, PARSE_ERROR,
                         RATE_LIMITED, TV, MediaContext, ProviderError)
from core.providers import opensubtitles
from core.providers.opensubtitles import OpenSubtitles

HERE = os.path.join(os.path.dirname(__file__), "fixtures", "opensubtitles")
API = "https://api.opensubtitles.com/api/v1"
LANGS = "languages=ze,zh-ca,zh-cn,zh-tw"
MOVIE_MEDIA = MediaContext(media_type=MOVIE, title="星际穿越", original_title="Interstellar",
                           year=2014, video_filename="Interstellar.mkv")
EPISODE = MediaContext(media_type=TV, title="Breaking Bad", year=2008, season=4, episode=13)
MOVIE_IMDB = make_id("imdb", "tt0816692", scope="movie")
MOVIE_TMDB = make_id("tmdb", "157336", scope="movie")
SERIES_IMDB = make_id("imdb", "tt0903747", scope="series")
SERIES_TMDB = make_id("tmdb", "1396", scope="series")
EPISODE_IMDB = make_id("imdb", "tt1683088", scope="episode", season=4, episode=13)
EMPTY = {"total_pages": 0, "total_count": 0, "page": 1, "data": []}
LINK = {"link": "https://www.opensubtitles.com/download/SIGNED/subfile/a.srt", "file_name": "a.srt",
        "requests": 3, "remaining": 97, "message": "", "reset_time": "07 hours and 40 minutes",
        "reset_time_utc": "2022-04-08T13:03:15.000Z"}
LOGIN = {"base_url": "vip-api.opensubtitles.com", "token": "JWT", "status": 200}
ACCOUNT = {"username": "me", "password": "secret"}


def load(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as f:
        return json.load(f)


@pytest.fixture(autouse=True)
def key(monkeypatch):
    monkeypatch.setattr(opensubtitles, "API_KEY", "KEY")


def provider(*replies, **settings):
    """An instance whose requests get the replies in turn: JSON, or (HTTP status, headers, body)."""
    it = OpenSubtitles(settings, Budget(30))
    it.calls, queue = [], list(replies)

    def request(method, url, json=None, auth=None, **kwargs):
        it.calls.append((method, url, json, auth))
        reply = queue.pop(0)
        status, headers, body = reply if isinstance(reply, tuple) else (200, {}, reply)
        content = body if isinstance(body, bytes) else dumps(body)
        return Response(status, headers, content, url)
    it.http.request = request
    return it


def dumps(body):
    return json.dumps(body).encode()


def asked(media, *ids):
    """The first query sent."""
    it = provider(EMPTY, EMPTY)
    assert it.search_subtitles(media, None, list(ids)) == []
    method, url, _, auth = it.calls[0]
    assert method == "GET" and auth == {"Api-Key": "KEY"} and url.startswith(API + "/subtitles?")
    return url.partition("?")[2]


def failure(call):
    with pytest.raises(ProviderError) as e:
        call()
    return e.value


def test_client_headers():
    assert provider(version="2.1.0").http._session.headers["User-Agent"] == "ChineseSub v2.1.0"


def test_configured_by_the_shipped_key(monkeypatch):
    assert OpenSubtitles.is_configured({})
    monkeypatch.setattr(opensubtitles, "API_KEY", "")
    assert not OpenSubtitles.is_configured(ACCOUNT)


# ---- queries: sorted, lowercase, no leading zeros, no defaults ----

@pytest.mark.parametrize("media, ids, expected", [
    (MOVIE_MEDIA, [MOVIE_TMDB, MOVIE_IMDB], f"imdb_id=816692&{LANGS}&type=movie"),
    (MOVIE_MEDIA, [MOVIE_TMDB], f"{LANGS}&tmdb_id=157336&type=movie"),
    (EPISODE, [EPISODE_IMDB, SERIES_IMDB],
     f"episode_number=13&{LANGS}&parent_imdb_id=903747&season_number=4"),
    (EPISODE, [SERIES_TMDB], f"episode_number=13&{LANGS}&parent_tmdb_id=1396&season_number=4"),
    (EPISODE, [EPISODE_IMDB], f"imdb_id=1683088&{LANGS}"),
    (MediaContext(media_type=TV, title="Breaking Bad", season=4), [SERIES_IMDB],
     f"{LANGS}&parent_imdb_id=903747&season_number=4"),
    (MediaContext(media_type=TV, title="Breaking Bad"), [SERIES_IMDB, EPISODE_IMDB],
     f"imdb_id=1683088&{LANGS}"),
    (MOVIE_MEDIA, [], f"{LANGS}&query=interstellar&type=movie&year=2014"),
    (EPISODE, [], f"episode_number=13&{LANGS}&query=breaking+bad&season_number=4&type=episode"),
    (MediaContext(title="鱿鱼游戏", original_title="오징어 게임", aliases=["Squid Game"]), [],
     f"{LANGS}&query=squid+game"),
    (MediaContext(title="鱿鱼游戏", original_title="오징어 게임"), [],
     f"{LANGS}&query=%E9%B1%BF%E9%B1%BC%E6%B8%B8%E6%88%8F"),
])
def test_query(media, ids, expected):
    assert asked(media, *ids) == expected


def test_ids_of_another_scope_are_not_used():
    # a series id must never go out as an episode's or a movie's
    assert "imdb_id" not in asked(MOVIE_MEDIA, SERIES_IMDB)
    assert "imdb_id" not in asked(EPISODE, make_id("imdb", "tt1683084"))


def test_movie_hash_goes_along():
    media = MediaContext(media_type=MOVIE, title="Interstellar", movie_hash="8e245d9679d31e12")
    assert asked(media, MOVIE_IMDB) == \
        f"imdb_id=816692&{LANGS}&moviehash=8e245d9679d31e12&type=movie"


def test_text_search_when_the_id_finds_nothing():
    it = provider(EMPTY, load("movie.json"))
    assert len(it.search_subtitles(MOVIE_MEDIA, None, [MOVIE_IMDB])) == 1
    assert [url.partition("?")[2] for _, url, _, _ in it.calls] == [
        f"imdb_id=816692&{LANGS}&type=movie", f"{LANGS}&query=interstellar&type=movie&year=2014"]
    for media, ids in ((MOVIE_MEDIA, []), (MediaContext(MOVIE), [MOVIE_IMDB])):
        it = provider(EMPTY)    # by the title alone, and by a new id alone
        assert it.search_subtitles(media, None, ids) == []


def test_a_failing_second_page_keeps_the_first():
    it = provider({**load("movie.json"), "total_pages": 2}, (503, {}, b""))
    assert len(it.search_subtitles(MOVIE_MEDIA, None, [MOVIE_IMDB])) == 1


def test_missing_fields_do_not_cost_the_page():
    reply = {**load("movie.json"), "total_pages": None}
    reply["data"].insert(0, {"attributes": {"language": "zh-CN"}})
    assert len(provider(reply).search_subtitles(MOVIE_MEDIA, None, [MOVIE_IMDB])) == 1


def test_at_most_two_pages():
    page = {**load("movie.json"), "total_pages": 9}
    it = provider(page, page)
    assert len(it.search_subtitles(MOVIE_MEDIA, None, [MOVIE_IMDB])) == 2
    assert ["page=2" in url for _, url, _, _ in it.calls] == [False, True]


# ---- replies ----

def candidates(name, **attributes):
    reply = load(name)
    reply["data"][0]["attributes"].update(attributes)
    return provider(reply).search_subtitles(MOVIE_MEDIA, None, [MOVIE_IMDB])


def test_movie_excerpt():
    sub, = candidates("movie.json")
    assert (sub.title, sub.download_ref, sub.langs, sub.bilingual) == \
        ("Interstellar", "12620432", ["chs"], None)  # the file's id, not the subtitle's
    assert (sub.work_year, sub.downloads, sub.hash_match, sub.origins) == (2014, 147, False, [])
    assert (sub.machine_translated, sub.ai_translated, sub.hearing_impaired) == (False,) * 3
    assert [(i.namespace, i.value, i.scope) for i in sub.external_ids] == \
        [("imdb", "tt0816692", "movie"), ("tmdb", "157336", "movie")]


def test_episode_ids_keep_their_scopes():
    sub, = candidates("episode.json")
    assert (sub.season, sub.episode, sub.group) == (1, 5, "")
    assert sub.title.startswith("Desperate Housewives S01E05")
    assert sub.page_url.startswith("https://www.opensubtitles.com/")
    assert [(i.namespace, i.value, i.scope, i.season, i.episode) for i in sub.external_ids] == [
        ("imdb", "tt0558705", "episode", 1, 5), ("tmdb", "38366", "episode", 1, 5),
        ("imdb", "tt0410975", "series", None, None), ("tmdb", "693", "series", None, None)]


def test_unknown_feature_type_and_missing_ids():
    sub, = candidates("movie.json", feature_details={"feature_type": "Other", "imdb_id": 816692,
                                                     "tmdb_id": None})
    assert [(i.namespace, i.scope) for i in sub.external_ids] == [("imdb", "unknown")]


@pytest.mark.parametrize("code, langs, bilingual", [
    ("zh-CN", ["chs"], None), ("ZH-tw", ["cht"], None), ("zh-CA", ["yue"], None),
    ("ze", [], True), ("fr", [], None)])
def test_languages(code, langs, bilingual):
    sub, = candidates("movie.json", language=code)
    assert (sub.langs, sub.bilingual) == (langs, bilingual)


def test_one_candidate_per_file():
    first, second = candidates("movie.json", release="Interstellar.2014-GRP", moviehash_match=True,
                               ai_translated=True, uploader={"name": "someone", "rank": "member"},
                               files=[{"file_id": 1, "file_name": "cd1.srt"},
                                      {"file_id": 2, "file_name": "cd2.srt"}])
    assert (first.title, second.title, first.formats) == ("cd1.srt", "cd2.srt", ["srt"])
    assert (first.provider_subtitle_id, second.provider_subtitle_id) == ("1", "2")
    assert (first.hash_match, first.origins, first.group) == (True, ["ai"], "someone")


# ---- failures ----

@pytest.mark.parametrize("reply, status, retry", [
    ((401, {}, {"errors": ["No API KEY in request"], "status": 401}), AUTH_FAILED, None),
    ((403, {}, {"message": "You cannot consume this service"}), AUTH_FAILED, None),
    ((403, {}, b"<html>"), NETWORK_ERROR, None),
    ((429, {"Retry-After": "7"}, b""), RATE_LIMITED, 7),
    ((503, {}, b""), NETWORK_ERROR, None),
    ((200, {}, b"<html>"), PARSE_ERROR, None)])
def test_failures(reply, status, retry):
    e = failure(lambda: provider(reply).search_subtitles(MOVIE_MEDIA, None, []))
    assert (e.status, e.retry_after) == (status, retry)


def test_used_up_quota_tells_when_it_resets():
    reset = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() + 3600))
    message = "You have downloaded your allowed 20 subtitles for 24h."
    e = failure(lambda: provider((406, {}, {"message": message, "reset_time_utc": reset}))
                .download("123"))
    assert (e.status, e.reason) == (RATE_LIMITED, message) and 3590 <= e.retry_after <= 3600


def test_a_reset_time_in_the_past_means_no_wait():
    e = failure(lambda: provider((406, {}, {"message": "quota", "reset_time_utc":
                                            "2022-04-08T13:03:15.000Z"})).download("123"))
    assert (e.status, e.retry_after) == (RATE_LIMITED, 0)


def test_an_incomplete_reset_time_is_still_a_quota():
    e = failure(lambda: provider((406, {}, {"message": "quota", "reset_time_utc": "2026-12-26"}))
                .download("123"))
    assert (e.status, e.retry_after) == (RATE_LIMITED, None)


def test_refused_file():
    e = failure(lambda: provider((406, {}, {"message": "Invalid file_id"})).download("123"))
    assert (e.status, e.reason) == (DOWNLOAD_UNAVAILABLE, "Invalid file_id")


# ---- download ----

def test_download_without_an_account():
    it = provider(LINK, b"1\n00:00")
    got = it.download("12620432")
    assert (got.filename, got.data) == ("a.srt", b"1\n00:00")
    assert it.calls == [("POST", API + "/download", {"file_id": 12620432}, {"Api-Key": "KEY"}),
                        ("GET", LINK["link"], None, None)]  # the link gets no credentials


def test_download_with_an_account_logs_in_once_and_moves_host():
    it = provider(LOGIN, LINK, b"a", LINK, b"b", **ACCOUNT)
    it.download("1")
    it.download("2")
    assert [url for _, url, _, _ in it.calls] == [
        API + "/login", "https://vip-api.opensubtitles.com/api/v1/download", LINK["link"],
        "https://vip-api.opensubtitles.com/api/v1/download", LINK["link"]]
    assert it.calls[0][2] == ACCOUNT
    assert it.calls[1][3] == {"Api-Key": "KEY", "Authorization": "Bearer JWT"}
    assert it.calls[2][3] is None


def test_download_without_a_file_name():
    link = {key: value for key, value in LINK.items() if key != "file_name"}
    assert provider(link, b"1").download("1").filename == "a.srt"


@pytest.mark.parametrize("host", ["opensubtitles.com.example.org",
                                  "example.org/x.opensubtitles.com"])
def test_credentials_stay_with_opensubtitles(host):
    it = provider({**LOGIN, "base_url": host}, LINK, b"a", **ACCOUNT)
    it.download("1")
    assert it.calls[1][1] == API + "/download"


def test_wrong_password():
    e = failure(lambda: provider((401, {}, {"message": "Error, invalid username/password"}),
                                 **ACCOUNT).download("1"))
    assert e.status == AUTH_FAILED


def test_health_spends_no_download():
    it = provider({"data": []}, load("movie.json"))
    assert [(s.stage, s.status) for s in it.health_check()] == [("auth", OK), ("search", OK)]
    assert [url.partition("?")[0] for _, url, _, _ in it.calls] == \
        [API + "/features", API + "/subtitles"]


# ---- live ----

@pytest.fixture
def live(monkeypatch):
    key = os.environ.get("CHINESESUB_OPENSUBTITLES_API_KEY")
    if not key:
        pytest.skip("BLOCKED: no key")
    monkeypatch.setattr(opensubtitles, "API_KEY", key)
    return OpenSubtitles({}, Budget(40))


@pytest.mark.live
def test_live_refusal_without_a_key(monkeypatch):
    monkeypatch.setattr(opensubtitles, "API_KEY", "")
    it = OpenSubtitles({}, Budget(20))
    assert failure(lambda: it.search_subtitles(EPISODE, None, [SERIES_IMDB])).status == AUTH_FAILED


@pytest.mark.live
def test_live_health(live):
    assert [s.status for s in live.health_check()] == [OK, OK]


@pytest.mark.live
def test_live_episode_search_and_download(live):
    subs = live.search_subtitles(EPISODE, None, [SERIES_IMDB])
    assert subs and all(("imdb", "tt0903747", "series") in
                        [(i.namespace, i.value, i.scope) for i in s.external_ids] for s in subs)
    assert live.download(subs[0].download_ref).data
