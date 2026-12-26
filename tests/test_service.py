# -*- coding: utf-8 -*-
"""Search coordination: isolation, deadlines, shared ids, the one question, the cache."""
import threading
import time

import pytest

from core import identity, service
from core.cache import Cache
from core.models import (AUTH_FAILED, CANCELLED, CHALLENGE_REQUIRED, MOVIE, NO_RESULTS,
                         NOT_CONFIGURED, OK, PARSE_ERROR, RATE_LIMITED, SCOPE_MOVIE, TIMEOUT,
                         DownloadedFile, MediaContext, ProviderError, SubtitleCandidate,
                         WorkCandidate)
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
