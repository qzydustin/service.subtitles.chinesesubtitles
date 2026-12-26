# -*- coding: utf-8 -*-
"""The one reader of names: files, folders, releases and the titles of sites.

A name is read in stages, each a function below:

  normalise   full-width characters and brackets folded, one extension cut
  match       every vocabulary pattern runs; a hit is a Match with its span
  resolve     overlaps, then what is a year, a number, a special or a title word
  build       the Name: what the matches say, and titles from the holes between

To teach it a word, add it to a row of the vocabulary. Whatever depends on the
other parts of the name is decided in _resolve and nowhere else. Nothing is
removed from the text, so a span always tells what a reading has used.

No code is copied, but the ideas have owners: guessit (matches with spans,
titles from the holes, weak numbers, lists against ranges), anitomy (names made
of brackets, lone numbers) and Sonarr (conventions of Chinese releases).
"""
import re
import unicodedata
from dataclasses import dataclass, replace
from datetime import date
from functools import lru_cache

LONGEST = 300       # characters read of a name
WIDEST = 200        # a range of more episodes is a misprint

VIDEO_EXTS = (".mkv", ".mp4", ".avi", ".wmv", ".mpg", ".mpeg", ".ts", ".m2ts",
              ".mts", ".flv", ".webm", ".mov", ".iso", ".vob", ".rmvb", ".strm")
_EXTENSION_RE = re.compile(rf'(?:{"|".join(map(re.escape, VIDEO_EXTS))}'
                           r'|\.(?:srt|ass|ssa|sub|idx|sup|vtt|smi|zip|rar|7z))$', re.I)


# ---- the result ----

@dataclass(frozen=True)
class Release:
    """Properties that decide whether a subtitle's timing fits a video."""
    source: str = ""        # bluray, web, hdtv, dvd
    platform: str = ""      # amzn, nf, ...
    resolution: str = ""    # lines, "1080"
    edition: frozenset = frozenset()
    group: str = ""


@dataclass(frozen=True)
class Name:
    """What a name states; what it does not state stays empty or None."""
    titles: tuple = ()      # Chinese and Latin apart, in order
    year: int = None
    seasons: tuple = ()     # ranges are expanded
    episodes: tuple = ()
    weak: frozenset = frozenset()   # "episodes", "year": likely, not certain
    alt: tuple = ()         # other (season, episode) readings, None for unknown
    sequel: int = None      # number at the end of the first title
    special: bool = False   # is an OVA, SP, theatrical film of a series ...
    extras: bool = False    # adds such extras to regular episodes
    complete: bool = False
    date: tuple = None      # (year, month, day) of a dated show
    langs: tuple = ()
    bilingual: bool = False
    release: Release = Release()


@dataclass(frozen=True)
class Match:
    """A reading of the characters from start to end. A plain word may also be
    part of a title."""
    kind: str
    start: int
    end: int
    text: str
    value: object
    plain: bool = False


# ---- numbers ----

_CN_DIGIT = "一二三四五六七八九"
_CN = _CN_DIGIT + "零十百"
_CN_NUMBER_RE = re.compile(
    rf'(?:([{_CN_DIGIT}])百零?)?(?:([{_CN_DIGIT}]?)(十))?([{_CN_DIGIT}]?)')
_WORDS = ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
_ROMAN = ("i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x")


def number(raw):
    """Value of a number in digits, Chinese (to 999), Roman or English (to
    ten); 0 when it is none."""
    raw = raw.lower()
    if raw.isdecimal():
        return int(raw)
    for words in (_WORDS, _ROMAN):
        if raw in words:
            return words.index(raw) + 1
    m = _CN_NUMBER_RE.fullmatch(raw)
    if not m:
        return 0
    hundreds, tens, ten, ones = m.groups()
    return (100 * (_CN_DIGIT.find(hundreds or " ") + 1)
            + (10 * (_CN_DIGIT.find(tens) + 1 if tens else 1) if ten else 0)
            + (_CN_DIGIT.index(ones) + 1 if ones else 0))


# "01-S01E03", "02-1x03", "01v2-04": what repeats the season or is a version
_REPEATED_RE = re.compile(r's\d+[\s._]*(?=e)|(?<=\W)\d+(?=x)|(?<=\d)v\d', re.I)
_STEP_RE = re.compile(rf'(?:[^\d{_CN}]*?([-~–至到]|to))?[^\d{_CN}]*(\d+|[{_CN}]+)', re.I)


def _numbers(raw):
    """Numbers of a list ("01E02", "5、6") or range ("01-03", "一至五"), as
    far as they rise."""
    found = []
    for dash, digits in _STEP_RE.findall(_REPEATED_RE.sub("", raw)):
        n = number(digits)
        if found and not found[-1] < n <= found[-1] + WIDEST:
            break
        found += range(found[-1] + 1, n + 1) if dash and found else [n]
    return tuple(found)


def _date(*parts):
    year, month, day = map(int, parts)
    if month > 12:
        month, day = day, month
    try:
        return date(year + 2000 if year < 100 else year, month, day).timetuple()[:3]
    except ValueError:
        return None


# ---- vocabulary: words ----

CJK = r'\u3005\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af'
_KANA_RE = re.compile(r'[\u3040-\u30ff]')
# the edge of a word: not between two ASCII letters or digits, so that tags
# are found beside Chinese text as well
_EDGE = r'(?:(?<![a-z0-9])|(?![a-z0-9]))'
_SEP = r'[\s._-]?'
_CHANNELS = r'(?:[\s.]?[1-9][. ][0-2](?!\d))?(?:x\d)?'
_CODE = (r'(?:chs|cht|chi|zho|zh[-_](?:cn|tw|hans|hant)|jpsc|jptc|big5|gb|sc|tc|eng?|jpn?|jap|kor?'
         r'|zh|cn)')

# (kind, value, pattern); of two rows that fit at one place the first counts.
# A value of None is the matched text itself.
_TAGS = (
    ("junk", None, rf'★[^★]*★|★?\d{{1,2}}月新番★?|国漫|(?:^[{CJK}]+)?www\.[a-z0-9-]+\.[a-z]{{2,4}}'),
    ("resolution", "2160", r'4k|uhd'),
    ("resolution", None, r'(?:bd|hd|web)?\d{3,4}[pi](?:\d\d)?'
                         r'|\d{3,4}\s?[x*]\s?\d{3,4}p?'),
    ("edition", None, r"extended|unrated|remastered|theatrical|imax|directors?[ ._'’]?s?[ ._]?cut"
                      rf"|(?:special|ultimate|collector'?s?){_SEP}edition"
                      r"|加长版?|导演剪辑版?"),
    ("source", "bluray", rf'blu{_SEP}?ray|bd{_SEP}?rip|br{_SEP}?rip(?:mux)?|bdremux|bdmv|hd-?dvd'),
    ("source", "web", rf'web{_SEP}?(?:dl|rip|dl{_SEP}?rip|hd|cap|mux)'),
    ("source", "hdtv", rf'[ap]?hdtv(?:{_SEP}?rip|mux)?|[psl]dtv|dsr(?:ip)?|tvrip'
                       rf'|dvb(?:{_SEP}?rip)?'),
    ("source", "dvd", rf'dvd{_SEP}?(?:rip|scr|[r59])|dvd'),
    ("platform", None, r'amzn|dsnp|hmax|atvp|hulu|baha'),
    ("tag", None, r'(?:[xh][. ]?26[45]|hevc|avc|av1|xvid|divx|vp9|vc-1)'
                    r'|ma10p|hi10p?|\d{1,2}-?bits?'),
    ("tag", None, rf'(?:dts{_SEP}?(?:hd|x|es)?(?:{_SEP}(?:ma|hra))?|true{_SEP}?hd|e?-?ac-?3d?'
                    rf'|e?aac|ddp|dd(?=[\d+])\+?|flac|l?pcm|ogg|vorbis|atmos){_CHANNELS}'),
    ("tag", None, r'hdr(?:10)?[p+]?|dovi|dolby[. ]?vision|sdr|hlg|remux|3d|vr[. ]?180|mkv|mp[34]'
                  r'|\d+(?:\.\d+)?\s?(?:fps|[kmgt]b)|cd\d(?:of\d)?|readnfo|vostfr|ntsc|dvdivx'
                  r'|(?<=[\[(])[0-9a-f]{8}(?=[\])])'),
    ("lang", None, rf'(?:chs|cht|jpsc|jptc|big5|zh[-_](?:cn|tw|hans|hant))(?:[&+._ ]{_CODE})*'
                   rf'|{_CODE}(?:[&+._ ]{_CODE})+'
                   r'|(?:[简繁簡中英日国國粤粵][体體简繁簡中英日粤粵双雙]*|双|雙)'
                   r'(?:[语語]|[文体體]|双字|字幕|字(?!幕)|内[封嵌])(?:中字|中英|字幕)?'
                   r'|[简繁簡][体體]?[英日中]|中英|[内外][封挂嵌](?:字幕)?'),
    ("complete", None, rf'全\s*(?:\d+|[{_CN}]+)\s*[集话話回期季]|全[集剧]|合集|完结(?!篇)|完結(?!篇)'
                       r'|complete[. ](?:series|season|miniseries)'),
    ("special", None, r'(?:ova|oad|ncop|nced)s?(?:[\s_]?\d{1,2})?|sps?(?:\d{1,2}|[\s_]\d\d)'
                      r'|(?:nc)?(?:op|ed)\d{1,2}'
                      r'|[含附带]?(?:特[别別]篇|特典(?:映像)?|番外篇?|总集篇|總集篇|剧场版|劇場版)'
                      r'(?:\s?(?:第\d{1,2}部|\d{1,2}))?'
                      r'|(?<=[\[(])(?:movie|sps?)(?=[\])])'),
)
# plain words, which are tags only beside other tags or after the title
_PLAIN = (
    ("special", None, r'specials?|sps?|extras?|bonus|op|ed'),
    ("complete", None, r'complete|batch|collection'),
    ("source", "web", r'web'),
    ("source", "bluray", r'bd'),
    ("platform", None, r'nf|max|itunes|cr'),
    ("lang", None, _CODE),
    ("tag", None, r'proper|repack|rerip|internal|limited|real|final|end|raws?|uncut|uncensored'
                  rf'|(?:multi|dual)(?:{_SEP}(?:audio|subs?|subtitles?))?|(?:hard|soft)subs?'
                  r'|hybrid|convert|criterion|edition|version|cut|dv|dd|se|sbs|creditless'
                  r'|ws|hd|hq|hr|stv|pal|opus|v\d'
                  r'|dubbed|subbed|subs?|colorized|docu|doku|proof|sample|cam'
                  r'|french|german|english|spanish|italian|russian|korean|japanese|hindi|ita|xxx'),
)


def _compile_words(rows):
    return re.compile(_EDGE + "(?:" + "|".join(f"({pattern})" for _, _, pattern in rows) + ")"
                      + _EDGE, re.I)


_WORD_TABLES = tuple((rows, plain, _compile_words(rows))
                     for rows, plain in ((_TAGS, False), (_PLAIN, True)))

# languages by what their codes and marks contain; also for the badges of sites
_LANGS = tuple((code, re.compile(pattern, re.I)) for code, pattern in (
    ("chs", rf'[简簡]|{_EDGE}(?:chs|sc|jpsc|gb|zh[-_](?:cn|hans)){_EDGE}'),
    ("cht", rf'繁|{_EDGE}(?:cht|tc|jptc|big5|zh[-_](?:tw|hant)){_EDGE}'),
    ("yue", r'[粤粵]'),
    ("eng", rf'英|{_EDGE}eng?{_EDGE}'),
    ("jpn", rf'日|{_EDGE}(?:jpn?|jap|jpsc|jptc){_EDGE}'),
    ("kor", rf'韩|韓|{_EDGE}kor?{_EDGE}'),
))
_CHINESE_RE = re.compile(rf'中|{_EDGE}(?:chi|zho?|cn){_EDGE}', re.I)
_BILINGUAL_RE = re.compile(r'[双雙][语語字]')


# ---- vocabulary: numbers ----

_GAP = r'[\s._]*'
_DASH = r'[-~–]'
_CENTURY = r'(?:19|20)\d\d'
_NUM = rf'(?:\d{{1,4}}|[{_CN}]{{1,6}})'
_CN_JOIN = r'\s*[-~–&+至到、]\s*第?\s*'
_SEASON = r'(?:season|saison|temporada|stagione|staffel|seizoen|sezon|сезон)'
_EPISODE = r'(?:episodes?|episodio|épisode|episódio|folge|серия)'
_VERSION = r'(?:v\d|[\s_]?(?:end|fin(?:al)?)|完)?'
_MORE = (rf'(?:{_GAP}(?:(?:{_DASH}|[&+]|and){_GAP})?(?:s\d{{1,4}}{_GAP})?ep?{_GAP}\d{{1,5}}'
         rf'|x\d{{1,3}}|[-~–&+_]\d{{1,3}}(?!\d|\.\d(?!\d)))*')
# 集, 话 and 回 also begin words: 第七回合; what may follow the counter is short
_COUNTED = rf'(?=[完全终終上中下前后後国國粤粵简簡繁双雙字大]|[^{CJK}]|$)'

# (kind, pattern) with the numbers in the group of that name
_NUMBERED = tuple((kind, re.compile(f"{_EDGE}(?:{pattern}){_EDGE}", re.I)) for kind, pattern in (
    ("both", rf'(?:s|{_SEASON}{_GAP})(?P<season>\d{{1,4}})[\s._-]*(?:ep?|{_EPISODE}|x)'
             rf'{_GAP}(?P<episode>\d{{1,5}}{_MORE})(?:[ab]|{_VERSION})'),
    ("both", rf'(?:ep{_GAP})?(?!0x\d{{3}})(?P<season>\d{{1,2}}|{_CENTURY})x(?P<episode>\d{{1,3}}'
             rf'(?:(?:[\s._~–-]{{1,3}}\d{{0,4}})?x\d{{1,3}}|[-_]\d\d(?!\d*x))*)'),
    ("episode", rf'第\s*(?P<episode>{_NUM}(?:\s*[集话話回]?{_CN_JOIN}{_NUM})*)\s*[集话話回]{_COUNTED}'
                r'(?:完|end|fin)?'),
    ("episode", rf'(?P<episode>\d{{1,4}}(?:{_CN_JOIN}\d{{1,4}})*)\s*[集话話]{_COUNTED}全?'),
    ("episode", rf'(?:ep|e(?=\d))(?P<episode>\.?\s?\d{{1,4}}{_MORE})(?:[ab]|{_VERSION})'),
    ("episode", rf'{_EPISODE}{_GAP}(?P<episode>\d{{1,4}}(?:{_DASH}\d{{1,4}})?)(?:v\d)?'),
    ("episode", r'#(?P<episode>\d{1,4})'),
    ("episode", r'(?<!season[\s._])(?P<episode>\d{1,3})[\s._]?of[\s._]?\d{1,3}'),
    ("issue", rf'第\s*(?P<episode>{_NUM})\s*期{_COUNTED}'),
    ("season", rf'第\s*(?P<season>{_NUM}(?:\s*[季部]?{_CN_JOIN}{_NUM})*)\s*'
               rf'(?:季|部(?![{CJK}])|シリーズ)'),
    ("season", rf'(?P<season>\d{{1,2}}(?:{_CN_JOIN}\d{{1,2}})*)\s*[季期]'),
    ("season", r'(?:シーズン|시즌)\s*(?P<season>\d{1,2})'),
    ("season", rf's(?P<season>\d\d{_DASH}\d\d'
               rf'|\d{{1,4}}(?:{_GAP}[-~–&+]?{_GAP}s\d{{1,2}}|{_DASH}\d)*)'),
    ("season", rf'seasons{_GAP}(?P<season>\d{{1,2}}(?:\s*(?:[-~–&+]|to|and)\s*\d{{1,2}})*)'),
    # "Season 3 - 11" is an episode, "Season 1 - 4" a range
    ("season", rf'{_SEASON}{_GAP}(?P<season>\d{{1,2}}(?:[-~–&+]\d{{1,2}}'
               r'|\s+(?:-|&|to|and)\s+[1-9](?!\d))*)(?:of\d+)?'),
    ("season", rf'(?P<season>\d{{1,2}})(?:st|nd|rd|th|ª){_GAP}{_SEASON}'),
    ("date", rf'(?P<y>{_CENTURY})[\s._-]?(?P<m>[01]\d)[\s._-]?(?P<d>[0-3]\d)期?'),
    ("date", rf'(?P<m>\d\d)[\s._-](?P<d>\d\d)[\s._-](?P<y>{_CENTURY})'),
    ("date", r'(?P<y>\d\d)(?P<dot>\.?)(?P<m>[01]\d)(?P=dot)(?P<d>[0-3]\d)'),
    ("year", rf'(?P<year>{_CENTURY})(?:\s?{_DASH}\s?{_CENTURY})?'),
    ("part", rf'(?:part|pt){_GAP}(?P<part>\d{{1,2}}|{"|".join(_WORDS + _ROMAN[::-1])})'),
    ("volume", rf'vol{_GAP}(?P<volume>\d{{1,3}})(?:v\d)?'),
    ("decimal", r'\d{1,3}\.\d|\d\.\d\d'),
    ("number", rf'(?:(?<=\[)tv\s?)?(?P<episode>\d{{1,4}}(?:v\d)?'
               rf'(?:(?:[\s._]?[~&][\s._]?|[-–+])\d{{1,4}}(?:v\d)?)*)'
               rf'(?:{_VERSION}|tv(?=全))'),
))

# of overlapping matches the higher kind counts, then the longer
_RANK = {kind: rank for rank, kinds in enumerate((
    ("number",), ("decimal",), ("part", "volume"), ("year",),
    ("tag", "lang", "resolution", "edition", "source", "platform"),
    ("date",), ("season", "special"), ("episode", "issue", "complete"), ("both",),
    ("junk",))) for kind in kinds}


# ---- stages 1 and 2: normalise, match ----

_FOLD = {**{code: code - 0xFEE0 for code in range(0xFF01, 0xFF5F)}, 0x3000: " ",
         **str.maketrans("【】〖〗「」『』×", "[][][][]x")}


def _normalise(name):
    return _EXTENSION_RE.sub("", name.strip())[:LONGEST].translate(_FOLD)


def _value(kind, m):
    """The value of a numbered match; None when it makes no sense."""
    if kind == "date":
        return _date(m.group("y"), m.group("m"), m.group("d"))
    if kind == "year":
        year = int(m.group("year"))
        return year if year <= date.today().year + 1 else None
    if kind in ("part", "volume", "decimal"):
        return number(m.groupdict().get(kind, ""))
    if kind == "both":
        episodes = _numbers(m.group("episode"))
        return episodes and ((int(m.group("season")),), episodes)
    raw = m.group("season" if kind == "season" else "episode")
    values = _numbers(raw)
    if kind == "number":    # "9-1-1" is no range
        return None if "-" in raw and len(values) == 1 else values
    return None if values == (0,) and "0" not in raw else values    # 第百季


def _match(text):
    """All readings of all patterns, overlapping ones too."""
    found = []
    for rows, plain, regex in _WORD_TABLES:
        for m in regex.finditer(text):
            kind, value, _ = rows[m.lastindex - 1]
            word = m.group().lower()
            found.append(Match(kind, m.start(), m.end(), word, value or word, plain))
    for kind, regex in _NUMBERED:
        for m in regex.finditer(text):
            value = _value(kind, m)
            if value is not None:
                found.append(Match(kind, m.start(), m.end(), m.group(), value))
    return found


# ---- stage 3: resolve ----

_FILL = " ._-[](){}"    # separators and brackets
_BRACKET_RE = re.compile(r'\[[^\[\]]*\]|\([^()]*\)')
_TITLE_BRACKET_RE = re.compile(rf'\[[^\[\]]*[{CJK}]\]\.(?=[a-z])', re.I)
_CJK_RE = re.compile(f'[{CJK}]')
_TAGS_OF_RELEASE = ("tag", "resolution", "edition", "source", "platform")
_PASSING = ("season", "complete", "lang", "junk")   # a title may follow these
_OPEN = ("year", "part", "volume", "number", "decimal")     # and may contain these
_JOINED_RE = re.compile(r'(?:[+&含付附带]|with)[\s._]*$', re.I)
_CLOSED_RE = re.compile(r'[\s_.]*(?:$|[\[\](){}~])|[\s_.]+-')
_LEADING_RE = re.compile(r'\s+-\s|-(?=[^\W\d])|\.\s')
_ENDING_RE = re.compile(r'(?:end|final|完|大结局)?', re.I)
_SPACED_EPISODE_RE = re.compile(r'ep(?:isodes?)?[\s._]', re.I)


def _without_overlaps(found):
    """R1: certain before plain words, then by rank, length and position."""
    kept = []
    for m in sorted(found, key=lambda m: (m.plain, -_RANK[m.kind], m.start - m.end, m.start)):
        if all(m.end <= other.start or other.end <= m.start for other in kept):
            kept.append(m)
    return sorted(kept, key=lambda m: m.start)


def _starts(text, matches):
    """R2: where the title may begin, likeliest first: after the leading
    brackets, site and date; after the first of them; at the start. But
    "[星际穿越].Interstellar" is one title in two languages."""
    skipped = {m.start: m.end for m in matches if m.kind in ("junk", "date")}
    ends, pos = [0], 0
    while not _TITLE_BRACKET_RE.match(text, pos):
        bracket = _BRACKET_RE.match(text, pos)
        if not bracket and pos not in skipped:
            break
        end = bracket.end() if bracket else skipped[pos]
        pos = len(text) - len(text[end:].lstrip(" ._-"))
        ends.append(pos)
    return dict.fromkeys((ends[-1], ends[min(1, len(ends) - 1)], 0))


class _Reading:
    """The matches that hold when the title begins at `start`; what is left
    out is title text. Each method decides one rule."""

    def __init__(self, text, matches, start):
        self.text, self.start = text, start
        self.kept = [m for m in matches if not m.plain and m.kind not in _OPEN
                     and (m.start >= start or m.kind != "special")
                     and not self._is_film(m, matches)]
        self.stop = self._first_but(_PASSING)
        self.year = self._pick_year([m for m in matches if m.kind == "year"])
        self.number = None if self.of("both", "episode") else self._pick_number(
            [m for m in matches if m.kind in ("number", "decimal")])
        self.kept += [m for m in (self.year, self.number) if m]
        # "Dune Part Two (2024)", "Kill Bill Vol. 2 (2004)"
        self.kept += [m for m in matches if m.kind in ("part", "volume")
                      and not (self.year and self._gap(m.end, self.year.start))]
        if self.year:
            self.stop = min(self.stop, self.year.start)
        self._add_plain([m for m in matches if m.plain and m.start >= start])
        self.kept.sort(key=lambda m: m.start)

    def of(self, *kinds):
        return [m for m in self.kept if m.kind in kinds]

    def _first_but(self, kinds):
        """Where the first match of another kind stands."""
        return min((m.start for m in self.kept if m.start >= self.start and m.kind not in kinds),
                   default=len(self.text))

    def _gap(self, start, end):
        """Whether nothing but separators and brackets stands between."""
        return start <= end and not self.text[start:end].strip(_FILL)

    def alone(self, m, brackets="[("):
        """Whether brackets hold this match and nothing else."""
        return self.text[max(m.start - 1, 0)] in brackets and self.text[m.end:m.end + 1] in (
            "]", ")")

    def _is_film(self, m, matches):
        """Whether a marker belongs to the title of a film, which a year ends:
        "10x10.2018", "Star Wars Ep 4 A New Hope 1977"."""
        year = next((y.start for y in matches if y.kind == "year" and y.start >= m.end), None)
        if year is None:
            return False
        if m.kind == "both":
            return m.text[0].isdigit() and self._gap(self.start, m.start) and self._gap(m.end, year)
        return m.kind == "episode" and bool(_SPACED_EPISODE_RE.match(m.text))

    def _pick_year(self, years):
        """R3: the last one before the first tag, else one right after the
        episode. The first word and "歌手2024" are title text."""
        ahead = [y for y in years if y.start < self.stop
                 and (y.start >= self.start or self.alone(y))
                 and not (self.start == 0 and self._gap(0, y.start))
                 and not _CJK_RE.match(self.text[max(y.start - 1, 0)])]
        ends = [m.end for m in self.of("both", "episode")]
        return ahead[-1] if ahead else next(
            (y for y in years for end in ends if end <= y.start
             and _ENDING_RE.fullmatch(self.text[end:y.start].strip(_FILL))), None)

    def _pick_number(self, numbers):
        """R4: the bare number that is most likely the episode, the first one
        after a dash or the last of the others. An issue number (第3期) is an
        episode too, so only a clear form beats it."""
        tagged = self._first_but((*_PASSING, "special"))    # "OVA - 01"
        ranked = [(rank, m.start < tagged, -m.start if rank == 5 else m.start, m)
                  for m in numbers if m.start >= self.start
                  for rank in (self._number_rank(m, tagged),) if rank]
        best = max(ranked, key=lambda entry: entry[:3], default=(0, None))
        return best[-1] if best[0] > (2 if self.of("issue") else 0) else None

    def _number_rank(self, m, tagged):
        """5 "Title - 03 [", 4 "[03]", 3 "- 03 Name", 2 "Title 03", 1 "03 - Name", 0 none."""
        before, digits = self.text[self.start:m.start], re.search(r'\d+', m.text).group()
        first, resolution = self._gap(self.start, m.start), 1080 <= int(digits) < 1090
        if self.alone(m, "[") or before[-1:] == "[" and len(m.value or ()) > 1:
            return 0 if first and self.start == 0 or resolution else 4
        dashed = re.search(r'[\s_.]-[\s_.]*$', before)
        # a number before the year of a film is its title's: "Fantastic 4 (2005)"
        if m.start > tagged or self.year and m.start < self.year.start \
                and self.start == 0 and not (dashed and len(digits) == 2):
            return 0
        if first:
            whole = len(digits) < 4 and self._gap(m.end, len(self.text))
            return int(whole or len(digits) > 1 and bool(_LEADING_RE.match(self.text, m.end)))
        after = self._skip(m.end)
        closed = any(other.start == after for other in self.kept) \
            or bool(_CLOSED_RE.match(self.text, m.end))
        if dashed:      # One Piece has passed 1080
            return 0 if resolution and not (closed and self.start) else 5 if closed else 3
        # Not the 100 of "Zom 100 S2", which says where the episode would stand, nor that
        # of "Mob Psycho 100 OVA", as extras have their own numbers, nor one of "12 12 12"
        seasons, following = self.of("season"), self.text[after:after + 1]
        if resolution or self.of("special") or not any(map(str.isalpha, before)) \
                or not closed and following.isdigit() \
                or seasons and not any(self._gap(s.end, m.start) for s in seasons):
            return 0
        # "Paddington 2" is a sequel, "Blade Runner 2049" and "OSS 117 Nest of Spies" are
        # titles; a fansub group, a zero in front or a Chinese title speak for an episode
        numbered = self.start > 0 or digits[0] == "0"
        clear = len(digits) in (2, 3) and (closed or numbered or _CJK_RE.search(before)) \
            or len(digits) == 4 and numbered or len(m.value or ()) > 1 or self.alone(m)
        return 2 if clear else 0

    def _skip(self, pos):
        """The position after the separators and brackets at pos."""
        return len(self.text) - len(self.text[pos:].lstrip(_FILL))

    def _add_plain(self, words):
        """Plain words count after the title, beside a tag or season, alone in
        brackets, and languages at the very end ("Title.en"). R6: a special is
        no first word, nor in the title of an episode ("Special Ops S01E05")."""
        tags = {m.start for m in self.of("lang", "complete", "special", *_TAGS_OF_RELEASE)}
        numbers = {m.start for m in self.of("episode", "number")}
        regular = any(any(m.value[0]) for m in self.of("both"))
        for m in reversed(words):
            after, end = self._skip(m.end), len(self.text)
            fits = after in tags or self.alone(m)
            if m.kind == "special":
                fits = not regular and (
                    self._gap(0, m.start) and after == end
                    or not self._gap(self.start, m.start) and (
                        fits or after == end or after in numbers
                        or _JOINED_RE.search(self.text[:m.start])
                        or m.start > self.stop and self.text[after:after + 1].isdigit()))
            elif not fits:
                fits = m.start > self.stop or m.kind == "lang" and after == end \
                    or any(self._gap(s.end, m.start) for s in self.of("season"))
            if fits:
                self.kept.append(m)
                tags.add(m.start)


# ---- stage 4: build ----

# between titles: "甲 / Title", "[甲][Title]", "Title (Other)"
_PIECE_RE = re.compile(rf'\s[/|]|[/|]\s|(?<=[{CJK}])[/|]|[/|](?=[{CJK}])'
                       r'|[\])][\s._]*[\[(]|[\[(](?=[^\[\]()]*[\])]?[\s._]*$)')
_BLANK_RE = re.compile(rf'_+|(?<!\d)\.+|\.+(?!\d)|(?<=[{CJK}!?])·(?=[a-z])', re.I)
_TRIM = " ._-~:,+&#|/·"
_SEQUEL_RE = re.compile(rf'(?:(?<=[{CJK}])|(?<=\s))(\d{{1,2}}|[IVX]+)$')
_GROUP_RE = re.compile(r'-([a-z0-9]{2,20})(?:\[[a-z0-9.]+\])?$', re.I)
_BRACKET_GROUP_RE = re.compile(r'[\[(]([^\[\]()]{2,40})[\])]')


def _script(letters):
    """That of the first letter: "cjk", "other", or "" without letters."""
    first = next(filter(str.isalpha, letters), "")
    return first and ("cjk" if _CJK_RE.match(first) else "other")


def _pieces(hole):
    """The titles in a stretch of text, cut where the script changes. A number
    stays with the title before it."""
    for piece in _PIECE_RE.split(hole.rstrip(_FILL)):
        titles, last = [[]], ""
        for word in _BLANK_RE.sub(" ", piece).split():
            script = _script(word)
            if script and last and script != last:
                titles.append([])
            last = _script(reversed(word)) or last
            titles[-1].append(word)
        for title in (" ".join(words).strip(_TRIM) for words in titles):
            whole = _BRACKET_RE.sub("", title)
            yield title if whole.strip() and not set(whole) & set("[]()") \
                else title.strip("[]()" + _TRIM)


def _titles(reading):
    """R7: titles from the holes up to the first match that ends them. After a
    season only the title in the other script or behind a slash is one."""
    titles, pos, passed = [], reading.start, False
    for m in [*(m for m in reading.kept if m.end > pos), None]:
        hole = reading.text[pos:m.start if m else None]
        for title in _pieces(hole):
            # a lone digit is a title only when there is nothing else
            wordy = _script(title) or re.search(r'\d\d' if reading.start else r'\w', title)
            if wordy and (not passed or not titles or hole.strip()[:1] in ("/", "|")
                          or _script(title) not in map(_script, titles)):
                titles.append(title)
        if not m or m.kind not in _PASSING and not (m.kind == "episode" and reading.alone(m)) \
                and (titles or m.kind not in ("number", "special")):
            return tuple(titles)
        pos, passed = m.end, passed or m.kind != "junk"


def _numbering(reading):
    """R5: (seasons, episodes, whether they are weak, alt)."""
    both, listed, bare = reading.of("both"), reading.of("episode"), reading.number
    issues = [] if both else reading.of("issue")
    seasons, episodes = both[0].value if both else (
        tuple(sorted({n for m in reading.of("season") for n in m.value})),
        listed[0].value if listed else bare.value if bare and bare.value else ())
    weak, alt = bool(bare), ()
    if issues and (episodes or _KANA_RE.search(reading.text[:issues[0].start])):
        seasons = seasons or issues[0].value    # 第二期 第05话, 葬送のフリーレン 第2期
    elif issues:
        episodes, weak, alt = issues[0].value, True, ((issues[0].value[0], None),)
    elif bare and len(episodes) == 1 and episodes[0] > 100 \
            and re.match(r'0|\d{3}(?!\d)', bare.text):
        alt = (divmod(episodes[0], 100),)
    if seasons:     # a number beside a season is its episode
        weak, alt = False, ()
    if not episodes:
        alt = tuple((None, m.value) for m in reading.of("part")[:1])
    return seasons, episodes, weak and bool(episodes), alt


def _release(reading):
    text, tags = reading.text, reading.of(*_TAGS_OF_RELEASE)
    source, platform, resolution = (next((m.value for m in tags if m.kind == kind), "")
                                    for kind in ("source", "platform", "resolution"))
    # the last "-Group", before the languages of a subtitle
    last = max((m.end for m in tags), default=0)
    end = min((m.start for m in reading.of("lang") if m.start > last), default=len(text))
    group = _GROUP_RE.search(text[:end].rstrip(" ._"))
    if group and (group.start() < reading.stop
                  or any(m.start <= group.start(1) < m.end for m in reading.kept)):
        group = None
    if not group and reading.start:
        group = _BRACKET_GROUP_RE.match(text)
    return Release(source, platform, "".join(re.findall(r'\d+', resolution)[-1:]),
                   frozenset(re.sub(rf"[^a-z{CJK}]", "", m.value) for m in tags
                             if m.kind == "edition"), group.group(1).lower() if group else "")


def languages(text):
    """Codes of the languages that a badge or tag names ("简体", "chs&eng")."""
    return tuple(code for code, regex in _LANGS if regex.search(text))


def _is_bilingual(tag):
    found = set(languages(tag))
    return bool(_BILINGUAL_RE.search(tag)) or "eng" in found and bool(
        found & {"chs", "cht"} or _CHINESE_RE.search(tag))


def _build(reading, titles):
    text, year, specials = reading.text, reading.year, reading.of("special")
    seasons, episodes, weak, alt = _numbering(reading)
    # "Reply.1988.S01E20": the year may be the end of the title
    doubted = year and re.match(r'[\s._-]', text[year.end:]) and any(
        not text[year.end:m.start].strip(_FILL) and m.start > year.end
        for m in reading.of("both", "episode", "season"))
    # "S03+OVA", "全集 含特典", "特典付" name additions
    added = [m for m in specials if _JOINED_RE.search(text[:m.start])
             or m.text[0] in "含附带" or text[m.end:m.end + 1] == "付"]
    sequel = _SEQUEL_RE.search(titles[0]) if titles else None
    sequel = number(sequel.group(1)) if sequel else 0
    langs = [m.text for m in reading.of("lang")]
    return Name(
        titles=titles, year=year.value if year else None, seasons=seasons, episodes=episodes,
        weak=frozenset(name for name, holds in (("episodes", weak), ("year", doubted)) if holds),
        alt=alt, sequel=sequel if sequel > 1 else None,
        special=len(specials) > len(added) or seasons == (0,)
        or reading.number is not None and reading.number.kind == "decimal",
        extras=bool(added), complete=bool(reading.of("complete")),
        date=next((m.value for m in reading.of("date")), None),
        langs=languages(" ".join(langs)), bilingual=any(map(_is_bilingual, langs)),
        release=_release(reading))


@lru_cache(4096)
def parse(name):
    """Read one name: a file or folder without its path, a release, the title
    of a site or typed text."""
    text = _normalise(name)
    matches = _without_overlaps(_match(text))
    # a leading bracket is the group, unless no title would remain
    for start in _starts(text, matches):
        reading = _Reading(text, matches, start)
        titles = _titles(reading)
        if titles:
            break
    return _build(reading, titles)


# ---- paths and comparison ----

GENERIC_FOLDERS = frozenset((
    "movie", "movies", "film", "films", "tv", "tvshows", "tv shows", "shows", "series", "anime",
    "video", "videos", "media", "download", "downloads", "电影", "电视剧", "动漫", "动画", "下载",
    "视频", "新建文件夹"))
_WORD_RE = re.compile(rf'[^\W\d_]{{3}}|[{CJK}]')


def _states_title(name):
    """Whether a name has a title that is more than numbers or a hash."""
    title = "".join(name.titles[:1])
    return bool(title) and (title.isalpha() or bool(_WORD_RE.search(title)))


def parse_path(path):
    """R8: read a file with its folders: they supply the season and the title
    that its own name lacks, the nearest first, and a folder of specials
    marks it."""
    *folders, own = [parse(part) for part in re.split(r'[\\/]', path) if part] or [Name()]
    folders.reverse()
    found = {}
    if not own.seasons:
        found["seasons"] = next((f.seasons for f in folders if len(f.seasons) == 1), ())
    outer = next((f for f in folders if _states_title(f)
                  and key(f.titles[0]) not in GENERIC_FOLDERS), None)
    if outer and not _states_title(own):
        found.update(titles=outer.titles, sequel=outer.sequel, year=own.year or outer.year)
    if any(f.special and not (f.seasons or f.episodes or f.extras) for f in folders) \
            and not (own.episodes and any(own.seasons)):
        found["special"] = True
    return replace(own, **found)


def key(title):
    """The form in which titles are compared: case, width, accents,
    punctuation and the way a sequel is numbered do not count."""
    text = unicodedata.normalize("NFKD", title).casefold().replace("&", " and ")
    text = "".join(c for c in text if not unicodedata.combining(c) and c not in "'’")
    text = " ".join(re.findall(r'[^\W_]+', unicodedata.normalize("NFC", text)))
    text = re.sub(r'(?<=\s)(?:x|ix|iv|v?i{2,3}|vi?)$', lambda m: str(number(m.group())), text)
    return re.sub(rf'(?<=[{CJK}]) (?=\d)', "", text)
