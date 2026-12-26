# -*- coding: utf-8 -*-
"""Zimuku (zimuku.org): searches list works, /subs/{id}.html is a work's page."""
import base64
import re
import struct
import urllib.parse
from dataclasses import replace

from bs4 import BeautifulSoup

from ..http import MAX_FILE_BYTES, filename_from_headers, ok
from ..identity import page_ids
from ..models import (CHALLENGE_REQUIRED, DOWNLOAD_UNAVAILABLE, FORMATS, PARSE_ERROR, TV,
                      DownloadedFile, ProviderError, SubtitleCandidate, WorkCandidate)
from ..names import languages, one, parse
from .base import Capabilities, Provider

BASE_URL = "https://zimuku.org"
MAX_PAGES = 3        # of one query
MAX_QUERIES = 4
MAX_SEARCH_PAGES = 6     # of all queries of a search
MAX_ANSWERS = 3      # to the firewall, per page
SCREEN = "1920,1080"
MAX_LINES = 6        # download lines (mirrors) tried for one file; the backups come last
# flag icon -> what its label would say
ICONS = {"china": "简体", "hongkong": "繁體", "uk": "英文", "jollyroger": "双语"}
HEALTH_WORK, HEALTH_SID = "32225", "13028"    # Interstellar


class ZimukuSolver:
    """Recognizes the 5 digits of Zimuku's 100x27 BMP captcha via template matching."""

    IMG_WIDTH, IMG_HEIGHT = 100, 27
    CHAR_WIDTH, NUM_CHARS = 20, 5
    PIXEL_DATA_OFFSET = 54

    SAMPLE_POINTS = [
        (10, 7), (7, 8), (12, 8), (10, 13),
        (7, 19), (12, 19), (10, 20), (6, 13), (14, 13)
    ]

    TEMPLATES = {
        '0': [1, 1, 1, 1, 1, 1, 1, 1, 0],
        '1': [0, 1, 0, 0, 0, 0, 1, 0, 0],
        '2': [1, 0, 1, 0, 1, 0, 1, 0, 0],
        '3': [1, 0, 1, 1, 0, 1, 1, 0, 0],
        '4': [0, 0, 1, 0, 0, 1, 0, 0, 0],
        '5': [1, 1, 0, 0, 0, 1, 1, 0, 0],
        '6': [1, 0, 1, 1, 1, 1, 1, 1, 0],
        '7': [1, 0, 1, 0, 0, 0, 0, 0, 0],
        '8': [1, 1, 1, 1, 1, 1, 1, 0, 0],
        '9': [1, 1, 1, 0, 1, 0, 1, 0, 0],
    }

    def __init__(self, b64_string):
        try:
            self._data = base64.b64decode(b64_string)
        except (ValueError, TypeError):
            raise ValueError("Invalid Base64 string")
        if len(self._data) < self.PIXEL_DATA_OFFSET or self._data[:2] != b'BM':
            raise ValueError("Invalid BMP data")
        w = struct.unpack_from('<i', self._data, 18)[0]
        h = struct.unpack_from('<i', self._data, 22)[0]
        if (w, h) != (self.IMG_WIDTH, self.IMG_HEIGHT):
            raise ValueError(f"Expected {self.IMG_WIDTH}x{self.IMG_HEIGHT}, got {w}x{h}")
        self._stride = (self.IMG_WIDTH * 3 + 3) & ~3

    def recognize(self):
        result = []
        one_offset = 0  # narrow glyphs ('1'/'4') shift following sample points
        for i in range(self.NUM_CHARS):
            char_x = i * self.CHAR_WIDTH
            features = [
                1 if self._is_foreground(char_x + px - one_offset, py) else 0
                for px, py in self.SAMPLE_POINTS
            ]
            digit = min(self.TEMPLATES,
                        key=lambda d: sum(f != t for f, t in zip(features, self.TEMPLATES[d])))
            if digit == '1':
                one_offset += 1
            elif digit == '4':
                one_offset -= 1
            result.append(digit)
        return "".join(result)

    def _is_foreground(self, x, y, threshold=70):
        bmp_y = self.IMG_HEIGHT - 1 - y  # BMP rows are bottom-up
        offset = self.PIXEL_DATA_OFFSET + bmp_y * self._stride + x * 3
        b, g, r = self._data[offset], self._data[offset + 1], self._data[offset + 2]
        return (r + g + b) / 3 < threshold


def _soup(resp):
    return BeautifulSoup(resp.text, "html.parser")


def _flag(img):
    """What a language icon stands for. The live site leaves title empty
    (its tooltip script moves the text to data-original-title)."""
    for attr in ("data-original-title", "alt", "title"):
        if img.get(attr, "").strip():
            return img[attr].strip()
    return ICONS.get(img.get("src", "").rsplit("/", 1)[-1].split(".")[0], "")


def _count(text):
    """"1948" or "1.1万" as a number, or None."""
    m = re.fullmatch(r"(\d+(?:\.\d+)?)(万?)", text.strip())
    return round(float(m.group(1)) * (10000 if m.group(2) else 1)) if m else None


def _is_page(resp):
    """Whether a download line answered with a web page or JSON, not a file.
    The type header is no help: PHP says text/html when a script sets none."""
    head = resp.content[:300].lower()
    return b"<!doctype" in head or b"<html" in head or head.startswith(b'{"')


class Zimuku(Provider):
    name = "zimuku"
    label = "Zimuku"
    capabilities = Capabilities(works=True, whole_work=True)
    http_interval = 0.5

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._pages = {}         # work id -> parsed page, read by two steps of one search
        self._searches_left = MAX_SEARCH_PAGES

    def _get(self, path, page_url="", **kwargs):
        """GET through the site's Yunsuo firewall; its session cookies then
        remember the answer. The firewall's pages come with an error status,
        so they are looked for first."""
        url = urllib.parse.urljoin(BASE_URL, path)
        for answered in range(MAX_ANSWERS + 1):
            resp = self.http.get(url, **kwargs)
            if b'class="verifyimg"' not in resp.content and b"stringToHex(" not in resp.content:
                return ok(resp)
            answer = self._answer(resp)
            if not answer or answered == MAX_ANSWERS:
                break
            self.http.get(url, params=answer, **kwargs)
        raise ProviderError(CHALLENGE_REQUIRED, "网站验证码", page_url=page_url or url)

    @staticmethod
    def _answer(resp):
        """What the firewall's page asks for: the digits of an image, or only
        the screen size that its script sends along when it reloads the page."""
        img = _soup(resp).find(class_="verifyimg")
        if not img:
            return {"security_verify_data": SCREEN.encode().hex()}
        _, found, data = img.get("src", "").partition("data:image/bmp;base64,")
        try:
            return {"security_verify_img": ZimukuSolver(data).recognize().encode().hex()} \
                if found else {}
        except (ValueError, IndexError):     # not the image we know, or a truncated one
            return {}

    # ---- search ----

    def discover_works(self, media, ids):
        """One list per result page, down a ladder of queries.

        Measured: the bilingual title leaves few junk rows ("Friends" alone:
        100 works; "老友记 Friends": 11) and a year pins remakes ("悲惨世界
        Les Misérables 2012": exactly the 2012 film). The season never enters
        the query ("老友记 第10季" once matched 第一季). The year is only a
        hint: the site dates each season by its own air year, so that rung may
        find just other seasons.
        """
        titles = media.titles
        both = " ".join(titles[:2])
        # Kodi dates a series by its first season, so for a later one the year is wrong
        dated = media.year and (media.season or 0) < 2
        ladder = ([f"{both} {media.year}"] if dated else []) + [both, *titles]
        for query in list(dict.fromkeys(filter(None, ladder)))[:MAX_QUERIES]:
            yield from self._search(query)

    def _search(self, query):
        """One list of works per result page. Words are AND-matched."""
        for number in range(1, min(MAX_PAGES, self._searches_left) + 1):
            self._searches_left -= 1
            params = {"q": query, "chost": "zimuku.org", **({"p": number} if number > 1 else {})}
            soup = _soup(self._get("/search?" + urllib.parse.urlencode(params)))
            if not soup.select_one('div.item, input[name="q"]'):  # real pages have the search box
                raise ProviderError(PARSE_ERROR, "unknown search page")
            works = {}
            for link in soup.select("div.item div.title p.tt a[href]"):
                m = re.search(r"/subs/(\d+)\.html", link["href"])
                title = link.get_text(" ", strip=True)
                if not m or not title:
                    continue
                stated = parse(title)
                season = one(stated.seasons)
                works.setdefault(m.group(1), WorkCandidate(
                    self.name, m.group(1), title, year=stated.year, season=season,
                    media_type=None if season is None else TV))
            yield list(works.values())
            pages = (urllib.parse.urlsplit(a["href"]).query for a in soup.select("a[href*='p=']"))
            if not any(urllib.parse.parse_qs(q).get("p") == [str(number + 1)] for q in pages):
                break

    # ---- work page ----

    def _page(self, work_id):
        """The parsed work page, fetched once per task."""
        if work_id not in self._pages:
            soup = _soup(self._get(f"/subs/{work_id}.html"))
            if not soup.select_one("div.subs.box"):
                raise ProviderError(PARSE_ERROR, "unknown work page")
            self._pages[work_id] = soup
        return self._pages[work_id]

    @staticmethod
    def _heading(soup):
        """(season, year) of the page's own title."""
        heading = soup.select_one("h1")
        stated = parse(heading.get_text(" ", strip=True) if heading else "")
        return one(stated.seasons), stated.year

    def _ids(self, soup, media_type, season):
        return page_ids([a["href"] for a in soup.select("a[href]")], self.name, media_type, season)

    def verify_work(self, work):
        soup = self._page(work.provider_work_id)
        season, year = self._heading(soup)
        names = soup.find("h4", string=re.compile("^又名："))
        names = re.sub(r"\s*中文字幕下载\s*$", "", names.get_text()[3:]) if names else ""
        media_type = work.media_type if season is None else TV
        return replace(work, year=year or work.year, media_type=media_type, season=season,
                       aliases=[n.strip() for n in names.split(",") if n.strip()],
                       external_ids=self._ids(soup, media_type, season))

    def search_subtitles(self, media, work, ids):
        soup = self._page(work.provider_work_id)
        # the page does not say whether it is a film; being chosen for the media does
        work.external_ids = self._ids(soup, work.media_type or media.media_type, work.season)
        return self._rows(soup)

    def _rows(self, soup):
        subs = []
        for row in soup.select("div.subs.box tbody tr"):
            link = row.select_one('a[href*="/detail/"]')
            if not link:                     # an ad or a placeholder
                continue
            sid = re.search(r"/detail/(\d+)", link["href"]).group(1)
            title = link.get_text(strip=True)
            flags = [_flag(img) for img in row.select("td.lang img")]
            formats = [f.strip() for label in row.select("span.label-info")
                       for f in label.get_text().lower().split("/")]
            group = row.select_one('a[href*="/t/"]') or row.select_one("span.label-danger")
            stars = row.select_one("i.rating-star")
            count = stars.find_parent("td").find_next_sibling("td") if stars else None
            subs.append(SubtitleCandidate(
                self.name, sid, title, download_ref=sid, page_url=f"{BASE_URL}/detail/{sid}.html",
                langs=list(dict.fromkeys(c for flag in flags for c in languages(flag))),
                bilingual=any("双语" in flag for flag in flags) if any(flags) else None,
                formats=[f for f in formats if f in FORMATS],
                group=group.get_text(strip=True) if group else "",
                downloads=_count(count.get_text()) if count else None))
        return subs

    # ---- download ----

    def download(self, ref):
        lines, referer = self._lines(ref)
        failure = ProviderError(DOWNLOAD_UNAVAILABLE, "no download line gave a file")
        for url in lines[:MAX_LINES]:
            try:
                resp = self._get(url, page_url=self._detail_url(ref), headers={"Referer": referer},
                                 max_bytes=MAX_FILE_BYTES)
            except ProviderError as e:
                if e.status == CHALLENGE_REQUIRED:
                    raise
                failure = e
                continue
            if resp.content and not _is_page(resp):
                name = filename_from_headers(resp.headers.get("Content-Disposition"), url=resp.url,
                                             default=ref)
                return DownloadedFile(name, resp.content)
        raise failure

    @staticmethod
    def _detail_url(ref):
        return f"{BASE_URL}/detail/{ref}.html"

    def _lines(self, ref):
        """(addresses of the download lines, the page that lists them)."""
        detail_url = self._detail_url(ref)
        # li.dlsub also holds ad links, and a#down1 is not always there
        link = _soup(self._get(detail_url, detail_url)).select_one('li.dlsub a[href*="/dld/"]')
        if not link:
            raise ProviderError(PARSE_ERROR, "no download link on the subtitle's page")
        dld_url = urllib.parse.urljoin(detail_url, link["href"])
        soup = _soup(self._get(dld_url, detail_url, headers={"Referer": detail_url}))
        lines = [urllib.parse.urljoin(dld_url, a["href"])
                 for a in soup.select('a[rel~="nofollow"][href]')]
        if not lines:
            raise ProviderError(PARSE_ERROR, "no download lines on the page")
        # nofollow also marks ads: other addresses only count when no known one is there
        return [u for u in lines if "/download/" in u] or lines, dld_url

    # ---- health ----

    def health_steps(self):
        return [("search", self._check_search), ("detail", self._check_detail),
                ("download", lambda: self._lines(HEALTH_SID))]

    def _check_search(self):
        if not next(self._search("Interstellar")):
            raise ProviderError(PARSE_ERROR, "no rows for a known title")

    def _check_detail(self):
        if not self._rows(self._page(HEALTH_WORK)):
            raise ProviderError(PARSE_ERROR, "no rows for a known work")
