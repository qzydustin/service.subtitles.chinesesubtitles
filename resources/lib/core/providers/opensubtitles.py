# -*- coding: utf-8 -*-
"""OpenSubtitles (opensubtitles.com REST API), searched by external id first.
API: https://opensubtitles.stoplight.io/docs/opensubtitles-api/"""
import calendar
import re
import time
import urllib.parse

from ..http import MAX_FILE_BYTES, filename_from_headers, ok
from ..identity import find, make_id
from ..matcher import release_titles
from ..models import (AUTH_FAILED, DOWNLOAD_UNAVAILABLE, FORMATS, MOVIE, NO_RESULTS, PARSE_ERROR,
                      RATE_LIMITED, SCOPE_EPISODE, SCOPE_MOVIE, SCOPE_SERIES, SCOPE_UNKNOWN, TV,
                      DownloadedFile, ExternalId, MediaContext, ProviderError, SubtitleCandidate)
from .base import Capabilities, Provider

VERSION = "2.0.0"
USER_AGENT = f"ChineseSub v{VERSION}"  # the form the API asks for
API_KEY = "xZAH8TxWCO6x1pmxgqI6tMhmneNNvYQd"  # the add-on's own consumer key; it identifies the program, not the user
API_HOST = "api.opensubtitles.com"
VIP_HOST = "vip-api.opensubtitles.com"
MAX_PAGES = 2
LANGUAGES = {"zh-cn": ["chs"], "zh-tw": ["cht"], "zh-ca": ["yue"],
             "ze": []}  # "Chinese bilingual": which languages it does not say
SCOPES = {"movie": SCOPE_MOVIE, "episode": SCOPE_EPISODE, "tvshow": SCOPE_SERIES}
HEALTH_MEDIA = MediaContext(media_type=MOVIE, title="Interstellar", year=2014)
HEALTH_IDS = [ExternalId("imdb", "tt0816692", SCOPE_MOVIE)]


def _query(media, ids):
    """Search parameters: ids when there are any, else the title."""
    def by_id(prefix, *scopes):
        eid = find(ids, "imdb", *scopes) or find(ids, "tmdb", *scopes)
        # the API wants plain numbers without leading zeros
        return {f"{prefix}{eid.namespace}_id": int(eid.value.lstrip("t"))} if eid else None

    numbers = {key: value for key, value in (("season_number", media.season),
                                             ("episode_number", media.episode))
               if value is not None}
    if media.media_type == TV:
        # the docs favour series id plus numbers, and an episode's own id sent alone
        params, episode = by_id("parent_", SCOPE_SERIES), by_id("", SCOPE_EPISODE)
        if episode and not (params and len(numbers) == 2):
            params = episode
        elif params:
            params.update(numbers)
    else:
        params = by_id("", SCOPE_MOVIE)
        if params:
            params["type"] = "movie"
    if not params:
        params = {"query": [*release_titles(media.titles), media.video_filename][0].lower()}
        if media.media_type == TV:
            params.update(numbers, type="episode")
        else:
            if media.year:  # not for TV: the API compares the episode's year
                params["year"] = media.year
            if media.media_type == MOVIE:
                params["type"] = "movie"
    if media.movie_hash:
        params["moviehash"] = media.movie_hash
    return {**params, "languages": ",".join(sorted(LANGUAGES))}


def _external_ids(details, source):
    """The ids of a result's feature: its own, and its series' for an episode."""
    scope = SCOPES.get((details.get("feature_type") or "").lower(), SCOPE_UNKNOWN)
    own = {"scope": scope}
    if scope == SCOPE_EPISODE:
        own.update(season=details.get("season_number"), episode=details.get("episode_number"))
    ids = [make_id(namespace, details.get(f"{prefix}{namespace}_id"), source=source,
                   confidence=0.9, **fields)
           for prefix, fields in (("", own), ("parent_", {"scope": SCOPE_SERIES}))
           for namespace in ("imdb", "tmdb")]
    return [eid for eid in ids if eid]


class OpenSubtitles(Provider):
    name = "opensubtitles"
    label = "OpenSubtitles"
    capabilities = Capabilities(id_namespaces=("imdb", "tmdb"), file_hash=True)
    http_headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._host, self._token = API_HOST, ""  # both change with a login

    @classmethod
    def is_configured(cls, settings):
        return bool(API_KEY)

    def _call(self, method, path, params=None, json=None):
        """The JSON reply of an endpoint. Sorted parameters with bare commas
        are the canonical form; the API redirects others to it."""
        auth = {"Api-Key": API_KEY}
        if self._token:
            auth["Authorization"] = f"Bearer {self._token}"
        query = "?" + urllib.parse.urlencode(sorted(params.items()), safe=",") if params else ""
        resp = self.http.request(method, f"https://{self._host}/api/v1{path}{query}", json=json,
                                 auth=auth)
        if resp.status == 403 and "cannot consume" in resp.text:
            raise ProviderError(AUTH_FAILED, "the API key was refused")
        if resp.status == 406:
            self._refused(resp.json())
        return ok(resp).json()

    @staticmethod
    def _refused(reply):
        """406 is a used-up download quota, or a file that cannot be had."""
        message = reply.get("message") or "HTTP 406"
        reset = re.findall(r"\d+", reply.get("reset_time_utc") or "")[:6]
        if not reset:
            raise ProviderError(DOWNLOAD_UNAVAILABLE, message)
        wait = None
        if len(reset) == 6:
            wait = max(0, int(calendar.timegm(tuple(map(int, reset))) - time.time()))
        raise ProviderError(RATE_LIMITED, message, retry_after=wait)

    def _login(self):
        """Sign in when the user gave an account; once, since it is rate limited."""
        if self._token or not (self.settings.get("username") and self.settings.get("password")):
            return
        reply = self._call("POST", "/login", json={"username": self.settings["username"],
                                                   "password": self.settings["password"]})
        if not reply.get("token"):
            raise ProviderError(PARSE_ERROR, "login without a token")
        self._token = reply["token"]
        if reply.get("base_url") == VIP_HOST:  # keys go to no other host
            self._host = VIP_HOST

    # ---- search ----

    def search_subtitles(self, media, work, ids):
        by_id, by_text = _query(media, ids), _query(media, [])
        found = self._search(by_id)
        if not found and by_text != by_id:  # not every entry is linked to its ids
            found = self._search(by_text)
        return found

    def _search(self, params):
        found = []
        for page in range(1, MAX_PAGES + 1):
            if page > 1:  # the first page is the default
                params = {**params, "page": page}
            try:
                reply = self._call("GET", "/subtitles", params)
            except ProviderError:
                if found:  # the first page is still good
                    break
                raise
            for row in reply["data"]:
                found += self._candidates(row["attributes"])
            if page >= (reply.get("total_pages") or 1):
                break
        return found

    def _candidates(self, sub):
        """One candidate per file; its id is the file's, which is what downloads."""
        details, files = sub.get("feature_details") or {}, sub.get("files") or []
        language = (sub.get("language") or "").lower()
        uploader = sub.get("uploader") or {}
        ai, machine = sub.get("ai_translated"), sub.get("machine_translated")
        for file in files:
            name = file.get("file_name") or ""
            ext = name.rsplit(".", 1)[-1].lower()
            release = sub.get("release") or ""
            title = (name or release) if len(files) > 1 else (release or name)
            yield SubtitleCandidate(
                provider=self.name, provider_subtitle_id=str(file["file_id"]),
                download_ref=str(file["file_id"]), page_url=sub.get("url") or "",
                title=" ".join((title or details.get("movie_name") or details.get("title")
                                or "").split()),
                work_title=details.get("parent_title") or details.get("title") or "",
                work_year=details.get("year") or None,
                langs=list(LANGUAGES.get(language, [])),
                bilingual=True if language == "ze" else None,
                formats=[ext] if ext in FORMATS else [],
                origins=["ai"] if ai else ["machine"] if machine else [],
                group="" if uploader.get("rank") == "anonymous" else uploader.get("name") or "",
                season=details.get("season_number"), episode=details.get("episode_number"),
                downloads=sub.get("download_count"),
                hash_match=bool(sub.get("moviehash_match")),
                machine_translated=machine, ai_translated=ai,
                hearing_impaired=sub.get("hearing_impaired"),
                external_ids=_external_ids(details, self.name))

    # ---- download ----

    def download(self, ref):
        """Asking for the link is what spends the quota. The link itself is
        temporary and signed: it is fetched at once, without credentials."""
        self._login()
        reply = self._call("POST", "/download", json={"file_id": int(ref)})
        if not reply.get("link"):
            raise ProviderError(DOWNLOAD_UNAVAILABLE, reply.get("message") or "no download link")
        resp = ok(self.http.get(reply["link"], max_bytes=MAX_FILE_BYTES))
        name = reply.get("file_name") or filename_from_headers(
            resp.headers.get("Content-Disposition"), url=reply["link"], default="subtitle.srt")
        return DownloadedFile(name, resp.content)

    # ---- health ----

    def health_steps(self):
        return [("auth", self._check_auth), ("search", self._check_search)]

    def _check_auth(self):
        """/features needs a valid key; /infos/formats and /infos/languages answer without one."""
        self._call("GET", "/features", {"imdb_id": 816692})
        self._login()

    def _check_search(self):
        if not self.search_subtitles(HEALTH_MEDIA, None, HEALTH_IDS):
            raise ProviderError(NO_RESULTS)
