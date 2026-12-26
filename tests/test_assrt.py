# -*- coding: utf-8 -*-
"""ASSRT provider. Fixtures are trimmed from https://secure.assrt.net/api/doc (2026-12-24)."""
import json
import os

import pytest

from core.http import Budget, Response
from core.models import (AUTH_FAILED, DOWNLOAD_UNAVAILABLE, MOVIE, NETWORK_ERROR, OK,
                         PARSE_ERROR, RATE_LIMITED, TV, MediaContext, ProviderError)
from core.providers.assrt import API_URL, Assrt

HERE = os.path.join(os.path.dirname(__file__), "fixtures", "assrt")
EPISODE = MediaContext(media_type=TV, title="绝命毒师", original_title="Breaking Bad", season=4,
                       episode=13)
NOTHING = {"status": 0, "sub": {"subs": []}}


def load(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as f:
        return json.load(f)


def provider(*replies):
    """An Assrt whose requests get the replies in turn: JSON, or (HTTP status, headers, body)."""
    it = Assrt({"token": "TOKEN"}, Budget(30))
    it.calls, queue = [], list(replies)

    def request(method, url, params=None, auth=None, **kwargs):
        it.calls.append((url, params, auth))
        reply = queue.pop(0)
        if isinstance(reply, Exception):
            raise reply
        status, headers, body = reply if isinstance(reply, tuple) else (200, {}, reply)
        content = body if isinstance(body, bytes) else json.dumps(body).encode()
        return Response(status, headers, content, url)
    it.http.request = request
    return it


def queries(media):
    it = provider(NOTHING, NOTHING)
    assert it.search_subtitles(media, None, []) == []
    return [params["q"] for _, params, _ in it.calls]


def one(**fields):
    row = {**load("search.json")["sub"]["subs"][0], **fields}
    return provider({"status": 0, "sub": {"subs": [row]}}, NOTHING).search_subtitles(
        EPISODE, None, [])[0]


def files(*names):
    return [{"f": name, "s": "52KB"} for name in names]


def test_configured_by_token():
    assert Assrt.is_configured({"token": "x"}) and not Assrt.is_configured({"token": ""})


def test_request_form():
    it = provider(NOTHING, NOTHING)
    it.search_subtitles(EPISODE, None, [])
    assert it.calls[0] == (API_URL + "/sub/search",
                           {"q": "Breaking Bad S04E13", "cnt": 15, "filelist": 1},
                           {"Authorization": "Bearer TOKEN"})


@pytest.mark.parametrize("media, expected", [
    (EPISODE, ["Breaking Bad S04E13", "Breaking Bad S04"]),
    (MediaContext(media_type=TV, title="Show", season=0, episode=2), ["Show S00E02", "Show S00"]),
    (MediaContext(media_type=TV, title="Show", season=2), ["Show S02"]),
    (MediaContext(media_type=TV, title="Show", absolute_episode=7), ["Show 07", "Show"]),
    (MediaContext(media_type=MOVIE, title="星际穿越", original_title="Interstellar", year=2014,
                  aliases=["星际启示录"]), ["Interstellar 2014", "星际穿越"]),
    (MediaContext(media_type=MOVIE, title="Mission: Impossible", year=1996),
     ["Mission Impossible 1996", "Mission Impossible"]),
    (MediaContext(title="Dune"), ["Dune"]),
    # native names other than Chinese find nothing: a Latin alias, else the Chinese title
    (MediaContext(media_type=TV, title="鱿鱼游戏", original_title="오징어 게임", season=1, episode=1),
     ["鱿鱼游戏 S01E01", "鱿鱼游戏 S01"]),
    (MediaContext(media_type=TV, title="鱿鱼游戏", original_title="오징어 게임", season=1, episode=1,
                  aliases=["Squid Game"]), ["Squid Game S01E01", "Squid Game S01"]),
    (MediaContext(video_filename="x.mkv"), []),
])
def test_queries(media, expected):
    assert queries(media) == expected


def test_a_full_first_page_is_enough():
    row = load("search.json")["sub"]["subs"][0]
    it = provider({"status": 0, "sub": {"subs": [{**row, "id": i} for i in range(15)]}})
    assert len(it.search_subtitles(EPISODE, None, [])) == 15


def test_a_whole_search_sends_three_requests_at_most():
    it = provider(NOTHING, NOTHING, NOTHING)
    it.search_subtitles(EPISODE, None, [])
    for title in "xy":
        it.search_subtitles(MediaContext(media_type=TV, title=title, season=1, episode=2), None, [])
    assert [params["q"] for _, params, _ in it.calls] == [
        "Breaking Bad S04E13", "Breaking Bad S04", "x S01E02"]


def test_both_queries_merge_by_id():
    it = provider(load("search.json"), load("search.json"))
    assert [s.provider_subtitle_id for s in it.search_subtitles(EPISODE, None, [])] == \
        ["594897", "594867"]


def test_documented_rows():
    first, second = provider(load("search.json"), NOTHING).search_subtitles(EPISODE, None, [])
    assert first.title == ("老大哥（美版） 第17季第26集 / Big Brother US S17E26 / "
                           "big.brother.us.s17e26.720p.hdtv.x264-bajskorv")
    assert (first.download_ref, first.page_url) == (
        "594897",
        "https://assrt.net/sub/?searchword=big.brother.us.s17e26.720p.hdtv.x264-bajskorv")
    assert (first.langs, first.bilingual, first.group) == (["kor"], True, "人人影视YYeTs")
    assert (first.formats, second.formats) == (["sub"], ["srt"])
    assert (first.season, first.episode, first.is_pack) == (None, None, None)
    assert first.external_ids == []


def test_languages_from_flags_and_description():
    sub = one(lang={"langlist": {"langchs": True, "langeng": True, "langdou": False},
                    "desc": "简 繁 粤 英"})
    assert (sub.langs, sub.bilingual) == (["chs", "eng", "cht", "yue"], None)


@pytest.mark.parametrize("flags, langs", [
    (["dou", "jpn"], ["jpn"]), (["dou", "eng"], ["eng"]), (["jpn"], ["jpn"]),
    (["dou", "chs", "eng"], ["chs", "eng"]), (["dou", "cht", "jpn"], ["cht", "jpn"])])
def test_a_bilingual_flag_names_no_language(flags, langs):
    sub = one(lang={"langlist": {f"lang{flag}": True for flag in flags}})
    assert (sub.langs, sub.bilingual) == (langs, True if "dou" in flags else None)


def test_missing_optional_fields():
    sub = one(videoname=None, lang=None, release_site="个人", subtype=None)
    assert sub.title == "老大哥（美版） 第17季第26集 / Big Brother US S17E26"
    assert (sub.langs, sub.formats, sub.group) == ([], [], "")
    assert sub.page_url.startswith("https://assrt.net/sub/?searchword=%E8%80%81%E5%A4%A7%E5%93%A5")
    assert one(videoname="不知道").title == sub.title
    assert one(filelist=[{"s": "1KB"}, {"f": None}, *files("Show.S04E13.srt")]).episode == 13


def test_file_list_says_what_an_archive_holds():
    pack = one(filelist=files("S04/Show.S04E12.ass", "S04/Show.S04E13.ass", "readme.txt"))
    assert (pack.season, pack.episode, pack.is_pack, pack.formats) == (4, None, True, ["ass"])
    single = one(filelist=files("Show.S04E13.chs.srt", "Show.S04E13.cht.srt"))
    assert (single.season, single.episode, single.is_pack) == (4, 13, None)
    everything = one(filelist=files("Show.S01E01.srt", "Show.S05E01.srt"))
    assert (everything.season, everything.episode, everything.is_pack) == (None, None, True)


def test_users_marked_it_machine_translated():
    assert one(vote_machine_translate=3).origins == ["machine"]
    assert one(vote_machine_translate="0").machine_translated is None
    assert one(vote_machine_translate="unknown").machine_translated is None


# ---- statuses ----

@pytest.mark.parametrize("http, status, expected", [
    (400, 20001, AUTH_FAILED), (200, 20001, AUTH_FAILED), (200, 1, AUTH_FAILED),
    (200, "20001", AUTH_FAILED),
    (509, 30900, RATE_LIMITED), (500, 30000, NETWORK_ERROR), (200, 30002, NETWORK_ERROR),
    (400, 20400, PARSE_ERROR)])
def test_the_json_status_decides(http, status, expected):
    it = provider((http, {}, {"status": status, "errmsg": "why"}))
    with pytest.raises(ProviderError) as e:
        it.search_subtitles(EPISODE, None, [])
    assert (e.value.status, e.value.reason) == (expected, f"{status} why")
    assert e.value.retry_after == (60 if expected == RATE_LIMITED else None)


@pytest.mark.parametrize("status", [101, 20900])
def test_no_results_statuses(status):
    it = provider((200, {}, {"status": status}), (400, {}, {"status": status}))
    assert it.search_subtitles(EPISODE, None, []) == [] and len(it.calls) == 2


def test_replies_without_a_status():
    for reply, expected in (((502, {}, b"<html>"), NETWORK_ERROR),
                            ((200, {}, b"<html>"), PARSE_ERROR),
                            ((200, {}, {"status": None}), PARSE_ERROR),
                            ((200, {}, {"status": "failed"}), PARSE_ERROR),
                            ((429, {"Retry-After": "9"}, b""), RATE_LIMITED)):
        with pytest.raises(ProviderError) as e:
            provider(reply).search_subtitles(EPISODE, None, [])
        assert e.value.status == expected


def test_a_failing_second_query_keeps_the_first():
    limited = {"status": 30900, "errmsg": "you are exceeding request limits"}
    assert len(provider(load("search.json"), limited).search_subtitles(EPISODE, None, [])) == 2


# ---- download ----

def test_download_of_a_single_file():
    it = provider(load("detail.json"), b"1\n00:00")
    got = it.download("602333")
    assert (got.filename, got.data) == ("洛东江大决战.1976.DVD.X264.AAC.HALFCDi.srt", b"1\n00:00")
    (detail, params, _), (url, _, auth) = it.calls
    assert (detail, params) == (API_URL + "/sub/detail", {"id": "602333"})
    assert "/onthefly/" in url and auth is None  # the token stays with the API


def test_a_single_file_that_fails_comes_from_its_archive():
    it = provider(load("detail.json"), (493, {}, b"<xml/>"), b"Rar!")
    got = it.download("602333")
    assert (got.filename, got.data) == ("洛东江大决战.1976.DVD.X264.AAC.HALFCDi.rar", b"Rar!")


def test_a_broken_connection_falls_back_to_the_archive():
    it = provider(load("detail.json"), ProviderError(NETWORK_ERROR), b"Rar!")
    assert it.download("602333").data == b"Rar!"


def test_download_of_an_archive():
    reply = load("detail.json")
    sub = reply["sub"]["subs"][0]
    sub["filelist"].append({**sub["filelist"][0], "f": "b.srt"})
    it = provider(reply, b"Rar!")
    assert it.download("602333").filename == "洛东江大决战.1976.DVD.X264.AAC.HALFCDi.rar"
    assert it.calls[1][0] == sub["url"]


def test_a_lone_vobsub_file_comes_with_its_archive():
    reply = load("detail.json")
    sub, = reply["sub"]["subs"]
    entry = sub["filelist"][0]
    sub["filelist"] = [{**entry, "f": "m.idx"}, {**entry, "f": "m.sub"}]
    it = provider(reply, b"Rar!")
    assert it.download("602333").filename.endswith(".rar") and it.calls[1][0] == sub["url"]


def test_download_with_missing_fields():
    reply = load("detail.json")
    del reply["sub"]["subs"][0]["filename"], reply["sub"]["subs"][0]["filelist"]
    assert provider(reply, b"Rar!").download("602333").filename == "a.rar"
    with pytest.raises(ProviderError) as e:
        provider(NOTHING).download("602333")
    assert e.value.status == DOWNLOAD_UNAVAILABLE


def test_download_of_a_removed_entry():
    with pytest.raises(ProviderError) as e:
        provider((400, {}, {"status": 20900, "errmsg": "subtitle not found"})).download("1")
    assert e.value.status == DOWNLOAD_UNAVAILABLE


def test_health_reads_the_quota_only():
    it = provider({"status": 0, "user": {"result": "succeed", "action": "quota", "quota": 20}})
    assert [(s.stage, s.status) for s in it.health_check()] == [("auth", OK)]
    assert [url for url, _, _ in it.calls] == [API_URL + "/user/quota"]


# ---- live ----

@pytest.fixture
def live():
    token = os.environ.get("CHINESESUB_ASSRT_TOKEN")
    if not token:
        pytest.skip("BLOCKED: no key")
    return Assrt({"token": token}, Budget(40))


@pytest.mark.live
def test_live_refusal_without_a_token():
    step, = Assrt({"token": ""}, Budget(20)).health_check()
    assert (step.status, step.reason) == (AUTH_FAILED, "20001 invalid token")


@pytest.mark.live
def test_live_search_and_download(live):
    subs = live.search_subtitles(EPISODE, None, [])
    assert any("breaking bad" in s.title.lower().replace(".", " ") for s in subs)
    assert live.download(subs[0].download_ref).data


@pytest.mark.live
def test_live_health(live):
    assert [s.status for s in live.health_check()] == [OK]
