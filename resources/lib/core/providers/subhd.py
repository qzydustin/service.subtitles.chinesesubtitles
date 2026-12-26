# -*- coding: utf-8 -*-
"""SubHD (subhd.tv): searches list subtitles, /d/{douban id} is a work's page."""
import re
import urllib.parse

from bs4 import BeautifulSoup

from ..http import ok
from ..identity import find, page_ids
from ..models import (CHALLENGE_REQUIRED, FORMATS, MOVIE, PARSE_ERROR, SCOPE_MOVIE, SCOPE_SEASON,
                      TV, ProviderError, SubtitleCandidate, WorkCandidate)
from ..names import languages, one, parse
from .base import Capabilities, Provider

BASE_URL = "https://subhd.tv"
MAX_PAGES = 3        # of one query
MAX_SEARCH_PAGES = 6     # of all queries of a search
MAX_TITLES = 2
# Chinese origin badge -> code of models.ORIGINS; 其他来源 and 精选推荐 say nothing
BADGES = {"转载精修": "reprint", "官方字幕": "official", "原创翻译": "original",
          "机器翻译": "machine", "AI翻润色": "ai"}
# 又名 lists names with bare spaces: split only next to a CJK character, never before 第N季
_CJK = r"\u3040-\u30ff\u3400-\u9fff"
_ALIAS_GAP = re.compile(rf"\s+(?!第\S+季)(?=[{_CJK}])|(?<=[{_CJK})）])\s+(?!第\S+季)")
HEALTH_WORK = "1889243"      # Interstellar


def _season_mark(number):
    """第N季 as the site writes it: 4 -> 第四季, 12 -> 第十二季."""
    if number > 99:              # a season named by its year
        return f"第{number}季"
    tens, ones = divmod(number, 10)
    digits = ["", *"一二三四五六七八九"]
    return f"第{digits[tens] if tens > 1 else ''}{'十' if tens else ''}{digits[ones]}季"


class SubHD(Provider):
    name = "subhd"
    label = "SubHD"
    capabilities = Capabilities(works=True, whole_work=True, id_namespaces=("douban",))
    http_interval = 0.5

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._pages = {}         # work id -> parsed page, read by two steps of one search
        self._searches_left = MAX_SEARCH_PAGES

    def _get(self, path):
        resp = self.http.get(urllib.parse.urljoin(BASE_URL, path))
        # Cloudflare's own interstitial; ordinary pages mention cdn-cgi too
        if resp.headers.get("cf-mitigated") == "challenge" or "_cf_chl_opt" in resp.text:
            raise ProviderError(CHALLENGE_REQUIRED, "Cloudflare", page_url=resp.url)
        return resp

    # ---- search ----

    def discover_works(self, media, ids):
        douban = find(ids, "douban", SCOPE_SEASON, SCOPE_MOVIE)
        if douban:
            work = self._work(douban.value)
            if work:
                yield [work]
        for title in media.titles[:MAX_TITLES]:
            # with 第N季 the site lists that season alone; not every page is marked so
            marked = [f"{title} {_season_mark(media.season)}"] if media.season else []
            for keyword in (*marked, title):
                yield self._search(keyword)

    def _search(self, keyword):
        """Works of the result rows, best match first as the site orders them.
        The rows are subtitles, so a page may add no work and the next one may."""
        works, path = {}, "/search/" + urllib.parse.quote(keyword, safe="")
        for number in range(1, min(MAX_PAGES, self._searches_left) + 1):
            self._searches_left -= 1
            try:
                soup = BeautifulSoup(ok(self._get(path)).text, "html.parser")
                if "搜索结果" not in soup.get_text():
                    raise ProviderError(PARSE_ERROR, "unknown search page")
            except ProviderError:
                if works:                # the first pages are still good
                    break
                raise
            # only result rows have posters: the sidebar's rankings are text links
            for poster in soup.select('div.mb-4 a[href^="/d/"] img[alt]'):
                work_id = poster.find_parent("a")["href"].split("/")[2]
                works.setdefault(work_id, self._listed(work_id, poster["alt"].strip()))
            following = next((a["href"] for a in soup.select("ul.pagination a[href]")
                              if a["href"].endswith(f"/{number + 1}")), None)
            if not following:
                break
            path = following
        return list(works.values())

    def _listed(self, work_id, title):
        """A row states no type, but only series have seasons."""
        season = one(parse(title).seasons)
        media_type = None if season is None else TV
        return WorkCandidate(self.name, work_id, title, media_type=media_type, season=season,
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
        stated = parse(title)
        media_type = {"电影": MOVIE, "电视": TV}.get(badge.get_text(strip=True))
        season = one(stated.seasons) if media_type == TV else None
        names = soup.find(string=re.compile(r"^\s*又名："))
        links = [a["href"] for a in soup.select("h3 a[href]")]     # the two rating boxes
        return WorkCandidate(
            self.name, work_id, title, year=stated.year,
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
        return self._rows(self._page(work.provider_work_id))

    def _rows(self, soup):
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
                episode = one(parse(header).episodes)
                pack = True if "合集" in header else False if episode is not None else None
                continue
            link = child.select_one('a.link-dark[href^="/a/"]')
            if not link:
                continue
            badges = [s.get_text(strip=True) for s in child.select("span.fw-bold")
                      if not s.find("a")]
            origins = [BADGES[s.get_text(strip=True)] for s in child.select("span.text-white")
                       if s.get_text(strip=True) in BADGES]
            formats = [s.get_text(strip=True).lower() for s in child.select("span.text-secondary")]
            group = child.select_one('a[href^="/zu/"]') or child.select_one('a[href^="/u/"]')
            count = child.select_one("div.text-end.text-secondary")
            count = count.get_text(strip=True) if count else ""
            sid = link["href"].split("/")[2]
            subs.append(SubtitleCandidate(
                self.name, sid, link.get_text(strip=True), download_ref=sid,
                page_url=f"{BASE_URL}/a/{sid}",
                langs=[code for badge in badges for code in languages(badge)],
                bilingual="双语" in badges, formats=[f for f in formats if f in FORMATS],
                origins=origins, group=group.get_text(strip=True) if group else "",
                episode=episode, is_pack=pack,
                downloads=int(count) if count.isdigit() else None,
                machine_translated="machine" in origins or None,
                ai_translated="ai" in origins or None))
        return subs

    # ---- download ----

    def download(self, ref):
        """The site hands out files only after a WeChat or Turnstile check."""
        raise ProviderError(CHALLENGE_REQUIRED, "人机验证", page_url=f"{BASE_URL}/a/{ref}")

    # ---- health ----

    def health_steps(self):
        return [("search", self._check_search), ("detail", self._check_detail)]

    def _check_search(self):
        if not self._search("Interstellar"):
            raise ProviderError(PARSE_ERROR, "no rows for a known title")

    def _check_detail(self):
        if not self._work(HEALTH_WORK) or not self._rows(self._page(HEALTH_WORK)):
            raise ProviderError(PARSE_ERROR, "no rows for a known work")
