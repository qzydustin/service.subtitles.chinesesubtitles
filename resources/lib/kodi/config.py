# -*- coding: utf-8 -*-
"""Add-on settings: the core's Config and the one-time v2 reset."""
import os

from core.cache import Cache
from core.http import NO_PROXY
from core.models import FORMATS, ORIGINS
from core.providers.registry import PROVIDERS
from core.service import Config

from .common import ADDON, PROFILE, log

VERSION = ADDON.getAddonInfo("version")
SETTINGS_VERSION = 2
# Every setting v1 had. v2 uses other ids, so none of them is read any more;
# Kodi keeps the stored values (a proxy password among them) until blanked.
V1_SETTINGS = ("proxy_follow_kodi", "proxy_use", "proxy_server", "cutsubfn", "filter_bilingual",
               *(f"filter_lang_{x}" for x in ("chs", "cht", "eng")),
               *(f"filter_src_{x}" for x in ("official", "reprint", "original", "ai", "machine")),
               *(f"filter_fmt_{x}" for x in ("ass", "srt", "ssa", "sub", "sup", "vtt")))


def text(key):
    return ADDON.getSetting(key).strip()


def flag(key):
    return ADDON.getSetting(key) == "true"


def number(key, default):
    value = text(key)
    return int(value) if value.isdigit() else default


def migrate():
    """Drop v1's stored settings, once. Subtitles and media are not touched."""
    if number("settings_version", 0) >= SETTINGS_VERSION:
        return
    for key in V1_SETTINGS:
        if ADDON.getSetting(key):
            ADDON.setSetting(key, "")
    ADDON.setSetting("settings_version", str(SETTINGS_VERSION))
    log("settings of the previous major version were reset")


def proxy():
    """Mode 0 (and an address left empty) is Kodi's own proxy, 1 none, 2 the one given."""
    return {1: NO_PROXY, 2: text("proxy_url")}.get(number("proxy_mode", 0), "")


def provider_order():
    """Every provider in the user's order. A name picked twice counts once
    and names not picked keep their default place at the end."""
    picked = [text(f"provider_order_{n + 1}") for n in range(len(PROVIDERS))]
    return [n for n in dict.fromkeys([*picked, *PROVIDERS]) if n in PROVIDERS]


def languages():
    """Allowed subtitle languages, best first. Cantonese goes with traditional."""
    return (["chs"] if flag("lang_chs") else []) \
        + (["cht", "yue"] if flag("lang_cht") else []) + (["eng"] if flag("lang_eng") else [])


def load():
    timeout = number("http_timeout", 10)
    secrets = {"assrt": {"token": text("assrt_token")},
               "opensubtitles": {"version": VERSION,
                                 "username": text("opensubtitles_username"),
                                 "password": text("opensubtitles_password")}}
    return Config(
        enabled=[n for n in provider_order() if flag(f"{n}_enabled")],
        providers={n: {"timeout": timeout, **secrets.get(n, {})} for n in PROVIDERS},
        prefs={"langs": languages(), "bilingual_only": flag("bilingual_only"),
               "origins": [x for x in ORIGINS if flag(f"origin_{x}")],
               "formats": [x for x in FORMATS if flag(f"format_{x}")]},
        search_time=number("search_time", 25), proxy=proxy())


def cache():
    return Cache(os.path.join(PROFILE, "cache.db"), log=log)
