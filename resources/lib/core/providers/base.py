# -*- coding: utf-8 -*-
"""The provider contract. docs/providers.md explains how to add one."""
import time
from dataclasses import dataclass

from ..http import HttpClient, noop_log
from ..models import OK, PARSE_ERROR, HealthStep, ProviderError


@dataclass(frozen=True)
class Capabilities:
    """What a provider can do; the search is planned by it."""
    works: bool = False              # discover_works: the site lists works, not only subtitles
    id_namespaces: tuple = ()        # external ids it can look a work or subtitles up by
    whole_work: bool = False         # a work's list is the same whatever episode plays
    file_hash: bool = False          # uses MediaContext.movie_hash
    required_settings: tuple = ()    # settings without which it cannot run


class Provider:
    """One subtitle site.

    An instance serves one task (a search, a download or a health check) on
    one thread. It raises ProviderError for every known failure, never
    touches the GUI, the cache or another provider, and never decides
    between works: matching does that for all of them.
    """
    name = ""                        # stable key: settings, cache, plugin URLs
    label = ""                       # shown to the user
    capabilities = Capabilities()
    http_headers = None              # None: browser-like
    http_interval = 0.0              # minimum seconds between two requests

    def __init__(self, settings, budget, log=noop_log, proxy=""):
        self.settings = settings     # plain dict of this provider's settings
        self.log = lambda message: log(f"{self.name}: {message}")
        self.http = HttpClient(budget, headers=self.http_headers, log=self.log,
                               timeout=settings.get("timeout") or 10,
                               interval=self.http_interval, proxy=proxy)

    @classmethod
    def is_configured(cls, settings):
        return all(settings.get(key) for key in cls.capabilities.required_settings)

    # ---- search ----

    def discover_works(self, media, ids):
        """WorkCandidates for the media, unscored and unfiltered, at most a
        few pages of them. `ids` are the shareable ExternalIds; a provider
        that can open a work by id returns just that one. Only called when
        capabilities.works."""
        raise NotImplementedError

    def verify_work(self, work):
        """The candidate with what its own page adds (external ids, year,
        aliases). Asked for the work about to be chosen, and for a few
        more when the listing leaves it open. The default has nothing to add."""
        return work

    def search_subtitles(self, media, work, ids):
        """SubtitleCandidates. `work` is the chosen WorkCandidate, or None
        for providers without works, which search by ids or text. Rows that
        clearly belong to other episodes may be left out; matching filters
        again anyway. May extend work.external_ids from the page it reads."""
        raise NotImplementedError

    # ---- download ----

    def download(self, ref):
        """DownloadedFile for a SubtitleCandidate.download_ref. The bytes are
        validated by the caller. Raises CHALLENGE_REQUIRED with page_url when
        the site wants a person."""
        raise NotImplementedError

    # ---- health ----

    def health_steps(self):
        """(stage, callable) pairs, cheap and without spending download quota."""
        raise NotImplementedError

    def health_check(self):
        """HealthSteps; a failed stage does not stop the later ones."""
        steps = []
        for stage, call in self.health_steps():
            start, status, reason = time.monotonic(), OK, ""
            try:
                call()
            except ProviderError as e:
                status, reason = e.status, e.reason
            except Exception as e:  # a changed page; the other stages still count
                status, reason = PARSE_ERROR, type(e).__name__
            steps.append(HealthStep(stage, status, round(time.monotonic() - start, 2), reason))
        return steps
