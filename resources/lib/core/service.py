# -*- coding: utf-8 -*-
"""The use cases: search all providers at once, download one subtitle, check health.

A search is one loop over the providers' tasks. Each provider finds a work,
lists its subtitles and is done; one that searches by text lists at once.
Whatever a task brings in is shared: it may settle a provider that could not
decide between works, or make one search of another worth repeating. Only
when all are at rest and one is still undecided is the user asked, once.
"""
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field, replace

from . import archive, identity, matching
from .cache import DOWNLOAD, SEARCH, SILENCE, search_key
from .http import Budget
from .models import (DISABLED, NETWORK_ERROR, NO_RESULTS, NOT_CONFIGURED, OK, PARSE_ERROR,
                     RATE_LIMITED, TIMEOUT, UNDECIDED, DownloadResult, HealthStep, ProviderError,
                     ProviderResult, noop_log)
from .names import one, parse
from .providers.registry import PROVIDERS

VERIFY_WORKS = 3            # work pages one provider may open to tell candidates apart
LIST_TIME = 8               # seconds a provider gets at least for what follows its first step
DOWNLOAD_TIME = 60
HEALTH_TIME = 40            # a few steps, each of which may run into the HTTP timeout
POLL = 0.2                  # seconds between two looks at the user's cancelling
DEFAULT_COOLDOWN = 60       # after a rate limit that states no waiting time
SILENCE_COOLDOWN = 300      # a site that did not answer while others did
MAX_DOWNLOAD_COOLDOWN = 900  # a daily quota may end sooner: the user can sign in


def _told(media):
    """What a correction is remembered by; the episode is always Kodi's."""
    return {name: getattr(media, name) for name in ("title", "media_type", "year", "season")}


@dataclass
class Config:
    """Everything the user can set that the core needs."""
    enabled: list = field(default_factory=lambda: list(PROVIDERS))   # in display order
    providers: dict = field(default_factory=dict)    # name -> settings for Provider
    prefs: dict = field(default_factory=dict)        # see matching.rank_subtitles
    search_time: float = 25
    proxy: str = ""                                  # URL for every request


@dataclass
class SearchReport:
    """Ranked subtitles and how each provider fared."""
    subtitles: list = field(default_factory=list)
    results: list = field(default_factory=list)      # ProviderResult, in display order

    @property
    def answered(self):
        """Whether any site could say what it has."""
        return any(r.status in (OK, NO_RESULTS, UNDECIDED) for r in self.results)


class Runner:
    """Runs provider calls on threads and waits for all of them in one loop.

    A call that outlives its budget, or the user's patience, is left behind;
    its thread ends by itself at its next request or read.
    """

    def __init__(self, cancelled, log):
        self._cancelled, self._log = cancelled, log
        self._stop = threading.Event()      # shared by every budget
        self._pool = ThreadPoolExecutor(max_workers=len(PROVIDERS))
        self._running = {}                  # future -> (name, budget, start)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._pool.shutdown(wait=False)

    def budget(self, seconds):
        return Budget(seconds, cancelled=self._stop)

    def start(self, name, budget, call, *args):
        self._running[self._pool.submit(call, *args)] = name, budget, time.monotonic()

    def finished(self):
        """Yield (name, what the call returned, or a ProviderError) as calls
        end. More calls may be started meanwhile."""
        while self._running:
            wait(self._running, timeout=POLL, return_when=FIRST_COMPLETED)
            if self._cancelled():
                self._stop.set()
            for future, (name, budget, start) in list(self._running.items()):
                try:
                    if not future.done():
                        budget.check()
                        continue
                    outcome = future.result()
                except ProviderError as e:
                    outcome = e
                except Exception as e:  # a changed page must not take the others down
                    self._log(f"{name}: {type(e).__name__}: {e}")
                    outcome = ProviderError(PARSE_ERROR, type(e).__name__)
                del self._running[future]
                self._log(f"{name}: took {time.monotonic() - start:.2f}s")
                yield name, outcome


class Service:
    """`cache` is a cache.Cache; `cancelled` a callable polled while waiting."""

    def __init__(self, config, cache, log=noop_log, cancelled=lambda: False):
        self.config, self.cache, self.log, self.cancelled = config, cache, log, cancelled

    def settings(self, name):
        return self.config.providers.get(name, {})

    def configured(self, name):
        return PROVIDERS[name].is_configured(self.settings(name))

    def provider(self, name, budget):
        return PROVIDERS[name](self.settings(name), budget, log=self.log,
                               proxy=self.config.proxy)

    def runner(self):
        return Runner(self.cancelled, self.log)

    def check_cooldown(self, name, kind):
        seconds = self.cache.cooldown(name, kind)
        if seconds > 0:
            raise ProviderError(RATE_LIMITED, f"{int(seconds)}s", retry_after=seconds)

    # ---- search ----

    def search(self, media, item_key, choose=None):
        """SearchReport for the media. `item_key` is cache.media_key of what
        is playing, which the answers are remembered for. `choose(works)`
        asks the user to pick a WorkCandidate and returns its index or None;
        without it an undecided provider contributes nothing."""
        with self.runner() as runner:
            return _Search(self, runner, media, item_key).run(choose)

    def correct(self, item_key, media):
        """Remember what the user says an item is, and let its works be chosen
        anew: with the same details, the work is what was wrong."""
        self.cache.forget_works(item_key)
        self.cache.put_correction(item_key, _told(media))

    def recall(self, item_key, media):
        """The playing media with the user's earlier correction. One that says
        nothing new must not cost it the ids and names that Kodi knows."""
        told = self.cache.get_correction(item_key)
        if told in (None, _told(media)):
            return media
        return replace(media, **told, original_title="", aliases=[], external_ids=[])

    # ---- download ----

    def download(self, name, ref, dest, backend=None):
        """Fetch and unpack one subtitle into dest: DownloadResult."""
        def fetch():
            self.check_cooldown(name, DOWNLOAD)
            return self.provider(name, budget).download(ref)

        with self.runner() as runner:
            budget = runner.budget(DOWNLOAD_TIME)
            runner.start(name, budget, fetch)
            (_, outcome), = runner.finished()
        if not isinstance(outcome, ProviderError):
            return archive.unpack(outcome, dest, backend)
        if outcome.status == RATE_LIMITED:
            self.cache.set_cooldown(name, DOWNLOAD, min(outcome.retry_after or DEFAULT_COOLDOWN,
                                                        MAX_DOWNLOAD_COOLDOWN))
        return DownloadResult(outcome.status, outcome.reason, page_url=outcome.page_url)

    # ---- health ----

    def health(self, names):
        """{name: [HealthStep]} of the named providers, checked at once."""
        steps = dict.fromkeys(names)    # in the order asked for
        with self.runner() as runner:
            for name in names:
                if name not in self.config.enabled:
                    steps[name] = [HealthStep("config", DISABLED)]
                elif not self.configured(name):
                    steps[name] = [HealthStep("config", NOT_CONFIGURED)]
                else:
                    budget = runner.budget(HEALTH_TIME)
                    runner.start(name, budget, self.provider(name, budget).health_check)
            for name, outcome in runner.finished():
                steps[name] = [HealthStep("search", outcome.status, reason=outcome.reason)] \
                    if isinstance(outcome, ProviderError) else outcome
        return steps


class _Search:
    """One search. A provider is either at work, on one task, or at rest with
    its latest ProviderResult in `results`."""

    def __init__(self, service, runner, media, item_key):
        self.service, self.runner, self.item_key = service, runner, item_key
        self.config, self.cache, self.log = service.config, service.cache, service.log
        self.asked = self.media = media     # as it came in; with all that was learnt since
        self.ids = []           # of the media, those that other sites can be asked with
        self.providers = {}     # name -> Provider, one instance for the whole search
        self.results = {}
        self.repeated = {}      # name -> result of its first search, once it searches again
        self.answer = None      # the work the user chose, now or in an earlier search
        self.end = time.monotonic() + self.config.search_time + LIST_TIME

    def run(self, choose):
        stored = self._stored_works()
        self.answer = next((work for work, chosen in stored.values() if chosen), None)
        self._learn([work for work, _ in stored.values()])
        for name in self.config.enabled:
            if self.service.configured(name):
                budget = self.runner.budget(self.config.search_time)
                self.providers[name] = self.service.provider(name, budget)
                self._start(name, stored[name][0] if name in stored else None)
            else:
                self.results[name] = ProviderResult(name, NOT_CONFIGURED)
        self._work_off()
        if self._ask(choose):
            self._work_off()
        self._remember_silence()
        results = [self.results[name] for name in self.config.enabled]
        subtitles = matching.rank_subtitles(self.media, [s for r in results for s in r.subtitles],
                                            self.config.prefs, self.config.enabled, self.log)
        return SearchReport(subtitles, results)

    def _stored_works(self):
        """{name: (work, whether the user chose it)} of earlier searches."""
        stored = {name: self.cache.get_work(self.item_key, name) for name in self.config.enabled}
        # Another film can share the key. The work's title may have been learnt
        # from another site, so it does not count against it.
        return {name: hit for name, hit in stored.items() if hit and matching.verdict(
            replace(self.media, aliases=[*self.media.aliases, hit[0].title]), hit[0])}

    # ---- the loop ----

    def _start(self, name, work=None):
        """Put a provider to work: on the list of its work, else on a search."""
        provider = self.providers[name]
        budget = provider.http.budget
        if self.results.pop(name, None):    # not its first step
            budget.extend(min(time.monotonic() + LIST_TIME, self.end))
        news, ids, first = self.media, self.ids, self.repeated.get(name)
        if first:       # what it had the first time would find the same again
            ids = [i for i in ids if (i.namespace, i.value) not in first.used_ids]
            news = replace(news, title="", original_title=self._new_title(first), aliases=[])
        result = ProviderResult(name, work=work, used_titles=self.media.titles, used_ids={
            (i.namespace, i.value) for i in self.ids
            if i.namespace in provider.capabilities.id_namespaces})
        call = self._find if provider.capabilities.works and not work else self._list
        self.runner.start(name, budget, call, provider, result, self.media, news, ids)

    def _work_off(self):
        """Take in results and start what they make possible, until all rest."""
        for name, outcome in self.runner.finished():
            self._take(name, outcome)
            self._go_on()

    def _take(self, name, outcome):
        result = outcome
        if isinstance(outcome, ProviderError):
            self.log(f"{name}: {outcome}")
            result = ProviderResult(name, outcome.status)
            if outcome.status == RATE_LIMITED:
                self.cache.set_cooldown(name, SEARCH, outcome.retry_after or DEFAULT_COOLDOWN)
        else:
            self.log(f"{name}: {result.status}, {len(result.subtitles)} subtitles, "
                     f"{len(result.choices)} choices")
        first = self.repeated.get(name)
        if first:       # it is only replaced by something better
            self.repeated[name] = None
            if (first.subtitles or first.choices) and not (result.work or result.subtitles):
                result = first
        self.results[name] = result
        self._learn([result.work] if result.work else [], result.subtitles)
        if result.work and result.status == OK:
            self.cache.put_work(self.item_key, name, result.work, False)

    def _go_on(self):
        """Start the next step of every provider at rest that has one."""
        for name, result in list(self.results.items()):
            if result.status == UNDECIDED:
                work = result.work or self._settle(result)
                if work:
                    self._start(name, work)
                    continue
            if name not in self.repeated and self._repeat_helps(result):
                self.log(f"{name}: searching again with what others found")
                self.repeated[name] = result
                self._start(name)

    def _settle(self, result):
        """The work of an undecided provider by what is known now, or None."""
        if not self.answer:
            work, result.choices = matching.judge_works(self.media, result.choices)
            return work
        work = matching.answer_among(self.media, self.answer, result.choices)
        if work:
            self.cache.put_work(self.item_key, result.provider, work, True)
        return work

    def _new_title(self, result):
        """The title for release names, "" when the result was found with it."""
        title = self.media.original_title
        return "" if title in result.used_titles else title

    def _repeat_helps(self, result):
        """A second search pays off when the first came to nothing, or went
        by text only, and another source has an id it can look up; or when a
        text search found nothing and a Latin title is known by now."""
        caps = PROVIDERS[result.provider].capabilities
        nothing = result.status in (NO_RESULTS, UNDECIDED) and not result.work
        by_text = result.status == OK and not caps.works and not result.used_ids
        fresh = any(i.namespace in caps.id_namespaces and i.source != result.provider
                    and (i.namespace, i.value) not in result.used_ids for i in self.ids)
        return (fresh and (by_text or nothing)) or (
            nothing and not caps.works and bool(self._new_title(result)))

    def _ask(self, choose):
        """Let the user settle what is still open; whether that was done. A site
        lacks the work when an earlier answer did not fit it, or when another
        site has decided and it only lists works with longer or shorter titles."""
        decided = any(result.work for result in self.results.values())
        least = matching.DOUBTED if decided else matching.POSSIBLE
        rows = []
        for name in self.config.enabled:
            result = self.results[name]
            if result.status == UNDECIDED and any(
                    matching.verdict(self.media, work) >= least for work in result.choices):
                # what an answer above settles for this site needs no row of its own
                settled = [matching.answer_among(self.media, row, result.choices) for row in rows]
                rows += [work for work in result.choices if work not in settled]
        if not rows or self.answer or not choose or self.service.cancelled():
            return False
        _, rows = matching.judge_works(self.media, rows)
        index = choose(rows)
        if index is None or not 0 <= index < len(rows):
            return False
        self.answer = answer = rows[index]
        self.end = time.monotonic() + LIST_TIME
        # at once: its list may fail, the answer stays right
        self.cache.put_work(self.item_key, answer.provider, answer, True)
        self._learn([answer])
        self._start(answer.provider, answer)
        self._go_on()
        return True

    def _learn(self, works, subtitles=()):
        """Add the ids and titles of works taken to be the media, and the ids
        of text hits. A hit proves nothing by its text alone, but one known id
        vouches for its others."""
        media = self.media
        vouched = [s for s in subtitles if any(identity.relation(a, b) == "same" for a in
                                               media.external_ids for b in s.external_ids)]
        ids = [i for found in (*works, *vouched) for i in found.external_ids]
        titles = [t for w in works for t in (w.title, *w.aliases)]
        original = media.original_title
        if not any(map(matching.is_latin, media.titles)):   # learn what release names use
            original = next((name for title in titles for name in parse(title).titles
                             if matching.is_latin(name)), original)
        aliases = filter(None, (*media.aliases, media.original_title, *titles))
        self.media = replace(media, original_title=original, aliases=list(dict.fromkeys(aliases)),
                             external_ids=list(dict.fromkeys((*media.external_ids, *ids))))
        self.ids = identity.shareable(self.media.external_ids, self.media)

    def _remember_silence(self):
        """Spare the next searches the wait for a site that is down. When
        nobody answered, the fault is more likely in our own network."""
        if any(p.http.answered for p in self.providers.values()):
            for name, provider in self.providers.items():
                # None: it was not asked, so there is nothing new to remember
                if self.results[name].status == TIMEOUT and provider.http.answered is False:
                    self.cache.set_cooldown(name, SILENCE, SILENCE_COOLDOWN)

    # ---- one provider's steps, on its thread ----

    def _check_cooldowns(self, name):
        self.service.check_cooldown(name, SEARCH)
        if self.cache.cooldown(name, SILENCE) > 0:
            raise ProviderError(TIMEOUT, "it did not answer a few minutes ago")

    # Each fills in the result. The site is asked with `news` and `ids`, and
    # what it answers is judged by all that is known of the media.

    def _find(self, provider, result, media, news, ids):
        """UNDECIDED with the work, whose list is still to come, or with the
        choices; NO_RESULTS without either."""
        self._check_cooldowns(provider.name)
        result.work, result.choices = find_work(provider, media,
                                                provider.discover_works(news, ids))
        result.status = UNDECIDED if result.choices else NO_RESULTS
        return result

    def _list(self, provider, result, media, news, ids):
        """The subtitles of the work, or those found by ids and text."""
        name, settings, work = provider.name, self.service.settings(provider.name), result.work
        if work:
            key = search_key(name, settings, work.provider_work_id,
                             None if provider.capabilities.whole_work else self.asked)
        else:   # by what was asked: the next search starts without what this one has learnt
            key = search_key(name, settings, sorted(result.used_ids), self.asked)
        subtitles = self.cache.get_search(key)
        if not subtitles:
            self._check_cooldowns(name)
            subtitles = provider.search_subtitles(news, work, ids)
            if not work:
                subtitles = [s for s in subtitles if matching.belongs(media, s)]
            for sub in subtitles:   # its name counts before the page that it stands on
                if sub.season is None:
                    named = parse(sub.title).seasons
                    sub.season = one(named) if named or not work else work.season
            if subtitles:
                self.cache.put_search(key, subtitles)
        result.status, result.subtitles = OK if subtitles else NO_RESULTS, subtitles
        return result


def find_work(provider, media, queries):
    """(work or None, plausible works). `queries` gives one list of works per
    query; the next one is only made while no work is likely. A listing may
    leave out year, type and ids, so no work is taken before its own page has
    been read; a few more pages are read when it is not clear which one it is."""
    work, choices = None, []
    listed = {}                 # by work id, as its own page has it once that is read
    read, failed = set(), set()     # work ids
    queries = iter(queries)
    while not choices or matching.verdict(media, choices[0]) < matching.LIKELY:
        try:
            works = next(queries)
        except StopIteration:
            break
        except ProviderError as e:
            if not choices:
                raise
            provider.log(f"a later query failed: {e}")  # what the earlier ones found is still good
            break
        for listing in works:
            listed.setdefault(listing.provider_work_id, listing)
        while True:
            work, choices = matching.judge_works(media, list(listed.values()))
            if work:
                unread = [work] if work.provider_work_id not in read else []
            else:
                unread = [w for w in choices if w.provider_work_id not in read | failed]
                unread = unread[:max(0, VERIFY_WORKS - len(read | failed))]
            if not unread:
                break
            for candidate in unread:
                try:
                    listed[candidate.provider_work_id] = provider.verify_work(candidate)
                    read.add(candidate.provider_work_id)
                except ProviderError as e:
                    provider.http.budget.check()
                    if work or e.status not in (NETWORK_ERROR, PARSE_ERROR, TIMEOUT):
                        raise
                    failed.add(candidate.provider_work_id)  # still a choice for the user
    return work, choices
