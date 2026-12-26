# -*- coding: utf-8 -*-
"""ASSRT (assrt.net), a text search over subtitles. API: https://secure.assrt.net/api/doc"""
import re

from ..http import MAX_FILE_BYTES, ok, retry_after
from ..matcher import coverage
from ..models import (AUTH_FAILED, DOWNLOAD_UNAVAILABLE, FORMATS, NETWORK_ERROR, NO_RESULTS,
                      PARSE_ERROR, RATE_LIMITED, TV, DownloadedFile, ProviderError,
                      SubtitleCandidate, languages_in)
from .base import Capabilities, Provider

API_URL = "https://api.assrt.net/v1"
SITE_URL = "https://assrt.net/"  # how the public pages group their ids is not documented
PAGE_SIZE = 15                   # the most one search returns
MAX_QUERIES = 2                  # 20 requests a minute are shared by everyone behind one IP
QUOTA_WINDOW = 60                # seconds
STATUSES = {1: AUTH_FAILED, 20001: AUTH_FAILED, 30900: RATE_LIMITED,
            101: NO_RESULTS, 20900: NO_RESULTS}  # 101: the keyword is too short
SUBTYPES = {"subrip": "srt", "srt": "srt", "ass": "ass", "ssa": "ssa", "vobsub": "sub",
            "sup": "sup", "vtt": "vtt"}


def _queries(media):
    """Search texts, narrowest first. The site ignores punctuation at best
    and answers some of it with an error, so only words are sent."""
    names = list(dict.fromkeys(t for t in (media.original_title, *media.titles) if t))
    if not names:
        return []
    if media.media_type != TV:
        texts = [f"{names[0]} {media.year or ''}", *names[1:2], names[0]]
    elif media.season is not None:
        marks = [f"S{media.season:02d}"]
        if media.episode is not None:
            marks.insert(0, f"{marks[0]}E{media.episode:02d}")
        texts = [f"{names[0]} {mark}" for mark in marks]
    else:
        number = media.absolute_episode if media.episode is None else media.episode
        texts = [names[0] if number is None else f"{names[0]} {number:02d}", names[0]]
    texts = [" ".join(re.findall(r"\w+", text)) for text in texts]
    return list(dict.fromkeys(texts))[:MAX_QUERIES]


def _subtitle_files(row):
    return [f for f in row.get("filelist") or []
            if f["f"].rsplit(".", 1)[-1].lower() in FORMATS]


class Assrt(Provider):
    name = "assrt"
    label = "ASSRT"
    capabilities = Capabilities(required_settings=("token",))

    def _call(self, path, **params):
        """The reply of an endpoint. Its own status decides, since errors
        come with HTTP 200, 4xx and 5xx alike."""
        resp = self.http.get(API_URL + path, params=params,
                             auth={"Authorization": f"Bearer {self.settings['token']}"})
        try:
            data = resp.json()
            status = data["status"]
        except (ProviderError, KeyError, TypeError):
            ok(resp)
            raise ProviderError(PARSE_ERROR, "unknown reply")
        if status == 0:
            return data
        kind = STATUSES.get(status, NETWORK_ERROR if 30000 <= status < 40000 else PARSE_ERROR)
        raise ProviderError(kind, f"{status} {data.get('errmsg', '')}".strip(), retry_after=(
            retry_after(resp.headers) or QUOTA_WINDOW) if kind == RATE_LIMITED else None)

    # ---- search ----

    def search_subtitles(self, media, work, ids):
        found = {}
        for query in _queries(media):
            try:
                reply = self._call("/sub/search", q=query, cnt=PAGE_SIZE, filelist=1)
                rows = reply["sub"].get("subs") or []
            except ProviderError as e:
                if e.status != NO_RESULTS:
                    if found:  # what the first query found is still good
                        break
                    raise
                rows = []
            for row in rows:
                found.setdefault(row["id"], self._candidate(row))
            if len(rows) >= PAGE_SIZE:  # a full page leaves nothing for a wider query to add
                break
        return list(found.values())

    def _candidate(self, row):
        """The title joins both names: one has the Chinese title, the other
        the release. Files say best which episodes an archive holds."""
        native, video = row.get("native_name") or "", row.get("videoname") or ""
        names = [native] if video in ("不知道", native) else [native, video]
        files = [f["f"].rsplit("/", 1)[-1] for f in _subtitle_files(row)]
        covers = [coverage(name) for name in files]
        seasons = {s for c in covers for s in c.seasons}
        episodes = {e for c in covers for e in c.episodes}
        pack = len(seasons) > 1 or len(episodes) > 1
        lang = row.get("lang") or {}
        flags = [key[4:] for key, on in (lang.get("langlist") or {}).items() if on]  # "langchs"
        langs = [*flags, *languages_in(lang.get("desc") or "")]
        formats = ([f.rsplit(".", 1)[-1].lower() for f in files]
                   or [SUBTYPES.get(word) for word in
                       re.findall("[a-z]+", (row.get("subtype") or "").lower())])
        machine = int(row.get("vote_machine_translate") or 0) > 0
        site = row.get("release_site") or ""
        return SubtitleCandidate(
            provider=self.name, provider_subtitle_id=str(row["id"]), download_ref=str(row["id"]),
            title=" / ".join(filter(None, names)), page_url=SITE_URL,
            langs=[code for code in dict.fromkeys(langs) if code != "dou"],
            bilingual=True if "dou" in flags else None,
            formats=[f for f in dict.fromkeys(formats) if f],
            origins=["machine"] if machine else [], machine_translated=machine or None,
            group="" if site == "个人" else site,
            season=seasons.pop() if len(seasons) == 1 else None,
            is_pack=pack or None,
            episode=episodes.pop() if episodes and not pack else None)

    # ---- download ----

    def download(self, ref):
        """The only subtitle file of an entry, else its whole archive. The
        links are signed and expire, so they are asked for here."""
        try:
            sub = self._call("/sub/detail", id=ref)["sub"]["subs"][0]
        except ProviderError as e:
            if e.status == NO_RESULTS:
                raise ProviderError(DOWNLOAD_UNAVAILABLE, e.reason, page_url=SITE_URL)
            raise
        files = _subtitle_files(sub)
        if len(files) == 1 and files[0].get("url"):
            url, name = files[0]["url"], files[0]["f"].rsplit("/", 1)[-1]
        else:
            url, name = sub.get("url"), sub["filename"]
        if not url:
            raise ProviderError(DOWNLOAD_UNAVAILABLE, "no download link", page_url=SITE_URL)
        return DownloadedFile(name, ok(self.http.get(url, max_bytes=MAX_FILE_BYTES)).content)

    # ---- health ----

    def health_steps(self):
        return [("auth", lambda: self._call("/user/quota"))]
