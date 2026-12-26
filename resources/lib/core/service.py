# -*- coding: utf-8 -*-
"""The use cases: search all providers at once, download one subtitle, check health.

The search runs in rounds:
1. every provider searches on its own, with the ids that are already certain;
2. a provider that found nothing or could not decide, and can use an id
   another one has established since, searches once more with it;
3. only if a provider still cannot decide is the user asked, once for all.
"""
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field, replace

from . import archive, identity, matching
from .cache import media_key, search_key
from .http import Budget, noop_log
from .matcher import coverage
from .models import (CANCELLED, DISABLED, NO_RESULTS, NOT_CONFIGURED, OK, PARSE_ERROR,
                     RATE_LIMITED, TIMEOUT, DownloadResult, HealthStep, ProviderError,
                     ProviderResult)
from .providers.registry import PROVIDERS

VERIFY_WORKS = 3            # work pages one provider may open to tell candidates apart
MIN_SUPPLEMENT_TIME = 3     # seconds that must be left for a second round
DOWNLOAD_TIME = 60
HEALTH_TIME = 30
DEFAULT_COOLDOWN = 60       # after a rate limit that states no waiting time


@dataclass
class Config:
    """Everything the user can set that the core needs."""
    enabled: list = field(default_factory=lambda: list(PROVIDERS))   # in display order
    providers: dict = field(default_factory=dict)    # name -> settings for Provider
    prefs: dict = field(default_factory=dict)        # see matching.rank_subtitles
    search_time: float = 25


@dataclass
class SearchReport:
    """Ranked subtitles and how each provider fared."""
    subtitles: list = field(default_factory=list)
    results: list = field(default_factory=list)      # ProviderResult, in display order


class Service:
    """`cache` is a cache.Cache; `cancelled` a callable polled while waiting."""

    def __init__(self, config, cache, log=noop_log, cancelled=lambda: False):
        self.config, self.cache, self.log, self.cancelled = config, cache, log, cancelled
        self._asked = None      # the MediaContext as it came in, for cache keys

    def _settings(self, name):
        return self.config.providers.get(name, {})

    def _provider(self, name, budget):
        return PROVIDERS[name](self._settings(name), budget, log=self.log)

    # ---- search ----

    def search(self, media, choose=None):
        """SearchReport for the media. `choose(works)` asks the user to pick
        a WorkCandidate and returns its index or None; without it an
        undecided provider contributes nothing."""
        self._asked = media
        key = media_key(media)
        hits = {name: self.cache.get_work(key, name) for name in self.config.enabled}
        known = {name: hit[0] for name, hit in hits.items() if hit}
        media = replace(media, external_ids=self._pool(media, known.values()))
        ids = identity.shareable(media.external_ids, media)

        results, runnable = {}, []
        for name in self.config.enabled:
            reason = self._unavailable(name)
            if reason:
                results[name] = reason
            else:
                runnable.append(name)
        left = self.config.search_time
        start = time.monotonic()
        results.update(self._round(media, ids, {n: known.get(n) for n in runnable}, left))
        left -= time.monotonic() - start

        # what the decided providers know helps the undecided ones
        media = self._enrich(media, results.values())
        self._redecide(media, results)
        ids = identity.shareable(media.external_ids, media)
        named = bool(media.original_title and not self._asked.original_title)
        again = {n: None for n in runnable if self._supplement_helps(n, results[n], ids, named)}
        if again and left > MIN_SUPPLEMENT_TIME and not self.cancelled():
            self.log(f"searching again with shared ids: {', '.join(again)}")
            start = time.monotonic()
            for name, second in self._round(media, ids, again, left).items():
                if second.status == OK or not results[name].choices:
                    results[name] = second
            left -= time.monotonic() - start
            media = self._enrich(media, results.values())
            self._redecide(media, results)

        confirmed = self._ask(media, results, choose)
        # works decided after their provider's round still need their list
        late = {n: r.work for n, r in results.items() if r.work and r.status == NO_RESULTS
                and r.choices}
        if late and not self.cancelled():
            results.update(self._round(media, ids, late, max(left, self.config.search_time / 2)))

        for name, result in results.items():
            if result.status == OK and result.work:
                self.cache.put_work(key, name, result.work, name in confirmed)
            elif hits[name] and not hits[name][1] and result.status in (NO_RESULTS, PARSE_ERROR):
                self.cache.drop_work(key, name)  # an automatic choice that led nowhere
        subtitles = matching.rank_subtitles(
            media, [s for r in results.values() for s in r.subtitles],
            self.config.prefs, self.config.enabled, self.log)
        return SearchReport(subtitles, [results[n] for n in self.config.enabled])

    def _unavailable(self, name):
        if not PROVIDERS[name].is_configured(self._settings(name)):
            return ProviderResult(name, NOT_CONFIGURED)
        seconds = self.cache.cooldown(name)
        return ProviderResult(name, RATE_LIMITED, f"{int(seconds)}s") if seconds > 0 else None

    @staticmethod
    def _pool(media, works):
        """The media's ids plus those of works taken to be it."""
        found = list(media.external_ids)
        for work in works:
            found += [i for i in work.external_ids if i not in found]
        return found

    def _enrich(self, media, results):
        """Media with the ids and titles of the works and subtitles found."""
        works = [r.work for r in results if r.work and r.work.confidence >= matching.ACCEPT]
        pool = self._pool(media, works)
        for result in results:
            if not result.work:  # subtitle-level providers prove ids by their hits
                for sub in result.subtitles:
                    pool += [i for i in sub.external_ids if i not in pool]
        titles = [t for w in works for t in (w.title, *w.aliases)]
        # a Chinese-only library learns the name that release names use
        latin = next((form for t in titles for form in sorted(matching.title_forms(t))
                      if form.isascii()), "")
        return replace(media, external_ids=pool, original_title=media.original_title or latin,
                       aliases=list(dict.fromkeys([*media.aliases, *titles])))

    @staticmethod
    def _redecide(media, results):
        for result in results.values():
            if result.choices and not result.work:
                result.work, result.choices = matching.judge_works(media, result.choices)

    @staticmethod
    def _supplement_helps(name, result, ids, named):
        """A second search pays off when the first came to nothing, or went
        by text only, and an id it can look up is known by now; or when a
        text search found nothing and the original title is known by now."""
        caps = PROVIDERS[name].capabilities
        fresh = any(i.namespace in caps.id_namespaces
                    and (i.namespace, i.value) not in result.used_ids for i in ids)
        by_text = not caps.works and not result.used_ids and result.status == OK
        nothing = result.status == NO_RESULTS and not result.work
        return (fresh and (by_text or nothing)) or (named and nothing and not caps.works)

    def _ask(self, media, results, choose):
        """Let the user settle what is still open; returns the names whose
        work the user confirmed."""
        open_names = [n for n, r in results.items() if r.choices and not r.work]
        if not open_names or not choose or self.cancelled():
            return set()
        rows = []
        for work in (w for n in open_names for w in results[n].choices):
            if not any(work.provider != row.provider and matching.same_work(work, row)
                       for row in rows):
                rows.append(work)
        rows.sort(key=lambda w: -w.confidence)
        index = choose(rows)
        if index is None or not 0 <= index < len(rows):
            for name in open_names:
                results[name].choices = []
            return set()
        picked, confirmed = rows[index], set()
        for name in open_names:
            match = next((w for w in results[name].choices if w is picked), None) or \
                next((w for w in results[name].choices if matching.same_work(w, picked)), None)
            results[name].work = match and replace(match, confidence=1.0)
            if match:
                confirmed.add(name)
        return confirmed

    def _round(self, media, ids, works, seconds):
        """Run the named providers at once: {name: ProviderResult}. A provider
        that outlives the time is reported as a timeout and left behind; its
        thread ends by itself at its next request or read."""
        stop = threading.Event()
        deadline = time.monotonic() + seconds
        pool = ThreadPoolExecutor(max_workers=max(1, len(works)))
        futures = {pool.submit(self._run, name, media, ids, work, Budget(seconds, cancelled=stop)):
                   name for name, work in works.items()}
        pending, results = set(futures), {}
        try:
            while pending and time.monotonic() < deadline and not self.cancelled():
                done, pending = wait(pending, timeout=0.2, return_when=FIRST_COMPLETED)
                results.update((futures[f], f.result()) for f in done)
        finally:
            stop.set()
            pool.shutdown(wait=False)
        status = CANCELLED if self.cancelled() else TIMEOUT
        results.update((futures[f], ProviderResult(futures[f], status)) for f in pending)
        return results

    def _run(self, name, media, ids, work, budget):
        """One provider's search on its worker thread; never raises."""
        start = time.monotonic()
        try:
            result = self._search_provider(name, media, ids, work, budget)
        except ProviderError as e:
            result = ProviderResult(name, e.status, e.reason)
            if e.status == RATE_LIMITED:
                self.cache.set_cooldown(name, e.retry_after or DEFAULT_COOLDOWN)
        except Exception as e:  # a changed page must not take the other providers down
            self.log(f"{name}: {type(e).__name__}: {e}")
            result = ProviderResult(name, PARSE_ERROR, type(e).__name__)
        result.elapsed = round(time.monotonic() - start, 2)
        self.log(f"{name}: {result.status}, {len(result.subtitles)} subtitles, "
                 f"{len(result.choices)} choices, {result.elapsed}s")
        return result

    def _search_provider(self, name, media, ids, work, budget):
        provider = self._provider(name, budget)
        caps = provider.capabilities
        used = {(i.namespace, i.value) for i in ids if i.namespace in caps.id_namespaces}

        def key():
            # by what was asked, not by what this search has learnt since
            return search_key(self._asked, name, {**self._settings(name),
                                                  "ids": [] if caps.works else sorted(used),
                                                  "work": work.provider_work_id if work else ""})

        cached = self.cache.get_search(key()) if work or not caps.works else None
        if cached:
            return ProviderResult(name, work=work, subtitles=cached, used_ids=used)
        if caps.works and not work:
            work, choices = self._find_work(provider, media, ids)
            if not work:
                return ProviderResult(name, NO_RESULTS, choices=choices, used_ids=used)
        subtitles = provider.search_subtitles(media, work, ids)
        if not work:
            subtitles = [s for s in subtitles if matching.belongs(media, s)]
        elif work.season is not None:
            for sub in subtitles:  # the page is the season's; the name may not say so
                if sub.season is None and not coverage(sub.title).seasons:
                    sub.season = work.season
        if subtitles:
            self.cache.put_search(key(), name, subtitles)
        return ProviderResult(name, OK if subtitles else NO_RESULTS, work=work,
                              subtitles=subtitles, used_ids=used)

    @staticmethod
    def _find_work(provider, media, ids):
        """(work or None, choices). Opens a few work pages when the listing
        alone leaves it open."""
        work, choices = matching.judge_works(media, provider.discover_works(media, ids))
        if work or not choices:
            return work, choices
        checked = [provider.verify_work(w) for w in choices[:VERIFY_WORKS]]
        return matching.judge_works(media, checked + choices[VERIFY_WORKS:])

    # ---- download ----

    def download(self, name, ref, dest, backend=None):
        """Fetch and unpack one subtitle into dest: DownloadResult."""
        budget = Budget(DOWNLOAD_TIME)
        try:
            downloaded = self._in_thread(lambda: self._provider(name, budget).download(ref),
                                         budget)
        except ProviderError as e:
            return DownloadResult(e.status, e.reason, page_url=e.page_url)
        except Exception as e:
            self.log(f"{name}: {type(e).__name__}: {e}")
            return DownloadResult(PARSE_ERROR, type(e).__name__)
        return archive.unpack(downloaded, dest, backend)

    def _in_thread(self, call, budget):
        """Run a blocking call so that cancelling takes effect at once."""
        pool = ThreadPoolExecutor(max_workers=1)
        future = pool.submit(call)
        try:
            while not future.done():
                if self.cancelled():
                    raise ProviderError(CANCELLED)
                budget.check()
                wait([future], timeout=0.2)
            return future.result()
        finally:
            budget.cancel()
            pool.shutdown(wait=False)

    # ---- health ----

    def health(self, names):
        """{name: [HealthStep]} of the named providers, checked at once."""
        def check(name):
            if name not in self.config.enabled:
                return [HealthStep("config", DISABLED)]
            if not PROVIDERS[name].is_configured(self._settings(name)):
                return [HealthStep("config", NOT_CONFIGURED)]
            try:
                return self._provider(name, Budget(HEALTH_TIME, cancelled=stop)).health_check()
            except Exception as e:
                return [HealthStep("search", PARSE_ERROR, reason=type(e).__name__)]

        stop = threading.Event()
        pool = ThreadPoolExecutor(max_workers=max(1, len(names)))
        futures = {name: pool.submit(check, name) for name in names}
        deadline = time.monotonic() + HEALTH_TIME + 2
        while not self.cancelled() and time.monotonic() < deadline \
                and not all(f.done() for f in futures.values()):
            time.sleep(0.1)
        stop.set()
        pool.shutdown(wait=False)
        return {name: f.result() if f.done() else [HealthStep("search", TIMEOUT)]
                for name, f in futures.items()}
