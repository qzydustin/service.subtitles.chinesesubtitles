# -*- coding: utf-8 -*-
"""Search coordination: isolation, deadlines, shared ids, the one question, the cache."""
import dataclasses
import threading
import time

import pytest

from core import identity, service
from core.cache import Cache
from core.models import (AUTH_FAILED, CANCELLED, CHALLENGE_REQUIRED, MOVIE, NETWORK_ERROR,
                         NO_RESULTS, NOT_CONFIGURED, OK, PARSE_ERROR, RATE_LIMITED, SCOPE_MOVIE,
                         TIMEOUT, TV, DownloadedFile, MediaContext, ProviderError,
                         SubtitleCandidate, WorkCandidate)
from core.providers.base import Capabilities, Provider

MEDIA = MediaContext(MOVIE, "星际穿越", "Interstellar", year=2014)
IMDB = identity.make_id("imdb", 816692, scope=SCOPE_MOVIE, confidence=0.9, source="a")


class Fake(Provider):
    """Behaves by class attributes; counts its calls."""
    works = [("星际穿越 Interstellar (2014)", 2014)]
    ids = []
    capabilities = Capabilities(works=True)

    def _count(self, what):
        type(self).calls = [*getattr(type(self), "calls", []), what]

    def discover_works(self, media, ids):
        self._count("discover")
        return [WorkCandidate(self.name, str(n), title, year=year, external_ids=list(self.ids))
                for n, (title, year) in enumerate(self.works)]

    def search_subtitles(self, media, work, ids):
        self._count(("search", work and work.provider_work_id, tuple(i.value for i in ids)))
        return [SubtitleCandidate(self.name, "1", f"Interstellar.2014.{self.name}")]

    def download(self, ref):
        return DownloadedFile("a.srt", b"1\n00:00:01,000 --> 00:00:02,000\nhi\n")

    def health_steps(self):
        return [("search", lambda: None)]


def raising(error):
    def call(self, *args):
        raise error
    return call


@pytest.fixture
def run(monkeypatch, tmp_path):
    def make(*classes, **kwargs):
        providers = {}
        for name, attributes in classes:
            providers[name] = type(name, (Fake,), {"name": name, "label": name, "calls": [],
                                                   **attributes})
        monkeypatch.setattr(service, "PROVIDERS", providers)
        config = service.Config(enabled=list(providers), search_time=kwargs.pop("search_time", 5))
        s = service.Service(config, Cache(str(tmp_path / "cache.db")), **kwargs)
        s.fakes = providers
        return s
    return make


def statuses(report):
    return {r.provider: r.status for r in report.results}


def test_one_failure_does_not_touch_the_others(run):
    s = run(("a", {}), ("b", {"discover_works": raising(RuntimeError("page changed"))}),
            ("c", {"discover_works": raising(ProviderError(AUTH_FAILED))}),
            ("d", {"capabilities": Capabilities(works=True, required_settings=("key",))}))
    report = s.search(MEDIA)
    assert statuses(report) == {"a": OK, "b": PARSE_ERROR, "c": AUTH_FAILED, "d": NOT_CONFIGURED}
    assert [x.provider for x in report.subtitles] == ["a"] and s.fakes["d"].calls == []


def test_a_stuck_provider_is_left_behind(run):
    release = threading.Event()
    s = run(("a", {}), ("slow", {"discover_works": lambda self, *a: release.wait(20) and []}),
            search_time=0.6)
    start = time.monotonic()
    report = s.search(MEDIA)
    release.set()
    assert time.monotonic() - start < 3
    assert statuses(report) == {"a": OK, "slow": TIMEOUT} and len(report.subtitles) == 1


def test_cancelling_returns_at_once(run):
    release = threading.Event()
    s = run(("a", {"discover_works": lambda self, *a: release.wait(20) and []}),
            cancelled=lambda: True)
    start = time.monotonic()
    assert statuses(s.search(MEDIA)) == {"a": CANCELLED}
    release.set()
    assert time.monotonic() - start < 2


def test_a_shared_id_gives_one_more_search_and_only_one(run):
    by_id = {"capabilities": Capabilities(works=True, id_namespaces=("imdb",)),
             "discover_works": lambda self, media, ids: self._count(
                 ("discover", tuple(i.value for i in ids))) or []}
    s = run(("a", {"ids": [IMDB]}), ("b", by_id))
    report = s.search(MEDIA)
    assert s.fakes["b"].calls == [("discover", ()), ("discover", ("tt0816692",))]
    assert len(s.fakes["a"].calls) == 2 and statuses(report)["b"] == NO_RESULTS


def test_a_text_search_is_repeated_by_id(run):
    s = run(("a", {"ids": [IMDB]}),
            ("b", {"capabilities": Capabilities(id_namespaces=("imdb",))}))
    assert statuses(s.search(MEDIA)) == {"a": OK, "b": OK}
    assert s.fakes["b"].calls == [("search", None, ()), ("search", None, ("tt0816692",))]


def test_a_text_search_is_repeated_with_the_original_title(run):
    seen = []
    s = run(("a", {}), ("b", {"capabilities": Capabilities(), "search_subtitles":
                              lambda self, media, *rest: seen.append(media.original_title) or []}))
    s.search(MediaContext(MOVIE, "星际穿越", year=2014))
    assert seen == ["", "interstellar"]


REMAKES = {"works": [("某片 Something (1998)", 1998), ("某片 Something (2012)", 2012)]}


def test_the_user_is_asked_once_and_the_answer_is_kept(run):
    asked = []

    def choose(works):
        asked.append([w.title for w in works])
        return next(i for i, w in enumerate(works) if w.year == 2012)

    s = run(("a", REMAKES), ("b", REMAKES))
    media = MediaContext(MOVIE, "某片")
    report = s.search(media, choose)
    assert len(asked) == 1 and len(asked[0]) == 2     # b's twins are not listed again
    assert {r.work.year for r in report.results} == {2012}
    s.search(media, choose)
    assert len(asked) == 1
    assert [c for c in s.fakes["a"].calls if c == "discover"] == ["discover"]


def test_a_decided_provider_settles_the_others(run):
    asked = []
    s = run(("a", {"works": [("某片 Something (2012)", 2012)], "ids": [IMDB]}),
            ("b", {**REMAKES, "verify_work": lambda self, w: service.replace(
                w, external_ids=[IMDB] if w.year == 2012 else [])}))
    report = s.search(MediaContext(MOVIE, "某片"), lambda works: asked.append(works))
    assert not asked and {r.work.year for r in report.results} == {2012}
    assert len(report.subtitles) == 2


def test_cancelling_the_question_keeps_the_other_results(run):
    s = run(("a", {}), ("b", {"works": [("Interstellar", 2013), ("Interstellar", 2015)]}))
    report = s.search(MEDIA, lambda works: None)
    assert statuses(report) == {"a": OK, "b": NO_RESULTS}


def test_a_second_search_comes_from_the_cache(run):
    s = run(("a", {"ids": [IMDB]}), ("b", {"capabilities": Capabilities(id_namespaces=("imdb",))}))
    first = s.search(MEDIA)
    before = {n: len(p.calls) for n, p in s.fakes.items()}
    second = s.search(MEDIA)
    assert {n: len(p.calls) for n, p in s.fakes.items()} == before
    assert [x.title for x in second.subtitles] == [x.title for x in first.subtitles]


def test_a_rate_limit_outlives_the_search(run):
    s = run(("a", {"discover_works": raising(ProviderError(RATE_LIMITED, retry_after=600))}))
    assert statuses(s.search(MEDIA)) == {"a": RATE_LIMITED}
    s.fakes["a"].discover_works = raising(AssertionError("asked during the cooldown"))
    assert statuses(s.search(MEDIA)) == {"a": RATE_LIMITED}


def test_a_silent_site_is_not_waited_for_again(run):
    s = run(("a", {"discover_works": raising(ProviderError(TIMEOUT))}), ("b", {}))
    assert statuses(s.search(MEDIA)) == {"a": TIMEOUT, "b": OK}
    until = s.cache._run(("SELECT until FROM cooldowns", ()))
    s.fakes["a"].discover_works = raising(AssertionError("asked again at once"))
    assert statuses(s.search(MEDIA)) == {"a": TIMEOUT, "b": OK}
    assert s.cache._run(("SELECT until FROM cooldowns", ())) == until     # not put off for ever


def test_nobody_is_skipped_when_the_network_was_down(run):
    s = run(("a", {"discover_works": raising(ProviderError(TIMEOUT))}))
    s.search(MEDIA)
    del s.fakes["a"].discover_works
    assert s.cache.cooldown("a:down") == 0


def imdb(number, source):
    return identity.make_id("imdb", number, scope=SCOPE_MOVIE, confidence=0.95, source=source)


def says(**fields):
    """A verify_work whose page adds these fields."""
    return {"verify_work": lambda self, work: dataclasses.replace(work, **fields)}


@pytest.mark.parametrize("page, media, asked", [
    ({"year": 1998}, MediaContext(MOVIE, "某片", year=2012), 1),
    ({"media_type": TV}, MediaContext(MOVIE, "某片"), 0),
    ({"external_ids": [imdb(119683, "a")]},
     MediaContext(MOVIE, "某片", external_ids=[imdb(1707386, "kodi")]), 0)])
def test_the_only_work_listed_is_checked_on_its_page(run, page, media, asked):
    questions = []
    s = run(("a", {"works": [("某片 Something", None)], **says(**page)}))
    report = s.search(media, lambda works: questions.append(works))
    assert statuses(report) == {"a": NO_RESULTS} and len(questions) == asked


def test_a_work_page_that_fails_leaves_its_work_a_choice(run):
    def verify(self, work):
        if work.year == 2012:
            raise ProviderError(NETWORK_ERROR, "HTTP 502")
        return work

    asked = []
    s = run(("a", {**REMAKES, "verify_work": verify}))
    s.search(MediaContext(MOVIE, "某片"), lambda works: asked.append(len(works)))
    assert asked == [2]


def test_the_page_of_the_chosen_work_must_be_readable(run):
    s = run(("a", {"verify_work": raising(ProviderError(NETWORK_ERROR, "HTTP 502"))}))
    assert statuses(s.search(MEDIA)) == {"a": NETWORK_ERROR}


def pick(year, asked):
    def choose(works):
        asked.append([w.year for w in works])
        return next(i for i, w in enumerate(works) if w.year == year)
    return choose


def test_correcting_the_media_asks_again_and_replaces_the_answer(run):
    asked, media = [], MediaContext(MOVIE, "某片")
    s = run(("a", REMAKES))
    s.search(media, pick(1998, asked))
    s.search(dataclasses.replace(media, source="user"), pick(2012, asked))
    report = s.search(media, pick(1998, asked))
    assert len(asked) == 2 and report.results[0].work.year == 2012


def test_a_confirmed_work_without_subtitles_is_asked_about_again(run):
    asked, media = [], MediaContext(MOVIE, "某片")
    s = run(("a", {**REMAKES, "search_subtitles": lambda self, *args: []}))
    for _ in range(3):  # the second search uses the answer and finds that it leads nowhere
        s.search(media, pick(2012, asked))
    assert len(asked) == 2


def test_the_answer_is_kept_when_the_list_fails(run):
    asked = []
    s = run(("a", {**REMAKES, "search_subtitles": raising(ProviderError(TIMEOUT))}))
    for _ in range(3):
        assert statuses(s.search(MediaContext(MOVIE, "某片"), pick(2012, asked))) == {"a": TIMEOUT}
    assert len(asked) == 1


def test_an_answer_also_holds_for_the_sites_without_that_work(run):
    asked = []
    others = {"works": [("某片 Something (1950)", 1950), ("某片 Something (1960)", 1960)]}
    s = run(("a", REMAKES), ("b", others))
    for _ in range(3):
        report = s.search(MediaContext(MOVIE, "某片"), pick(2012, asked))
        assert statuses(report) == {"a": OK, "b": NO_RESULTS}
    assert len(asked) == 1


def test_an_earlier_answer_decides_for_a_site_that_was_away(run):
    asked = []
    s = run(("a", REMAKES), ("b", {**REMAKES, "discover_works":
                                   raising(ProviderError(NETWORK_ERROR))}))
    s.search(MediaContext(MOVIE, "某片"), pick(2012, asked))
    s.fakes["b"].discover_works = Fake.discover_works
    report = s.search(MediaContext(MOVIE, "某片"), pick(1998, asked))
    assert len(asked) == 1 and [r.work.year for r in report.results] == [2012, 2012]


def test_a_stored_work_of_another_film_is_not_used(run):
    first = MediaContext(MOVIE, "匹诺曹", year=2022, external_ids=[imdb(4593060, "kodi")])
    s = run(("a", {"works": [("匹诺曹 Pinocchio", 2022)], "ids": [imdb(4593060, "a")]}))
    assert statuses(s.search(first)) == {"a": OK}
    second = dataclasses.replace(first, external_ids=[imdb(1488589, "kodi")])
    assert statuses(s.search(second)) == {"a": NO_RESULTS}


@pytest.mark.parametrize("status", [TIMEOUT, RATE_LIMITED, NETWORK_ERROR, NO_RESULTS])
def test_a_failed_second_search_keeps_the_first(run, status):
    def search(self, media, work, ids):
        if ids:
            raise ProviderError(status)
        return [SubtitleCandidate("b", "1", "Interstellar.2014")]

    s = run(("a", {"ids": [IMDB]}),
            ("b", {"capabilities": Capabilities(id_namespaces=("imdb",)),
                   "search_subtitles": search}))
    report = s.search(MEDIA)
    assert statuses(report)["b"] == OK and {x.provider for x in report.subtitles} == {"a", "b"}


def text_hit(*ids):
    """A provider by text whose only hit carries these ids."""
    def search(self, media, work, used):
        self._count(tuple(i.value for i in used))
        return [SubtitleCandidate(self.name, "1", "Something.1998", external_ids=list(ids))]
    return {"capabilities": Capabilities(id_namespaces=("imdb",)), "search_subtitles": search}


def test_a_text_hit_does_not_decide_for_the_others(run):
    asked = []
    s = run(("a", {**REMAKES, "verify_work": lambda self, w: dataclasses.replace(
        w, external_ids=[imdb(w.year, "a")])}), ("b", text_hit(imdb(1998, "b"))))
    s.search(MediaContext(MOVIE, "某片", "Something"), lambda works: asked.append(len(works)))
    assert asked == [2]
    assert s.fakes["b"].calls == [()]   # nor is it asked again with its own id


def test_a_hit_with_a_known_id_vouches_for_its_other_ids(run):
    tmdb = identity.make_id("tmdb", 157336, scope=SCOPE_MOVIE, confidence=0.95, source="kodi")
    by_id = {"capabilities": Capabilities(works=True, id_namespaces=("imdb",)),
             "discover_works": lambda self, media, ids: self._count(
                 tuple(i.value for i in ids if i.namespace == "imdb")) or []}
    s = run(("a", text_hit(tmdb, imdb(816692, "a"))), ("b", by_id))
    s.search(dataclasses.replace(MEDIA, external_ids=[tmdb]))
    assert s.fakes["b"].calls == [(), ("tt0816692",)]


@pytest.mark.parametrize("title, original, seen", [
    ("鱿鱼游戏", "오징어 게임", ["오징어 게임", "squid game"]),
    ("鱿鱼游戏", "Squid Game", ["Squid Game"]),
    ("Squid Game", "", [""])])
def test_only_a_new_latin_title_is_worth_a_second_text_search(run, title, original, seen):
    asked = []
    s = run(("a", {"works": [("鱿鱼游戏 Squid Game", 2021)]}),
            ("b", {"capabilities": Capabilities(), "search_subtitles":
                   lambda self, media, *rest: asked.append(media.original_title) or []}))
    s.search(MediaContext(TV, title, original, year=2021, season=1, episode=1))
    assert asked == seen


@pytest.mark.parametrize("asked", [True, False])
def test_extra_time_is_only_given_after_a_question(run, monkeypatch, asked):
    def discover(self, media, ids):
        time.sleep(0.4)
        return Fake.discover_works(self, media, ids)

    s = run(("a", {**REMAKES, "discover_works": discover}), search_time=0.6)
    if not asked:  # decided by what the others know
        monkeypatch.setattr(s, "_redecide", lambda media, results: setattr(
            results["a"], "work", results["a"].choices[0]))
    seconds, real = [], s._round
    monkeypatch.setattr(s, "_round", lambda *args: seconds.append(args[-1]) or real(*args))
    s.search(MediaContext(MOVIE, "某片"), lambda works: 0)
    assert len(seconds) == 2 and (seconds[1] == 0.3) is asked and seconds[1] <= 0.3


def test_cached_results_are_shown_during_a_rate_limit(run):
    s = run(("a", {}), ("b", {"capabilities": Capabilities()}))
    s.search(MEDIA)
    for name in ("a", "b"):
        s.cache.set_cooldown(name, 600)
    assert statuses(s.search(MEDIA)) == {"a": OK, "b": OK}


def test_a_download_limit_is_remembered_apart_from_the_search(run, tmp_path):
    calls = []

    def download(self, ref):
        calls.append(ref)
        raise ProviderError(RATE_LIMITED, "HTTP 429", retry_after=86400)

    s = run(("a", {"download": download}))
    assert [s.download("a", "1", str(tmp_path)).status for _ in "ab"] == [RATE_LIMITED] * 2
    assert calls == ["1"] and statuses(s.search(MEDIA)) == {"a": OK}
    # the user may sign in meanwhile, so a daily quota is not waited out
    assert 0 < s.cache.cooldown("a:download") <= service.MAX_DOWNLOAD_COOLDOWN


def test_the_proxy_reaches_the_providers_client(run, monkeypatch):
    from core.providers import base
    given = []
    monkeypatch.setattr(base, "HttpClient", lambda *args, **kwargs: given.append(kwargs["proxy"]))
    s = run(("a", {}))
    s.config.proxy = "http://proxy.example:8080"
    s.health(["a"])
    assert given == ["http://proxy.example:8080"]


def test_download_reports_a_challenge_with_its_page(run, tmp_path):
    s = run(("a", {}), ("b", {"download": raising(
        ProviderError(CHALLENGE_REQUIRED, page_url="https://site/a/1"))}))
    result = s.download("a", "1", str(tmp_path))
    assert result.status == OK and len(result.paths) == 1
    result = s.download("b", "1", str(tmp_path))
    assert (result.status, result.page_url) == (CHALLENGE_REQUIRED, "https://site/a/1")


def test_health_is_per_provider(run):
    s = run(("a", {}), ("b", {"health_steps": lambda self: [
        ("search", lambda: None), ("download", lambda: raising(ProviderError(CHALLENGE_REQUIRED))(0))]}))
    health = s.health(["a", "b"])
    assert [x.status for x in health["a"]] == [OK]
    assert [x.status for x in health["b"]] == [OK, CHALLENGE_REQUIRED]
