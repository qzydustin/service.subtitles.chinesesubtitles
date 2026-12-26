# -*- coding: utf-8 -*-
"""Data models shared by the core, the providers and the Kodi layer.

Unknown is a value: a field that the source does not state stays None (or
empty), it is never guessed.
"""
from dataclasses import dataclass, field


def noop_log(message):
    """Default logger; every core entry point accepts a `log` callable."""


MOVIE, TV = "movie", "tv"

# ---- external ids ----

# What an id identifies. UNKNOWN never counts as any of the others.
SCOPE_MOVIE, SCOPE_SERIES, SCOPE_SEASON, SCOPE_EPISODE, SCOPE_UNKNOWN = (
    "movie", "series", "season", "episode", "unknown")


@dataclass(frozen=True)
class ExternalId:
    """An id of a work in a public database, with what it stands for.

    namespace is imdb, tmdb or douban; a provider's own ids live in
    provider_work_id / provider_subtitle_id and never travel between sites.
    season/episode qualify season- and episode-scoped ids.
    """
    namespace: str
    value: str                  # normalised (identity.make_id)
    scope: str = SCOPE_UNKNOWN
    season: int = None
    episode: int = None
    source: str = ""            # "kodi", "user" or a provider name
    confidence: float = 0.0
    evidence: str = ""          # raw text or URL it was read from


# ---- what is playing ----

@dataclass
class MediaContext:
    """The played item. season 0 means specials; None means unknown."""
    media_type: str = None      # MOVIE, TV or None (unknown)
    title: str = ""             # movie or series title
    original_title: str = ""
    aliases: list = field(default_factory=list)
    year: int = None            # movie year, or the series' year for TV
    season: int = None
    episode: int = None
    absolute_episode: int = None
    video_filename: str = ""
    movie_hash: str = ""        # OpenSubtitles hash, when it was cheap to compute
    external_ids: list = field(default_factory=list)

    @property
    def titles(self):
        """Every distinct known title, best first."""
        return list(dict.fromkeys(t for t in (self.title, self.original_title, *self.aliases) if t))


# ---- candidates ----

@dataclass
class WorkCandidate:
    """A movie, or one season of a series, as one provider lists it."""
    provider: str
    provider_work_id: str
    title: str = ""             # the site's own title, shown to the user
    aliases: list = field(default_factory=list)
    year: int = None
    media_type: str = None
    season: int = None
    external_ids: list = field(default_factory=list)


# Canonical vocabularies; ORIGINS is ordered best-first.
LANGS = ("chs", "cht", "eng")
FORMATS = ("ass", "srt", "ssa", "sub", "sup", "vtt")
ORIGINS = ("official", "reprint", "original", "ai", "machine")


@dataclass
class SubtitleCandidate:
    """One subtitle entry of one provider."""
    provider: str
    provider_subtitle_id: str
    title: str                                    # release or file name as listed
    download_ref: str = ""    # stable id or official page URL, never a signed link
    page_url: str = ""                            # official page a person can open, never signed
    work_title: str = ""                          # the work, when the site names it apart
    work_year: int = None
    langs: list = field(default_factory=list)     # codes of LANGS, or others such as "yue"
    bilingual: bool = None
    formats: list = field(default_factory=list)   # codes of FORMATS
    origins: list = field(default_factory=list)   # codes of ORIGINS
    group: str = ""                               # fansub or uploader
    season: int = None    # of the page or as stated; the service adds that of the name
    episode: int = None
    is_pack: bool = None
    downloads: int = None
    hash_match: bool = False
    machine_translated: bool = None
    ai_translated: bool = None
    hearing_impaired: bool = None
    external_ids: list = field(default_factory=list)
    match_score: float = 0.0                      # set by matching.rank_subtitles


# ---- outcomes ----

# One vocabulary for searches, downloads and health checks.
OK = "ok"
NO_RESULTS = "no_results"          # the site answered and has nothing
UNDECIDED = "undecided"            # several works may be meant; only searches end so
DISABLED = "disabled"
NOT_CONFIGURED = "not_configured"
AUTH_FAILED = "authentication_failed"
RATE_LIMITED = "rate_limited"
NETWORK_ERROR = "network_error"
TIMEOUT = "timeout"
CHALLENGE_REQUIRED = "challenge_required"
PARSE_ERROR = "parse_error"
DOWNLOAD_UNAVAILABLE = "download_unavailable"
INVALID_FILE = "invalid_file"
CANCELLED = "cancelled"


class ProviderError(Exception):
    """A provider step that ended in a known state other than OK."""

    def __init__(self, status, reason="", page_url="", retry_after=None):
        super().__init__(f"{status}: {reason}" if reason else status)
        self.status = status
        self.reason = reason            # short, free of secrets; may be shown to the user
        self.page_url = page_url        # where a person can continue (CHALLENGE_REQUIRED)
        self.retry_after = retry_after  # seconds (RATE_LIMITED)


@dataclass
class ProviderResult:
    """What one provider's search came to."""
    provider: str
    status: str = OK
    work: WorkCandidate = None                      # the work the subtitles belong to
    choices: list = field(default_factory=list)     # WorkCandidates, best first, when UNDECIDED
    subtitles: list = field(default_factory=list)
    used_ids: set = field(default_factory=set)      # (namespace, value) searched with
    used_titles: list = field(default_factory=list)     # and the titles


@dataclass
class DownloadedFile:
    """Raw bytes of one download, before validation."""
    filename: str
    data: bytes


@dataclass
class DownloadResult:
    """Validated subtitle files of one download, or why there are none."""
    status: str = OK
    reason: str = ""
    page_url: str = ""
    files: list = field(default_factory=list)       # names as packed
    paths: list = field(default_factory=list)       # same order as files
    entries: list = field(default_factory=list)     # what the archive held when INVALID_FILE


@dataclass
class HealthStep:
    """One checked stage of a provider: search, detail, auth or download."""
    stage: str
    status: str
    elapsed: float = 0.0
    reason: str = ""


# ---- back from the cache's JSON ----

def _from_dict(cls, data):
    return cls(**{**data, "external_ids": [ExternalId(**i) for i in data["external_ids"]]})


def work_from_dict(data):
    return _from_dict(WorkCandidate, data)


def subtitle_from_dict(data):
    return _from_dict(SubtitleCandidate, data)


# ---- labels ----

LANG_MARKS = {"chs": "简", "cht": "繁", "yue": "粤", "eng": "英"}
ORIGIN_LABELS = {"official": "官方", "reprint": "精修", "original": "原创", "ai": "AI", "machine": "机翻"}


def hides_chinese(langs, bilingual):
    """Whether a subtitle is bilingual without saying which Chinese it holds."""
    return bool(bilingual) and not {"chs", "cht", "yue"} & set(langs)


def build_label(sub):
    """Display label such as [简英][官方][ASS][合集][YYeTs] name.srt."""
    langs = "".join(mark for code, mark in LANG_MARKS.items() if code in sub.langs)
    parts = ("双语" if hides_chinese(sub.langs, sub.bilingual) else langs,
             next((text for key, text in ORIGIN_LABELS.items() if key in sub.origins), ""),
             "/".join(f.upper() for f in sub.formats[:2]),
             "合集" if sub.is_pack else "",
             sub.group)
    return "".join(f"[{p}]" for p in parts if p) + " " + sub.title
