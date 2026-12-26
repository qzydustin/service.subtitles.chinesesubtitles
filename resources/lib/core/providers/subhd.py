# -*- coding: utf-8 -*-
"""SubHD (subhd.tv): searches list subtitles, /d/{douban id} is a work's page."""
import json
import re
import time
import urllib.parse

from bs4 import BeautifulSoup

from ..http import MAX_FILE_BYTES, filename_from_headers, ok
from ..identity import find, page_ids
from ..matcher import YEAR_RE, episode_marker, season_of
from ..models import (CHALLENGE_REQUIRED, DOWNLOAD_UNAVAILABLE, FORMATS, MOVIE, PARSE_ERROR,
                      RATE_LIMITED, SCOPE_MOVIE, SCOPE_SEASON, TV, DownloadedFile, MediaContext,
                      ProviderError, SubtitleCandidate, WorkCandidate, languages_in)
from .base import Capabilities, Provider

BASE_URL = "https://subhd.tv"
MAX_PAGES = 3
MAX_TITLES = 2
# Chinese origin badge -> code of SOURCES; 其他来源 and 精选推荐 say nothing
ORIGINS = {"转载精修": "reprint", "官方字幕": "official", "原创翻译": "original",
           "机器翻译": "machine", "AI翻润色": "ai"}
# 又名 lists names with bare spaces: split only next to a CJK character, never before 第N季
_CJK = r"\u3040-\u30ff\u3400-\u9fff"
_ALIAS_GAP = re.compile(rf"\s+(?!第\S+季)(?=[{_CJK}])|(?<=[{_CJK})）])\s+(?!第\S+季)")
_THROTTLED = re.compile("频率|频繁|上限|次数")
# the site asks for its WeChat check by the browser's time zone; these are its
# zones' offsets (Shanghai, Hong Kong, Taipei ... and Urumqi)
_WECHAT_OFFSETS = (8 * 3600, 6 * 3600)
HEALTH_WORK, HEALTH_SID = "1889243", "Cm0tsS"    # Interstellar


def _season_mark(number):
    """第N季 as the site writes it: 4 -> 第四季, 12 -> 第十二季."""
    if number > 99:              # a season named by its year
        return f"第{number}季"
    tens, ones = divmod(number, 10)
    digits = ["", *"一二三四五六七八九"]
    return f"第{digits[tens] if tens > 1 else ''}{'十' if tens else ''}{digits[ones]}季"


def _is_cloudflare(resp):
    """Cloudflare's own interstitial; ordinary pages mention cdn-cgi too."""
    return resp.headers.get("cf-mitigated") == "challenge" or "_cf_chl_opt" in resp.text


def _gate(page, name):
    """One of the /down page's inline gate settings ({"required": bool, ...}), or {}.
    One that cannot be read counts as open: the final call says what it wants."""
    m = re.search(rf"const {name} = (\{{.*\}});", page)
    try:
        return json.loads(m.group(1)) if m else {}
    except ValueError:
        return {"required": False}


class SubHD(Provider):
    name = "subhd"
    label = "SubHD"
    capabilities = Capabilities(works=True, whole_work=True, id_namespaces=("douban",))
    http_interval = 0.5

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._pages = {}         # work id -> parsed page, read by two steps of one search

    def _get(self, path, **kwargs):
        resp = self.http.get(urllib.parse.urljoin(BASE_URL, path), **kwargs)
        if _is_cloudflare(resp):
            raise ProviderError(CHALLENGE_REQUIRED, "Cloudflare", page_url=resp.url)
        return resp

    # ---- search ----

    def discover_works(self, media, ids):
        douban = find(ids, "douban", SCOPE_SEASON, SCOPE_MOVIE)
        if douban:
            work = self._work(douban.value)
            if work:
                return [work]
        for title in media.titles[:MAX_TITLES]:
            # with 第N季 the site lists that season alone; not every page is marked so
            marked = [f"{title} {_season_mark(media.season)}"] if media.season else []
            for keyword in (*marked, title):
                works = self._search(keyword, media)
                if self._has_season(works, media):
                    return works
        return []

    @staticmethod
    def _has_season(works, media):
        """Whether the wanted season, or anything when none is wanted, is listed."""
        return any(not media.season or w.season in (None, media.season) for w in works)

    def _search(self, keyword, media):
        """Works of the result rows, best match first as the site orders them."""
        works, path = {}, "/search/" + urllib.parse.quote(keyword, safe="")
        for number in range(1, MAX_PAGES + 1):
            try:
                soup = BeautifulSoup(ok(self._get(path)).text, "html.parser")
                if "搜索结果" not in soup.get_text():
                    raise ProviderError(PARSE_ERROR, "unknown search page")
            except ProviderError:
                if self._has_season(works.values(), media):  # the first pages are still good
                    break
                raise
            known = len(works)
            # only result rows have posters: the sidebar's rankings are text links
            for poster in soup.select('div.mb-4 a[href^="/d/"] img[alt]'):
                work_id = poster.find_parent("a")["href"].split("/")[2]
                works.setdefault(work_id, self._listed(work_id, poster["alt"].strip(), media))
            following = next((a["href"] for a in soup.select("ul.pagination a[href]")
                              if a["href"].endswith(f"/{number + 1}")), None)
            if not following or (len(works) == known and self._has_season(works.values(), media)):
                break
            path = following
        return list(works.values())

    def _listed(self, work_id, title, media):
        """A row states no type, but only series have seasons. For a series
        a row without 第N季 is the first season, as on its page."""
        season = season_of(title)
        media_type = TV if season else None
        return WorkCandidate(self.name, work_id, title, media_type=media_type,
                             season=season or (1 if media.media_type == TV else None),
                             external_ids=self._ids(work_id, [], media_type, season))

    def _ids(self, work_id, urls, media_type, season):
        """The work id is the Douban id, linked or not."""
        return page_ids([f"https://movie.douban.com/subject/{work_id}", *urls],
                        self.name, media_type, season)

    # ---- work page ----

    def _page(self, work_id):
        """The parsed /d/ page, or None when the site has no such work."""
        if work_id not in self._pages:
            resp = self._get(f"/d/{work_id}")
            self._pages[work_id] = (None if resp.status == 404
                                    else BeautifulSoup(ok(resp).text, "html.parser"))
        return self._pages[work_id]

    def _work(self, work_id):
        soup = self._page(work_id)
        if not soup:
            return None
        heading, badge = soup.select_one("h1"), soup.select_one("h1 + div span")
        if not heading or not badge:
            raise ProviderError(PARSE_ERROR, "unknown work page")
        title = heading.get_text(" ", strip=True)
        year = YEAR_RE.search(title)
        title = YEAR_RE.sub("", title).strip()
        media_type = {"电影": MOVIE, "电视": TV}.get(badge.get_text(strip=True))
        season = (season_of(title) or 1) if media_type == TV else None
        names = soup.find(string=re.compile(r"^\s*又名："))
        links = [a["href"] for a in soup.select("h3 a[href]")]     # the two rating boxes
        return WorkCandidate(
            self.name, work_id, title, year=int(year.group(1)) if year else None,
            aliases=_ALIAS_GAP.split(names.strip()[3:].strip()) if names else [],
            media_type=media_type, season=season,
            external_ids=self._ids(work_id, links, media_type, season))

    def verify_work(self, work):
        return self._work(work.provider_work_id) or work

    def search_subtitles(self, media, work, ids):
        page = self._work(work.provider_work_id)
        if not page:
            return []
        work.external_ids = page.external_ids
        return self._rows(self._page(work.provider_work_id), page)

    def _rows(self, soup, work):
        """Rows of the list; on series pages bg-light headers name the episode or 合集."""
        block = soup.select_one("div.bg-white.shadow-sm.rounded-3.mb-5")
        if not block and not soup.select_one('a.link-dark[href^="/a/"]'):
            return []            # a work without subtitles
        if not block:
            raise ProviderError(PARSE_ERROR, "no subtitle list on the work page")
        subs, episode, pack = [], None, None
        for child in block.find_all("div", recursive=False):
            if "bg-light" in child.get("class", []):
                header = child.get_text()
                episode = episode_marker(header)[1]
                pack = True if "合集" in header else False if episode is not None else None
                continue
            link = child.select_one('a.link-dark[href^="/a/"]')
            if not link:
                continue
            badges = [s.get_text(strip=True) for s in child.select("span.fw-bold")
                      if not s.find("a")]
            origins = [ORIGINS[s.get_text(strip=True)] for s in child.select("span.text-white")
                       if s.get_text(strip=True) in ORIGINS]
            formats = [s.get_text(strip=True).lower() for s in child.select("span.text-secondary")]
            group = child.select_one('a[href^="/zu/"]') or child.select_one('a[href^="/u/"]')
            count = child.select_one("div.text-end.text-secondary")
            count = count.get_text(strip=True) if count else ""
            sid = link["href"].split("/")[2]
            subs.append(SubtitleCandidate(
                self.name, sid, link.get_text(strip=True), download_ref=sid,
                page_url=f"{BASE_URL}/a/{sid}",
                langs=[code for badge in badges for code in languages_in(badge)],
                bilingual="双语" in badges, formats=[f for f in formats if f in FORMATS],
                origins=origins, group=group.get_text(strip=True) if group else "",
                season=work.season, episode=episode, is_pack=pack,
                downloads=int(count) if count.isdigit() else None,
                machine_translated="machine" in origins or None,
                ai_translated="ai" in origins or None))
        return subs

    # ---- download ----

    def download(self, ref):
        down_url = self._open_download(ref)
        # the time zone is left out: _open_download has already stopped where it matters
        data = self._api("down", {"sid": ref, "turnstileToken": ""}, down_url, ref)
        if not data.get("url"):
            raise ProviderError(PARSE_ERROR, "no file address in the reply")
        url = urllib.parse.urljoin(BASE_URL, data["url"])
        resp = self._usable(self.http.get(url, headers={"Referer": down_url},
                                          max_bytes=MAX_FILE_BYTES))
        return DownloadedFile(filename_from_headers(resp.headers.get("Content-Disposition"),
                                                    url=url, default="subtitle.bin"), resp.content)

    def _open_download(self, sid):
        """Address of the one-time /down page, once it is known to ask for no
        verification. The page must be visited before the final call, and
        /down/{sid} without prepare-download is a 403."""
        page_url = f"{BASE_URL}/a/{sid}"
        self._usable(self._download_get(page_url, sid))
        data = self._api("prepare-download", {"sid": sid}, page_url, sid)
        if not str(data.get("url")).startswith("/down/"):
            raise ProviderError(PARSE_ERROR, "no download page in the reply")
        down_url = BASE_URL + data["url"]
        page = self._usable(self._download_get(down_url, sid, headers={"Referer": page_url})).text
        wechat, turnstile = _gate(page, "wechatConfig"), _gate(page, "turnstileConfig")
        if wechat.get("required") or (wechat and time.localtime().tm_gmtoff in _WECHAT_OFFSETS):
            raise self._challenge(sid, "微信公众号验证")
        if turnstile.get("required"):
            raise self._challenge(sid, "人机验证")
        return down_url

    def _challenge(self, sid, reason):
        return ProviderError(CHALLENGE_REQUIRED, reason, page_url=f"{BASE_URL}/a/{sid}")

    def _download_get(self, url, sid, **kwargs):
        """_get, with the subtitle's page as the place to continue."""
        try:
            return self._get(url, **kwargs)
        except ProviderError as e:
            if e.status == CHALLENGE_REQUIRED:
                e.page_url = f"{BASE_URL}/a/{sid}"
            raise

    def _usable(self, resp):
        """A bare 403 or 404 means this file cannot be had, not that a person could."""
        if resp.status in (403, 404):
            raise ProviderError(DOWNLOAD_UNAVAILABLE, f"HTTP {resp.status}")
        return ok(resp)

    def _api(self, action, body, referer, sid):
        """One POST, never repeated: the /down page is spent by the first."""
        resp = self.http.post(f"{BASE_URL}/api/sub/{action}", json=body,
                              headers={"Referer": referer, "X-Requested-With": "XMLHttpRequest"})
        if _is_cloudflare(resp):
            raise self._challenge(sid, "Cloudflare")
        try:
            data = resp.json()       # refusals may carry an error status and still say why
        except ProviderError:
            self._usable(resp)
            raise
        message = str(data.get("msg") or "")
        if data.get("wechatRequired") or data.get("turnstileRequired"):
            raise self._challenge(sid, message or "人机验证")
        if data.get("success") is True and data.get("pass") is not False:
            return data
        # a text that asks for the check may give the number of downloads as its reason
        if "验证" in message and not data.get("dailyLimitReached"):
            raise self._challenge(sid, message)
        if data.get("dailyLimitReached") or _THROTTLED.search(message):
            raise ProviderError(RATE_LIMITED, message)
        self._usable(resp)
        raise ProviderError(DOWNLOAD_UNAVAILABLE, message)

    # ---- health ----

    def health_steps(self):
        return [("search", self._check_search), ("detail", self._check_detail),
                ("download", lambda: self._open_download(HEALTH_SID))]

    def _check_search(self):
        if not self._search("Interstellar", MediaContext()):
            raise ProviderError(PARSE_ERROR, "no rows for a known title")

    def _check_detail(self):
        work = self._work(HEALTH_WORK)
        if not work or not self._rows(self._page(HEALTH_WORK), work):
            raise ProviderError(PARSE_ERROR, "no rows for a known work")
