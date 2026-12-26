# -*- coding: utf-8 -*-
"""Title and filename parsing: seasons, episodes, years, release names."""
import re
from dataclasses import dataclass
from datetime import date

CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
          "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_CN_DIGITS = "".join(CN_NUM)  # charset of a Chinese season count
_CN_SEASON = rf'第([{_CN_DIGITS}\d]+)\s*季'
_WORD_SEASON = r'season[\s._]*(\d{1,2})(?!\d)'
SEASON_RE = re.compile(f'{_CN_SEASON}|{_WORD_SEASON}', re.I)
_CENTURY = r'(?:19|20)\d{2}'
YEAR_RE = re.compile(rf'[（(]\s*({_CENTURY})\s*[)）]')


def season_number(raw):
    """Chinese-numeral or digit season string -> int (0 when unparsable).
    Compounds through 九十九 parse: 十一 -> 11, 二十九 -> 29."""
    if raw.isdigit():
        return int(raw)
    tens, sep, ones = raw.partition("十")
    if not sep:
        return CN_NUM.get(raw, 0)
    if (not tens or tens in CN_NUM) and (not ones or ones in CN_NUM):
        return (CN_NUM[tens] if tens else 1) * 10 + (CN_NUM[ones] if ones else 0)
    return 0


def season_of(title):
    """Season stated by a work title, or None."""
    m = SEASON_RE.search(YEAR_RE.sub(" ", title))
    return (season_number(m.group(1) or m.group(2)) or None) if m else None


def is_latin(text):
    """Whether a title is written in Latin letters, as release names are."""
    return all(ord(c) < 0x370 or c in "‘’“”–—…" for c in text) and any(c.isalpha() for c in text)


def release_titles(titles):
    """Titles for sites that search release names: Latin ones first."""
    return sorted(titles, key=lambda t: not is_latin(t))


# ---- filename parsing (fallback for unscraped media) ----

VIDEO_EXTS = (".mkv", ".mp4", ".avi", ".wmv", ".mpg", ".mpeg", ".ts", ".m2ts",
              ".mts", ".flv", ".webm", ".mov", ".iso", ".vob", ".rmvb", ".strm")

# trailing season marker in folder names: "电锯人 第一季", "Show Season 2", "Show S02"
FOLDER_SEASON_RE = re.compile(rf'(?:{_CN_SEASON}|{_WORD_SEASON}|S(\d{{1,2}}))\s*$', re.I)
# ordinal and bare forms, anywhere in a name
_OTHER_SEASON_RE = re.compile(r'(?<![a-z0-9])s(\d{1,2})(?![a-z0-9])'
                              r'|(?<!\d)(\d{1,2})(?:st|nd|rd|th)[\s._]+season', re.I)
# a bare episode number: long-running anime pass 1000, but 1080 is a
# resolution and 1900 and up may be a year
_NUMBER = r'(?P<e>\d{1,3}|10[0-79]\d|1[1-8]\d\d)'
# episode markers, most specific first; (?P<s>) is the season when the form carries one
EPISODE_RES = tuple(re.compile(p, re.I) for p in (
    r'(?:s|season[\s._]*)(?P<s>\d{1,2})[.\s_]*(?:e|ep[.\s_]*|episode[.\s_]*)(?P<e>\d{1,4})(?!\d)',
    rf'第(?P<s>[{_CN_DIGITS}\d]+)季.*?第\s*(?P<e>[{_CN_DIGITS}\d]+)\s*[集话話回]',
    # not the bare word: "Star Wars Episode 1" is a film
    r'(?<![a-z0-9])(?:e|ep[.\s_]*)(?P<e>\d{1,4})(?:v\d)?(?![a-z0-9])',
    rf'第\s*(?P<e>[{_CN_DIGITS}\d]{{1,4}})\s*[集话話回]',
    r'(?<![a-z0-9])(?P<s>\d{1,2})x(?P<e>\d{2,3})(?![a-z0-9])',
    # fansub "[Group] Title - 03 [BD]" / "- 03v2": the spaced dash excludes
    # DTS-HD, the lookahead excludes "- 1080p" and "- 5.1"
    rf'(?:^|[\s_])-[\s_]*{_NUMBER}(?:v\d)?(?=[\s_\[(]|\.(?!\d)|$)',
    # fansub "[Group][Title][03][1080p]", "[03v2]", "【03】"; of two in a row
    # the first is the title: "[86][05]"
    rf'[\[【]{_NUMBER}(?:v\d)?(?:[\s_]*end)?[集话話]?[\]】](?![\[【]\d{{1,2}}(?:v\d)?[\]】])',
))
YEAR_TOKEN_RE = re.compile(rf'^{_CENTURY}$')
_BRACKET_YEAR_RE = re.compile(rf'[(（\[]({_CENTURY})[)）\]]')
# "[Group] Title"; what follows "[REC] 2 (2009)" is no title
_GROUP_PREFIX_RE = re.compile(r'^[\[【][^\]】]*[\]】][\s_]*(?=[^\W\d_])')


def _episode(name):
    """(season, episode, start) of the first marker in a name: season is
    None for a bare episode form, everything None without a marker."""
    for regex in EPISODE_RES:
        m = regex.search(name)
        if m and (m.group("e").isdigit() or season_number(m.group("e"))):
            season = m.groupdict().get("s")
            return (season_number(season) if season else None,
                    season_number(m.group("e")), m.start())
    return None, None, None


def episode_marker(name):
    """(season, episode) ints carried by a filename; either may be None."""
    return _episode(name)[:2]

# release tags stripped from parsed titles, grouped by what they describe;
# the sub runs on tokens already split on . _ - space, so only dot-free
# spellings can occur (h264, never h.264)
JUNK_TAGS = {
    "resolution": ("720p", "1080p", "1080i", "2160p", "4k"),
    "codec": ("x264", "x265", "h264", "h265", "hevc", "avc"),
    "source": ("bluray", "bdrip", "brrip", "webdl", "webrip", "web",
               "hdtv", "dvdrip", "remux", "hdrip"),
    "platform": ("amzn", "nf"),
    "audio": ("dd", "ddp", "dd5", "dd51", "ddp5", "ddp51"),
    "edition": ("proper", "repack", "internal", "limited", "extended", "complete"),
    "range": ("8bit", "10bit", "hdr", "hdr10", "dv"),
}


_JUNK = frozenset(sum(JUNK_TAGS.values(), ()))


def parse_filename(name):
    """Extract {title, year, season, episode} from a release filename.

    Rules applied in order: a leading "[Group]" goes, the first episode
    marker ends the title, so does a season before it and the last standalone
    or bracketed (19|20)xx token, the year. Separators '.'/'_'/'-'/' ' become
    spaces. Whole release tags are dropped, but those that are plain words
    ("Complete", "Web") only when nothing marked the title's end; residue like
    a lone 'DL' can survive. Fields stay empty when nothing parses.
    """
    out = {"title": "", "year": "", "season": "", "episode": ""}
    name = (name or "").strip()
    if name.lower().endswith(VIDEO_EXTS):  # only a real extension; "Show.2024" keeps its year
        name = name[:name.rfind(".")]
    name = _BRACKET_YEAR_RE.sub(r" \1 ", _GROUP_PREFIX_RE.sub("", name))
    if not name:
        return out

    season, episode, start = _episode(name)
    if episode is not None:
        name = name[:start]
        if season is None:  # "Title S2 - 05", "Title 2nd Season - 05"
            m = FOLDER_SEASON_RE.search(name) or _OTHER_SEASON_RE.search(name)
            if m and not name[m.end():].strip():
                season, name = season_number(next(filter(None, m.groups()))), name[:m.start()]
        out["season"], out["episode"] = str(season or ""), str(episode)

    tokens = [t for t in re.split(r"[.\-_ ]+", name) if t]
    # the last one, never the first word: "2001.A.Space.Odyssey.1968",
    # "Blade.Runner.2049.2017"; a year still to come belongs to the title
    years = [i for i, token in enumerate(tokens) if i and YEAR_TOKEN_RE.match(token)
             and int(token) <= date.today().year + 1]
    if years:
        out["year"] = tokens[years[-1]]
        tokens = tokens[:years[-1]]
    marked = years or episode is not None
    out["title"] = " ".join(t for t in tokens if t.strip("[]()").lower() not in _JUNK
                            or marked and t.isalpha())
    return out


# ---- what a subtitle or video name covers ----

@dataclass(frozen=True)
class Coverage:
    """Seasons and episodes a name states. Empty means it states none;
    special marks OVA, SP and the like, which no regular episode matches."""
    seasons: tuple = ()
    episodes: tuple = ()
    special: bool = False


_SEASON_SPAN_RES = tuple(re.compile(p, re.I) for p in (
    # "S2 - 05" is an episode, so a spaced dash needs the second S
    r'(?<![a-z0-9])s(\d{1,2})(?:\s*[-~–～]\s*s|[-~–～])(\d{1,2})(?![a-z0-9])',
    rf'第?([{_CN_DIGITS}\d]+)\s*季?\s*[-~–～至到]\s*第?([{_CN_DIGITS}\d]+)\s*季',
    r'(?:season[\s._]*(\d{1,2})[-~–～]|seasons[\s._]*(\d{1,2})\s*[-~–～]\s*)(\d{1,2})(?![a-z0-9])',
))
_EPISODE_SPAN_RES = tuple(re.compile(p, re.I) for p in (
    # S01E01-E02, E01E02E03, E17.E18, EP01-12; not E01-1080p, E05-10bit or E05-5.1
    r'(?:(?<![a-z0-9])|s\d{1,2}[\s._]*)ep?(\d{1,3})'
    r'(?:(?:[\s._]*(?:[-~–～&+][\s._]*)?(?:s\d{1,2}[\s._]*)?ep?|[-~–～&+])(\d{1,3}))+'
    r'(?:v\d)?(?![a-z0-9]|\.\d\b)',
    rf'第\s*([{_CN_DIGITS}\d]{{1,4}})\s*[集话話回]?\s*[-~–～&+至到、]'
    rf'\s*第?\s*([{_CN_DIGITS}\d]{{1,4}})\s*[集话話回]',
    # [01-12], [01-13END], [01-12+OVA], [01-24 精校合集]; not the date (09-11-2001)
    r'[\[【(](\d{1,3})\s*[-~–～]\s*(\d{1,3})(?=end|fin|[^a-z0-9.\-])[^\]】)]*[\]】)]',
))
_CN_SPECIAL = r'特[别別]篇|特典|番外'
SPECIAL_RE = re.compile(r'(?<![a-z])(?:ova|oad|sp|special|ncop|nced)s?(?![a-z])'
                        rf'|{_CN_SPECIAL}|总集篇|總集篇|剧场版|劇場版', re.I)
_CN_SPECIAL_RE = re.compile(_CN_SPECIAL)


def _span(regexes, name):
    for regex in regexes:
        m = regex.search(name)
        if m:
            first, last = map(season_number, filter(None, m.groups()))
            if first < last <= first + 200:
                return tuple(range(first, last + 1))
    return ()


def coverage(name):
    """Coverage of a release, subtitle or work name."""
    seasons = _span(_SEASON_SPAN_RES, name)
    episodes = _span(_EPISODE_SPAN_RES, name)
    season, episode = episode_marker(name)
    # "Special" and "SP" are title words too: S01E05 outranks them
    special = (_CN_SPECIAL_RE if season else SPECIAL_RE).search(name)
    if not seasons:
        if season is None:
            m = SEASON_RE.search(name) or _OTHER_SEASON_RE.search(name)
            raw = next(filter(None, m.groups())) if m else ""
            season = season_number(raw) if raw.isdigit() else season_number(raw) or None
        seasons = () if season is None else (season,)
    if not episodes and episode is not None:
        episodes = (episode,)
    return Coverage(seasons, episodes, bool(special) or seasons == (0,))


# ---- release properties ----

@dataclass(frozen=True)
class Release:
    """Properties that decide whether a subtitle's timing fits a video."""
    source: str = ""        # bluray, web, hdtv, dvd
    platform: str = ""      # amzn, nf, ...
    resolution: str = ""
    edition: frozenset = frozenset()
    group: str = ""


_SOURCES = (("bluray", r'blu-?ray|bd-?rip|br-?rip|bdremux|uhd'), ("web", r'web-?dl|web-?rip|web'),
            ("hdtv", r'hdtv|pdtv'), ("dvd", r'dvd-?rip|dvd'))
_SOURCE_RES = tuple((key, re.compile(rf'(?<![a-z0-9])(?:{p})(?![a-z0-9])', re.I))
                    for key, p in _SOURCES)
_PLATFORM_RE = re.compile(r'(?<![a-z0-9])(amzn|nf|dsnp|hmax|max|atvp|hulu|itunes|cr|baha)(?![a-z0-9])', re.I)
_RESOLUTION_RE = re.compile(r'(?<!\d)(\d{3,4})[pi](?![a-z0-9])|(?<![a-z0-9])(4k)(?![a-z0-9])', re.I)
_EDITION_RE = re.compile(r"(?<![a-z])(extended|unrated|remastered|theatrical|imax|"
                         r"directors?[ ._'’]?s?[ ._]?cut)(?![a-z])|(加长版?|导演剪辑版?)", re.I)
_GROUP_RE = re.compile(r'-([a-z0-9]{2,20})(?:\[[a-z0-9.]+\])?$', re.I)
_YEAR_WORD_RE = re.compile(rf'(?<![a-z0-9]){_CENTURY}(?![a-z0-9])', re.I)
_FANSUB_RE = re.compile(r'^[\[【]([^\]】]{2,40})[\]】]')
_NOT_GROUPS = {"dl", "rip", "ray", "hd", "ma", "es", "x"}
_SUB_TAIL_RE = re.compile(r'(?:[._ \-](?:chs|cht|eng|zh|en|sc|tc|cn|gb|big5'
                          r'|简体?|繁体?|英文?|中英|双语|简英|繁英)'
                          r'(?:[&+._](?:chs|cht|eng|en))*)+(?:[\u4e00-\u9fff]\w*)?$', re.I)


def parse_release(name):
    """Release properties stated by a video or subtitle name."""
    stem = re.sub(r'\.(?:srt|ass|ssa|sub|sup|vtt|zip|rar|7z)$', '', name.strip(), flags=re.I)
    if stem.lower().endswith(VIDEO_EXTS):
        stem = stem[:stem.rfind(".")]
    stem = _SUB_TAIL_RE.sub("", stem)
    # "Mad Max" and "Charlotte's Web" name neither a platform nor a source
    ends = [m.end() for m in _YEAR_WORD_RE.finditer(stem)]
    tags = stem[_episode(stem)[2] or (ends[-1] if ends else 0):]
    platform, resolution = _PLATFORM_RE.search(tags), _RESOLUTION_RE.search(stem)
    group = _GROUP_RE.search(stem) or _FANSUB_RE.search(stem)
    group = group.group(1).lower() if group else ""
    return Release(
        source=next((key for key, regex in _SOURCE_RES if regex.search(tags)), ""),
        platform=platform.group(1).lower() if platform else "",
        resolution=(resolution.group(1) or "2160") if resolution else "",
        edition=frozenset(re.sub(r"[^a-z\u4e00-\u9fff]", "", m.group(0).lower())
                          for m in _EDITION_RE.finditer(stem)),
        group="" if group in _NOT_GROUPS or re.fullmatch(r'\d+[pi]?', group) else group)
