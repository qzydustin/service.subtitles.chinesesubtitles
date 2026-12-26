# -*- coding: utf-8 -*-
"""Search coordination: isolation, deadlines, shared ids, the one question, the memory."""
import dataclasses
import threading
import time

import pytest

from core import identity, service
from core.cache import DOWNLOAD, SEARCH, SILENCE, Cache, media_key
from core.models import (AUTH_FAILED, CANCELLED, CHALLENGE_REQUIRED, DISABLED, MOVIE,
                         NETWORK_ERROR, NO_RESULTS, NOT_CONFIGURED, OK, PARSE_ERROR, RATE_LIMITED,
                         SCOPE_MOVIE, TIMEOUT, TV, UNDECIDED, DownloadedFile, MediaContext,
                         ProviderError, SubtitleCandidate, WorkCandidate)
from core.providers.base import Capabilities, Provider

MEDIA = MediaContext(MOVIE, "星际穿越", "Interstellar", year=2014)
FILM = MediaContext(MOVIE, "某片")
BY_ID = Capabilities(works=True, id_namespaces=("imdb",))
IMDB = identity.make_id("imdb", 816692, scope=SCOPE_MOVIE, confidence=0.9, source="a")


class Fake(Provider):
    """Behaves by class attributes; counts its calls, each of which stands for a request."""
    works = [("星际穿越 Interstellar (2014)", 2014)]
    ids = []
    capabilities = Capabilities(works=True)

    def _count(self, what):
        type(self).calls = [*getattr(type(self), "calls", []), what]
        self.http.answered = True

    def discover_works(self, media, ids):
        self._count("discover")
        return [[WorkCandidate(self.name, str(n), title, year=year, external_ids=list(self.ids))
                 for n, (title, year) in enumerate(self.works)]]

    def search_subtitles(self, media, work, ids):
        self._count(("search", work and work.provider_work_id, tuple(i.value for i in ids)))
        return [SubtitleCandidate(self.name, "1", f"Interstellar.2014.{self.name}")]

    def download(self, ref):
        return DownloadedFile("a.srt", b"1\n00:00:01,000 --> 00:00:02,000\nhi\n")

    def health_steps(self):
        return [("search", lambda: None)]


def search(s, media, choose=None, playing=None):
    return s.search(media, media_key(playing or media), choose)


def silent(self, *args):
    """A site that a request went to and nothing came back from."""
    self.http.answered = False
    raise ProviderError(TIMEOUT)


def after(event, call=lambda self, *args: []):
    """A provider's method that waits for an event first, if it must for ever."""
    return lambda self, *args: event.wait(20) and call(self, *args)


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
    report = search(s, MEDIA)
    assert statuses(report) == {"a": OK, "b": PARSE_ERROR, "c": AUTH_FAILED, "d": NOT_CONFIGURED}
    assert [x.provider for x in report.subtitles] == ["a"] and s.fakes["d"].calls == []


def test_the_runner_returns_at_the_deadline_with_a_hanging_call(run):
    release = threading.Event()
    s = run(("a", {}), ("slow", {"discover_works": after(release)}), search_time=0.3)
    start = time.monotonic()
    report = search(s, MEDIA)
    release.set()
    assert 0.3 <= time.monotonic() - start < 1
    assert statuses(report) == {"a": OK, "slow": TIMEOUT} and len(report.subtitles) == 1


def test_a_hanging_site_does_not_take_time_from_a_list(run):
    """b is settled by the user after c has used up all of the search time."""
    release, budgets = threading.Event(), []

    def listing(self, media, work, ids):
        budgets.append(self.http.budget.remaining())
        return Fake.search_subtitles(self, media, work, ids)

    s = run(("b", {**REMAKES, "search_subtitles": listing}),
            ("c", {"discover_works": after(release)}), search_time=0.3)
    report = search(s, FILM, lambda works: 0)
    release.set()
    assert statuses(report) == {"b": OK, "c": TIMEOUT}
    assert service.LIST_TIME - 1 < budgets[0] <= service.LIST_TIME


def test_a_list_starts_as_soon_as_another_site_settles_the_work(run):
    listed = threading.Event()

    def listing(self, media, work, ids):
        listed.set()
        return Fake.search_subtitles(self, media, work, ids)

    s = run(("a", {"works": [("某片 Something (2012)", 2012)], "ids": [IMDB]}),
            ("b", {**REMAKES, **by_year({2012: IMDB}), "search_subtitles": listing}),
            ("c", {"discover_works": after(listed)}))      # ends only once b has its list
    assert statuses(search(s, FILM)) == {"a": OK, "b": OK, "c": NO_RESULTS}


def deadlines(into, call=Fake.search_subtitles):
    """A search_subtitles that notes until when it may run."""
    return {"search_subtitles": lambda self, *args: into.append(self.http.budget.deadline)
            or call(self, *args)}


def test_a_list_has_the_search_time_and_what_follows_ends_soon_after(run, monkeypatch):
    monkeypatch.setattr(service, "LIST_TIME", 0.5)
    lists, second = [], []

    def discover(self, media, ids):
        if not ids:
            return []
        time.sleep(0.3)
        return Fake.discover_works(self, media, ids)

    def slow(self, media, ids):
        time.sleep(0.4)
        return Fake.discover_works(self, media, ids)

    start = time.monotonic()
    s = run(("a", {"discover_works": slow, "ids": [IMDB], **deadlines(lists)}),
            ("b", {"capabilities": BY_ID, "discover_works": discover, **deadlines(second)}),
            ("c", deadlines(lists)), search_time=0.6)
    assert statuses(search(s, MEDIA)) == {"a": OK, "b": OK, "c": OK}
    c, a = (round(end - start, 1) for end in lists)
    assert c == 0.6 and 0.9 <= a <= 1.1       # c was quick; a found its work late
    assert round(second[0] - start, 1) == 1.1   # the end of the search, though b began at 0.7


def test_the_time_a_question_takes_is_not_counted(run, monkeypatch):
    monkeypatch.setattr(service, "LIST_TIME", 0.2)
    s = run(("a", {**REMAKES, "search_subtitles": lambda self, *args:
                   self.http.budget.check() or Fake.search_subtitles(self, *args)}), search_time=0.2)
    assert statuses(search(s, FILM, lambda works: time.sleep(0.5) or 0)) == {"a": OK}


def test_leaving_the_runner_stops_what_still_runs(run):
    release = threading.Event()
    with pytest.raises(KeyError), run(("a", {})).runner() as runner:
        budget = runner.budget(20)
        runner.start("a", budget, release.wait, 20)
        raise KeyError
    release.set()
    with pytest.raises(ProviderError):
        budget.check()


def test_cancelling_returns_at_once(run):
    release = threading.Event()
    s = run(("a", {"discover_works": after(release)}), cancelled=lambda: True)
    start = time.monotonic()
    assert statuses(search(s, MEDIA)) == {"a": CANCELLED}
    release.set()
    assert time.monotonic() - start < 2


def test_a_shared_id_gives_one_more_search_and_only_one(run):
    by_id = {"capabilities": BY_ID,
             "discover_works": lambda self, media, ids: self._count(
                 ("discover", tuple(i.value for i in ids))) or []}
    s = run(("a", {"ids": [IMDB]}), ("b", by_id))
    report = search(s, MEDIA)
    assert s.fakes["b"].calls == [("discover", ()), ("discover", ("tt0816692",))]
    assert len(s.fakes["a"].calls) == 2 and statuses(report)["b"] == NO_RESULTS


def test_a_text_search_is_repeated_by_id(run):
    s = run(("a", {"ids": [IMDB]}),
            ("b", {"capabilities": Capabilities(id_namespaces=("imdb",))}))
    assert statuses(search(s, MEDIA)) == {"a": OK, "b": OK}
    assert s.fakes["b"].calls == [("search", None, ()), ("search", None, ("tt0816692",))]


def test_a_text_search_is_repeated_with_the_original_title(run):
    seen = []
    s = run(("a", {}), ("b", {"capabilities": Capabilities(), "search_subtitles":
                              lambda self, media, *rest: seen.append(media.original_title) or []}))
    search(s, MediaContext(MOVIE, "星际穿越", year=2014))
    assert seen == ["", "Interstellar"]


def by_year(ids):
    """A verify_work whose pages carry the ids given by year."""
    return {"verify_work": lambda self, work: dataclasses.replace(
        work, external_ids=[ids[work.year]] if work.year in ids else [])}


REMAKES = {"works": [("某片 Something (1998)", 1998), ("某片 Something (2012)", 2012)]}


def test_the_user_is_asked_once_and_the_answer_is_kept(run):
    asked = []

    def choose(works):
        asked.append([w.title for w in works])
        return next(i for i, w in enumerate(works) if w.year == 2012)

    s = run(("a", REMAKES), ("b", REMAKES))
    media = MediaContext(MOVIE, "某片")
    report = search(s, media, choose)
    assert len(asked) == 1 and len(asked[0]) == 2     # b's twins are not listed again
    assert {r.work.year for r in report.results} == {2012}
    search(s, media, choose)
    assert len(asked) == 1
    assert [c for c in s.fakes["a"].calls if c == "discover"] == ["discover"]


def test_a_decided_provider_settles_the_others(run):
    asked = []
    s = run(("a", {"works": [("某片 Something (2012)", 2012)], "ids": [IMDB]}),
            ("b", {**REMAKES, **by_year({2012: IMDB})}))
    report = search(s, FILM, lambda works: asked.append(works))
    assert not asked and {r.work.year for r in report.results} == {2012}
    assert len(report.subtitles) == 2


def test_cancelling_the_question_keeps_the_other_results(run):
    s = run(("a", {}), ("b", {"works": [("Interstellar", 2013), ("Interstellar", 2015)]}))
    report = search(s, MEDIA, lambda works: None)
    assert statuses(report) == {"a": OK, "b": UNDECIDED}


def test_a_second_search_comes_from_the_cache(run):
    s = run(("a", {"ids": [IMDB]}), ("b", {"capabilities": Capabilities(id_namespaces=("imdb",))}))
    first = search(s, MEDIA)
    before = {n: len(p.calls) for n, p in s.fakes.items()}
    second = search(s, MEDIA)
    assert {n: len(p.calls) for n, p in s.fakes.items()} == before
    assert [x.title for x in second.subtitles] == [x.title for x in first.subtitles]


def test_a_rate_limit_outlives_the_search(run):
    s = run(("a", {"discover_works": raising(ProviderError(RATE_LIMITED, retry_after=600))}))
    assert statuses(search(s, MEDIA)) == {"a": RATE_LIMITED}
    s.fakes["a"].discover_works = raising(AssertionError("asked during the cooldown"))
    assert statuses(search(s, MEDIA)) == {"a": RATE_LIMITED}


def test_a_silent_site_is_not_waited_for_again(run):
    s = run(("a", {"discover_works": silent}), ("b", {}))
    assert statuses(search(s, MEDIA)) == {"a": TIMEOUT, "b": OK}
    until = s.cache._run(("SELECT until FROM cooldowns", ()))
    s.fakes["a"].discover_works = raising(AssertionError("asked again at once"))
    s.fakes["b"].search_subtitles = lambda self, *args: self._count("list") or []
    s.cache.forget_works(media_key(MEDIA))      # so that b is asked, and answers
    assert statuses(search(s, MEDIA)) == {"a": TIMEOUT, "b": NO_RESULTS}
    assert s.cache._run(("SELECT until FROM cooldowns", ())) == until     # not put off for ever


def test_a_site_that_answered_is_never_marked_silent(run):
    def slow_list(self, *args):
        raise ProviderError(TIMEOUT, "time budget used up")

    s = run(("a", {"search_subtitles": slow_list}), ("b", {}))
    assert statuses(search(s, MEDIA)) == {"a": TIMEOUT, "b": OK}
    assert s.cache.cooldown("a", SILENCE) == 0


def test_nobody_is_skipped_when_the_network_was_down(run):
    s = run(("a", {"discover_works": silent}), ("b", {"discover_works": silent}))
    report = search(s, MEDIA)
    assert statuses(report) == {"a": TIMEOUT, "b": TIMEOUT} and not report.answered
    assert s.cache.cooldown("a", SILENCE) == s.cache.cooldown("b", SILENCE) == 0


@pytest.mark.parametrize("stated, kept", [(600, 600), (None, service.DEFAULT_COOLDOWN)])
def test_a_rate_limit_lasts_as_long_as_the_site_says(run, stated, kept):
    s = run(("a", {"discover_works": raising(ProviderError(RATE_LIMITED, retry_after=stated))}))
    search(s, MEDIA)
    assert kept - 5 < s.cache.cooldown("a", SEARCH) <= kept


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
    report = search(s, media, lambda works: questions.append(works))
    assert statuses(report) == {"a": UNDECIDED if asked else NO_RESULTS}
    assert len(questions) == asked


def test_a_work_page_that_fails_leaves_its_work_a_choice(run):
    def verify(self, work):
        if work.year == 2012:
            raise ProviderError(NETWORK_ERROR, "HTTP 502")
        return work

    asked = []
    s = run(("a", {**REMAKES, "verify_work": verify}))
    search(s, FILM, lambda works: asked.append(len(works)))
    assert asked == [2]


def test_the_page_of_the_chosen_work_must_be_readable(run):
    s = run(("a", {"verify_work": raising(ProviderError(NETWORK_ERROR, "HTTP 502"))}))
    assert statuses(search(s, MEDIA)) == {"a": NETWORK_ERROR}


def pick(year, asked):
    def choose(works):
        asked.append([w.year for w in works])
        return next(i for i, w in enumerate(works) if w.year == year)
    return choose


def test_every_correction_lets_the_work_be_chosen_again(run):
    """Also one with the same details, for the work may be what is wrong."""
    asked = []
    s = run(("a", REMAKES))
    for year in (1998, 2012, 1998):
        s.correct(media_key(FILM), FILM)
        assert search(s, FILM, pick(year, asked)).results[0].work.year == year
    assert len(asked) == 3


def test_a_correction_holds_for_every_episode(run):
    s = run()
    wrong = MediaContext(TV, "Wrong", "Falsch", year=2001, season=1, episode=1,
                         external_ids=[imdb(1, "kodi")])
    s.correct(media_key(wrong), MediaContext(TV, "Breaking Bad", season=4, episode=9))
    later = dataclasses.replace(wrong, episode=2)
    fixed = s.recall(media_key(later), later)
    assert (fixed.titles, fixed.year, fixed.season, fixed.episode, fixed.external_ids) == \
        (["Breaking Bad"], None, 4, 2, [])
    other = dataclasses.replace(wrong, season=2)
    assert s.recall(media_key(other), other) is other


@pytest.mark.parametrize("change, kept", [
    ({}, True), ({"year": None}, False), ({"year": 2010}, False),
    ({"title": "Gravity"}, False), ({"media_type": TV}, False), ({"season": 2}, False)])
def test_a_correction_without_news_costs_no_ids(run, change, kept):
    s, media = run(), dataclasses.replace(MEDIA, external_ids=[imdb(816692, "kodi")])
    s.correct("item", dataclasses.replace(media, external_ids=[], **change))
    assert (s.recall("item", media) is media) == kept


def test_a_confirmed_work_survives_an_unreadable_page(run):
    asked = []
    s = run(("a", REMAKES))
    search(s, FILM, pick(2012, asked))
    s.cache._run(("DELETE FROM searches", ()))
    for error in (ProviderError(PARSE_ERROR), ProviderError(NETWORK_ERROR), KeyError("x")):
        s.fakes["a"].search_subtitles = raising(error)
        assert statuses(search(s, FILM, pick(1998, asked)))["a"] in (PARSE_ERROR, NETWORK_ERROR)
    del s.fakes["a"].search_subtitles
    report = search(s, FILM, pick(1998, asked))
    assert len(asked) == 1 and report.results[0].work.year == 2012


def test_a_confirmed_work_without_subtitles_is_kept(run):
    """Only the user drops an answer: with a correction or by choosing again."""
    asked = []
    s = run(("a", {**REMAKES, "search_subtitles": lambda self, *args: []}))
    for _ in range(3):
        assert statuses(search(s, FILM, pick(2012, asked))) == {"a": NO_RESULTS}
    assert len(asked) == 1


def test_the_answer_is_kept_when_the_list_fails(run):
    asked = []
    s = run(("a", {**REMAKES, "search_subtitles": raising(ProviderError(TIMEOUT))}))
    for _ in range(3):
        assert statuses(search(s, FILM, pick(2012, asked))) == {"a": TIMEOUT}
    assert len(asked) == 1


def test_an_answer_also_holds_for_the_sites_without_that_work(run):
    asked = []
    others = {"works": [("某片 Something (1950)", 1950), ("某片 Something (1960)", 1960)]}
    s = run(("a", REMAKES), ("b", others))
    for _ in range(3):
        report = search(s, FILM, pick(2012, asked))
        assert statuses(report) == {"a": OK, "b": UNDECIDED}
    assert len(asked) == 1


def test_an_earlier_answer_decides_for_a_site_that_was_away(run):
    asked = []
    s = run(("a", REMAKES), ("b", {**REMAKES, "discover_works":
                                   raising(ProviderError(NETWORK_ERROR))}))
    search(s, FILM, pick(2012, asked))
    s.fakes["b"].discover_works = Fake.discover_works
    report = search(s, FILM, pick(1998, asked))
    assert len(asked) == 1 and [r.work.year for r in report.results] == [2012, 2012]


def test_a_stored_work_of_another_film_is_not_used(run):
    first = MediaContext(MOVIE, "匹诺曹", year=2022, external_ids=[imdb(4593060, "kodi")])
    s = run(("a", {"works": [("匹诺曹 Pinocchio", 2022)], "ids": [imdb(4593060, "a")]}))
    assert statuses(search(s, first)) == {"a": OK}
    second = dataclasses.replace(first, external_ids=[imdb(1488589, "kodi")])
    assert statuses(search(s, second)) == {"a": NO_RESULTS}


@pytest.mark.parametrize("status", [TIMEOUT, RATE_LIMITED, NETWORK_ERROR, NO_RESULTS])
def test_a_failed_second_search_keeps_the_first(run, status):
    def by_text_only(self, media, work, ids):
        if ids:
            raise ProviderError(status)
        return [SubtitleCandidate("b", "1", "Interstellar.2014")]

    s = run(("a", {"ids": [IMDB]}),
            ("b", {"capabilities": Capabilities(id_namespaces=("imdb",)),
                   "search_subtitles": by_text_only}))
    report = search(s, MEDIA)
    assert statuses(report)["b"] == OK and {x.provider for x in report.subtitles} == {"a", "b"}


def text_hit(*ids):
    """A provider by text whose only hit carries these ids."""
    def search(self, media, work, used):
        self._count(tuple(i.value for i in used))
        return [SubtitleCandidate(self.name, "1", "Something.1998", external_ids=list(ids))]
    return {"capabilities": Capabilities(id_namespaces=("imdb",)), "search_subtitles": search}


def test_a_text_hit_does_not_decide_for_the_others(run):
    asked = []
    s = run(("a", {**REMAKES, **by_year({y: imdb(y, "a") for y in (1998, 2012)})}),
            ("b", text_hit(imdb(1998, "b"))))
    search(s, MediaContext(MOVIE, "某片", "Something"), lambda works: asked.append(len(works)))
    assert asked == [2]
    assert s.fakes["b"].calls == [()]   # nor is it asked again with its own id


def test_a_hit_with_a_known_id_vouches_for_its_other_ids(run):
    tmdb = identity.make_id("tmdb", 157336, scope=SCOPE_MOVIE, confidence=0.95, source="kodi")
    by_id = {"capabilities": BY_ID,
             "discover_works": lambda self, media, ids: self._count(
                 tuple(i.value for i in ids if i.namespace == "imdb")) or []}
    s = run(("a", text_hit(tmdb, imdb(816692, "a"))), ("b", by_id))
    search(s, dataclasses.replace(MEDIA, external_ids=[tmdb]))
    assert s.fakes["b"].calls == [(), ("tt0816692",)]


@pytest.mark.parametrize("title, original, seen", [
    ("鱿鱼游戏", "오징어 게임", ["오징어 게임", "Squid Game"]),
    ("鱿鱼游戏", "Squid Game", ["Squid Game"]),
    ("Squid Game", "", [""])])
def test_only_a_new_latin_title_is_worth_a_second_text_search(run, title, original, seen):
    asked = []
    s = run(("a", {"works": [("鱿鱼游戏 Squid Game", 2021)]}),
            ("b", {"capabilities": Capabilities(), "search_subtitles":
                   lambda self, media, *rest: asked.append(media.original_title) or []}))
    search(s, MediaContext(TV, title, original, year=2021, season=1, episode=1))
    assert asked == seen


def test_cached_results_are_shown_during_a_rate_limit(run):
    s = run(("a", {}), ("b", {"capabilities": Capabilities()}))
    search(s, MEDIA)
    for name in ("a", "b"):
        s.cache.set_cooldown(name, SEARCH, 600)
    assert statuses(search(s, MEDIA)) == {"a": OK, "b": OK}


def test_a_download_limit_is_remembered_apart_from_the_search(run, tmp_path):
    calls = []

    def download(self, ref):
        calls.append(ref)
        raise ProviderError(RATE_LIMITED, "HTTP 429", retry_after=86400)

    s = run(("a", {"download": download}))
    assert [s.download("a", "1", str(tmp_path)).status for _ in "ab"] == [RATE_LIMITED] * 2
    assert calls == ["1"] and statuses(search(s, MEDIA)) == {"a": OK}
    # the user may sign in meanwhile, so a daily quota is not waited out
    assert 0 < s.cache.cooldown("a", DOWNLOAD) <= 900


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


# ---- finding a work ----

def test_the_question_lists_the_best_work_first_and_both_twins_of_a_site(run):
    asked = []
    s = run(("a", {"works": [("某片", 1950), ("某片", 1960)]}),
            ("b", {"works": [("某片 (2012)", 2012)] * 2}))
    report = search(s, dataclasses.replace(FILM, year=2012),
                    lambda works: asked.extend(w.year for w in works))
    assert asked[:2] == [2012, 2012] and statuses(report)["b"] == UNDECIDED


def test_the_picked_one_of_two_twins_is_taken(run):
    s = run(("a", {"works": [("某片 (2012)", 2012)] * 2}))
    report = search(s, dataclasses.replace(FILM, year=2012), lambda works: 1)
    assert report.results[0].work.provider_work_id == "1"


def test_an_answer_helps_the_other_sites_at_once(run):
    """b takes the same work and has its list before a's fails; c gets its id."""
    listed, asked = threading.Event(), []
    s = run(("a", {**REMAKES, **by_year({2012: IMDB}), "search_subtitles":
                   after(listed, raising(ProviderError(TIMEOUT)))}),
            ("b", {**REMAKES, "search_subtitles": lambda self, *args: listed.set() or []}),
            ("c", {"capabilities": BY_ID, "discover_works": lambda self, media, ids:
                   self._count([i.value for i in ids]) or []}))
    report = search(s, FILM, pick(2012, asked))
    assert statuses(report) == {"a": TIMEOUT, "b": NO_RESULTS, "c": NO_RESULTS}
    assert s.fakes["c"].calls == [[], ["tt0816692"]]
    work, chosen = s.cache.get_work(media_key(FILM), "b")
    assert (work.year, chosen, len(asked)) == (2012, True, 1)


def test_an_answer_settles_a_site_that_states_no_years(run):
    asked = []
    s = run(("a", REMAKES), ("b", {"works": [("某片 Something", None), ("某片", 1950)]}),
            ("c", {"works": [("某片", None), ("某片", None)]}))
    playing = dataclasses.replace(FILM, year=2005)      # so that nothing is likely yet
    report = search(s, playing, pick(2012, asked))
    assert statuses(report) == {"a": OK, "b": OK, "c": UNDECIDED} and len(asked) == 1


def test_a_later_season_without_a_mark_is_asked_about(run):
    """Seasons with names of their own, as sites list 鬼灭之刃: the user knows which it is."""
    works = [("鬼灭之刃 游郭篇", 2021), ("鬼灭之刃", 2019), ("鬼灭之刃 锻刀村篇", 2023)]
    asked, media = [], MediaContext(TV, "鬼灭之刃", year=2019, season=3, episode=5)
    s = run(("a", {"works": works, "search_subtitles": lambda self, *args: [
        SubtitleCandidate("a", "1", "鬼灭之刃 第05集")]}))
    report = search(s, media, pick(2023, asked))
    assert len(asked) == 1 and set(asked[0]) == {2019, 2021, 2023} and report.subtitles


def test_a_list_that_fails_after_a_second_search_is_not_asked_about_again(run):
    asked = []
    s = run(("a", {"works": [("某片 Something (2005)", 2005)], "ids": [IMDB]}),
            ("b", {**REMAKES, "capabilities": BY_ID,
                   "search_subtitles": raising(ProviderError(NETWORK_ERROR))}))
    report = search(s, FILM, pick(2012, asked))
    assert statuses(report) == {"a": OK, "b": NETWORK_ERROR} and len(asked) == 1
    assert s.fakes["b"].calls == ["discover", "discover"]


def test_no_question_after_cancelling(run):
    lines = []
    s = run(("a", REMAKES), log=lines.append,
            cancelled=lambda: any("undecided" in line for line in lines))
    assert statuses(search(s, FILM, lambda works: pytest.fail("asked"))) == {"a": UNDECIDED}


SPIN_OFF = {"works": [("某片中的科学 The Science of Something", 2012)]}


@pytest.mark.parametrize("other, questions", [
    ({"works": [("某片 Something (2012)", 2012)]}, 0), ({"works": []}, 1), (SPIN_OFF, 1)])
def test_a_longer_title_is_only_offered_while_no_site_has_the_work(run, other, questions):
    asked = []
    s = run(("a", other), ("b", SPIN_OFF))
    search(s, FILM, lambda works: asked.append(works))
    assert len(asked) == questions


def test_works_of_the_same_title_are_asked_about_although_a_site_has_decided(run):
    asked = []
    s = run(("a", {"works": [("某片 Something", None)]}), ("b", REMAKES))
    search(s, FILM, pick(2012, asked))
    assert asked == [[1998, 2012]]


SEASONS = [("葬送的芙莉莲", 2023), ("葬送的芙莉莲 第二季", 2026)]
SEASON_PAGES = {"works": SEASONS, "verify_work": lambda self, work: dataclasses.replace(
    work, media_type=TV, season=2 if "季" in work.title else None)}


@pytest.mark.parametrize("year", [2023, 2026])
def test_the_question_and_its_answer_agree_on_what_is_one_work(run, year):
    """A row that was not offered, because another site lists the same, is taken with it."""
    asked = []
    s = run(("a", SEASON_PAGES), ("b", SEASON_PAGES))
    for episode in (28, 3):
        media = MediaContext(TV, "葬送的芙莉莲", episode=episode)
        report = search(s, media, pick(year, asked))
        assert [r.work.year for r in report.results] == [year, year]
    assert len(asked) == 1 and len(asked[0]) == 2


def test_an_index_outside_the_question_is_no_answer(run):
    s = run(("a", REMAKES))
    assert statuses(search(s, FILM, lambda works: -1)) == {"a": UNDECIDED}


def test_only_a_few_work_pages_are_opened(run):
    read = []
    s = run(("a", {"works": [("某片", year) for year in range(2000, 2008)],
                   "verify_work": lambda self, work: read.append(work) or work}))
    search(s, FILM)
    assert len(read) == 3


def queries(*lists):
    """A discover_works that yields one list of (title, year) per query."""
    def discover(self, media, ids):
        for number, works in enumerate(lists):
            self._count(("query", number))
            yield [WorkCandidate(self.name, f"{number}-{n}", title, year=year)
                   for n, (title, year) in enumerate(works)]
    return {"discover_works": discover}


@pytest.mark.parametrize("lists, made, status", [
    ([[("星际穿越", 2014)], [("星际穿越", 2014)]], 1, OK),
    ([[], [("星际迷航", 2009)], [("星际穿越", 2014)]], 3, OK),
    ([[("Interstellar", 2013), ("Interstellar", 2015)], []], 1, UNDECIDED),  # both are likely
    ([[("星际穿越 特辑", 2014)], []], 2, UNDECIDED),     # possible, but a wider query may do better
    ([[], []], 2, NO_RESULTS), ([], 0, NO_RESULTS)])
def test_the_next_query_is_only_made_while_no_work_is_likely(run, lists, made, status):
    s = run(("a", queries(*lists)))
    assert statuses(search(s, MEDIA)) == {"a": status}
    assert [c for c in s.fakes["a"].calls if c[0] == "query"] == [("query", n) for n in range(made)]


def test_a_failing_later_query_keeps_what_the_earlier_ones_found(run):
    def discover(self, media, ids):
        yield [WorkCandidate(self.name, "1", title) for title in self.first]
        raise ProviderError(NETWORK_ERROR)

    s = run(("a", {"discover_works": discover, "first": ["星际穿越 特辑"]}),
            ("b", {"discover_works": discover, "first": ["星际迷航"]}))
    # ... unless they found nothing that can be meant
    assert statuses(search(s, MEDIA)) == {"a": UNDECIDED, "b": NETWORK_ERROR}


def test_a_cut_off_page_ends_a_stopped_provider(run):
    def verify(self, work):
        self.http.budget._cancelled.set()
        raise ProviderError(NETWORK_ERROR)

    s = run(("a", {**REMAKES, "verify_work": verify}))
    assert statuses(search(s, FILM)) == {"a": CANCELLED}


# ---- what makes a second search ----

def test_a_site_is_not_searched_again_with_its_own_id(run):
    tmdb = identity.make_id("tmdb", 157336, scope=SCOPE_MOVIE, confidence=.95, source="kodi")
    s = run(("b", text_hit(tmdb, imdb(816692, "b"))))
    search(s, dataclasses.replace(MEDIA, external_ids=[tmdb]))
    assert len(s.fakes["b"].calls) == 1


def test_a_fruitless_id_is_not_tried_twice(run):
    s = run(("b", {"capabilities": BY_ID, "works": []}))
    search(s, dataclasses.replace(MEDIA, external_ids=[imdb(816692, "kodi")]))
    assert s.fakes["b"].calls == ["discover"]


def test_a_work_without_subtitles_is_not_searched_again(run):
    listed = threading.Event()
    s = run(("a", {"ids": [IMDB], "discover_works": after(listed, Fake.discover_works)}),
            ("b", {"capabilities": BY_ID, "search_subtitles": lambda self, *args:
                   listed.set() or []}))
    search(s, MEDIA)
    assert s.fakes["b"].calls == ["discover"]


def test_a_search_by_id_is_not_repeated_with_another_id(run):
    tmdb = identity.make_id("tmdb", 157336, scope=SCOPE_MOVIE, confidence=.95, source="a")
    s = run(("a", {"ids": [tmdb]}),
            ("b", {"capabilities": Capabilities(id_namespaces=("imdb", "tmdb"))}))
    search(s, dataclasses.replace(MEDIA, external_ids=[imdb(816692, "kodi")]))
    assert len(s.fakes["b"].calls) == 1


def test_a_new_title_is_only_for_text_searches_that_found_nothing(run):
    s = run(("a", {}), ("hit", {"capabilities": Capabilities(), "search_subtitles":
                                lambda self, *args: self._count("list") or [
                                    SubtitleCandidate("hit", "1", "星际穿越.2014")]}),
            ("works", {"works": []}))
    search(s, MediaContext(MOVIE, "星际穿越", year=2014))
    assert s.fakes["hit"].calls == ["list"] and s.fakes["works"].calls == ["discover"]


def test_an_id_found_elsewhere_saves_the_question(run):
    def discover(self, media, ids):
        works, = Fake.discover_works(self, media, ids)
        return [works[1:] if ids else works]

    s = run(("a", {"works": [("某片 Something (2012)", 2012)], "ids": [IMDB]}),
            ("b", {**REMAKES, "capabilities": BY_ID, "discover_works": discover}))
    report = search(s, FILM, lambda works: pytest.fail("asked"))
    assert statuses(report) == {"a": OK, "b": OK} and report.results[1].work.year == 2012


def test_a_second_search_only_has_what_the_first_had_not(run):
    seen = []

    def by_text(self, media, work, ids):
        seen.append((media.titles, [i.value for i in ids]))
        return []

    caps = {"capabilities": Capabilities(id_namespaces=("imdb", "tmdb")),
            "search_subtitles": by_text}
    tmdb = identity.make_id("tmdb", 157336, scope=SCOPE_MOVIE, confidence=.95, source="kodi")
    media = MediaContext(MOVIE, "星际穿越", year=2014, external_ids=[tmdb])
    s = run(("a", {"ids": [IMDB]}), ("b", caps))
    search(s, media)
    assert seen == [(["星际穿越"], ["157336"]), (["Interstellar"], ["tt0816692"])]
    # the next search has it all from the start
    search(s, media)
    assert len(seen) == 3 and seen[2][0][:2] == ["星际穿越", "Interstellar"]


# ---- memory between searches ----

def test_stored_works_give_their_ids_to_the_first_search(run):
    s = run(("a", {"ids": [IMDB]}), ("b", {"capabilities": BY_ID, "works": []}))
    search(s, MEDIA)
    s.fakes["b"].calls, seen = [], []
    s.fakes["b"].discover_works = lambda self, media, ids: seen.append([i.value for i in ids]) or []
    search(s, MEDIA)
    assert seen == [["tt0816692"]]


def test_a_work_known_by_another_sites_title_stays_known(run):
    s = run(("a", {"works": [("片甲 Armor", 2014)], "ids": [IMDB]}),
            ("b", {"works": [("Armor", 2014)], "capabilities": BY_ID, "discover_works":
                   lambda self, media, ids: Fake.discover_works(self, media, ids) if ids else []}))
    media = MediaContext(MOVIE, "片甲", year=2014)
    assert statuses(search(s, media)) == {"a": OK, "b": OK}
    before = list(s.fakes["b"].calls)
    search(s, media)
    assert s.fakes["b"].calls == before


@pytest.mark.parametrize("whole_work, lists", [(True, 1), (False, 2)])
def test_the_list_of_a_whole_work_serves_the_next_episode(run, whole_work, lists):
    s = run(("a", {"works": [("绝命毒师 第四季", 2011)], **says(season=4, media_type=TV),
                   "capabilities": Capabilities(works=True, whole_work=whole_work),
                   "search_subtitles": lambda self, *args: self._count("list") or [
                       SubtitleCandidate("a", str(n), f"Breaking.Bad.S04E0{n}") for n in (1, 2)]}))
    for episode in (1, 2):
        media = MediaContext(TV, "绝命毒师", year=2008, season=4, episode=episode)
        assert [x.title for x in search(s, media).subtitles] == [f"Breaking.Bad.S04E0{episode}"]
    assert s.fakes["a"].calls.count("list") == lists


def test_a_cached_list_belongs_to_its_work_and_settings(run):
    s = run(("a", {**REMAKES, "capabilities": Capabilities(works=True, whole_work=True),
                   "search_subtitles": lambda self, media, work, ids: self._count("list") or [
                       SubtitleCandidate("a", "1", f"Something.{work.year}")]}))
    first, second = FILM, dataclasses.replace(FILM, title="Something")
    for media, year in ((first, 1998), (second, 2012), (first, None), (second, None)):
        report = search(s, media, pick(year, []))
        assert report.subtitles[0].title == f"Something.{report.results[0].work.year}"
    assert s.fakes["a"].calls.count("list") == 2
    s.config.providers = {"a": {"token": "new"}}
    search(s, first)
    assert s.fakes["a"].calls.count("list") == 3


def test_requests_per_search(run):
    """One discovery, one page and one list per site; then nothing within half an hour."""
    page = {"verify_work": lambda self, work: self._count("page") or work}
    s = run(("a", {**page, "ids": [IMDB]}), ("b", page),
            ("text", {"capabilities": Capabilities()}),
            ("ids", {"capabilities": Capabilities(id_namespaces=("imdb",))}))
    search(s, MEDIA)
    assert {name: len(fake.calls) for name, fake in s.fakes.items()} == \
        {"a": 3, "b": 3, "text": 1, "ids": 2}
    search(s, MEDIA)
    assert {name: len(fake.calls) for name, fake in s.fakes.items()} == \
        {"a": 3, "b": 3, "text": 1, "ids": 2}


# ---- the list ----

def test_text_hits_of_other_films_are_left_out(run):
    s = run(("b", {"capabilities": Capabilities(), "search_subtitles":
                   lambda self, *args: [SubtitleCandidate("b", "1", "Gravity.2013")]}))
    assert not search(s, MEDIA).subtitles


def test_the_users_filters_apply(run):
    s = run(("a", {"search_subtitles": lambda self, *args: [
        SubtitleCandidate("a", "1", "x", langs=["eng"])]}))
    s.config.prefs = {"langs": ["chs"]}
    report = search(s, MEDIA)
    assert not report.subtitles and statuses(report) == {"a": OK}


def test_the_order_is_the_users_not_the_fastest(run):
    second = threading.Event()
    s = run(("z", {"discover_works": after(second, Fake.discover_works)}),
            ("b", {"search_subtitles": lambda self, *args: second.set() or
                   Fake.search_subtitles(self, *args)}))
    report = search(s, MEDIA)
    assert [x.provider for x in report.subtitles] == ["z", "b"] == [
        r.provider for r in report.results]


def test_a_stray_file_on_a_seasons_page_keeps_its_season(run):
    s = run(("a", {"works": [("绝命毒师 第四季", None)], **says(season=4, media_type=TV),
                   "search_subtitles": lambda self, *args: [
                       SubtitleCandidate("a", str(n), name) for n, name in enumerate(
                           ("Breaking.Bad.S03E13", "Breaking.Bad.E13"))]}))
    report = search(s, MediaContext(TV, "绝命毒师", season=4, episode=13))
    assert [(x.title, x.season) for x in report.subtitles] == [("Breaking.Bad.E13", 4)]


def test_a_text_hit_has_the_season_of_its_name(run):
    s = run(("a", {"capabilities": Capabilities(), "search_subtitles": lambda self, *args: [
        SubtitleCandidate("a", str(n), name) for n, name in enumerate(
            ("Show.S02.Complete", "Show.S01-S03", "Show"))]}))
    report = search(s, MediaContext(TV, "Show", season=2, episode=1))
    assert {x.title: x.season for x in report.subtitles} == {
        "Show.S02.Complete": 2, "Show.S01-S03": None, "Show": None}


def test_the_reason_of_a_failure_goes_to_the_log(run):
    lines = []
    s = run(("a", {"discover_works": raising(ProviderError(NETWORK_ERROR, "HTTP 503"))}),
            log=lines.append)
    search(s, MEDIA)
    assert "a: network_error: HTTP 503" in lines


# ---- the runner's other two uses ----

def test_cancelling_a_download_stops_it(run, tmp_path):
    release, budgets = threading.Event(), []

    def download(self, ref):
        budgets.append(self.http.budget)
        release.wait(20)

    s = run(("a", {"download": download}), cancelled=lambda: bool(budgets))
    start = time.monotonic()
    result = s.download("a", "1", str(tmp_path))
    release.set()
    assert result.status == CANCELLED and time.monotonic() - start < 1
    with pytest.raises(ProviderError):      # it sends nothing more in the background
        budgets[0].check()


def test_a_download_that_crashes_is_reported(run, tmp_path):
    s = run(("a", {"download": raising(KeyError("url"))}))
    result = s.download("a", "1", str(tmp_path))
    assert (result.status, result.reason) == (PARSE_ERROR, "KeyError")


def test_health_of_disabled_broken_and_hanging_providers(run, monkeypatch):
    monkeypatch.setattr(service, "HEALTH_TIME", 0.3)
    release = threading.Event()
    s = run(("off", {}), ("bare", {"capabilities": Capabilities(required_settings=("key",))}),
            ("broken", {"health_steps": raising(RuntimeError())}),
            ("slow", {"health_steps": after(release)}), ("fine", {}))
    s.config.enabled.remove("off")
    health = s.health(["off", "bare", "broken", "slow", "fine"])
    release.set()
    assert [(name, steps[0].status) for name, steps in health.items()] == [
        ("off", DISABLED), ("bare", NOT_CONFIGURED), ("broken", PARSE_ERROR), ("slow", TIMEOUT),
        ("fine", OK)]
