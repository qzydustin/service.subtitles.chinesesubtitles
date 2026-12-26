# -*- coding: utf-8 -*-
"""Add-on settings: the core's Config and the one-time v2 reset."""
import os

from core.cache import Cache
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


def provider_order():
    """Every provider, the one that the user prefers first."""
    first = text("first_provider")
    return sorted(PROVIDERS, key=lambda name: name != first)


def languages():
    """Allowed subtitle languages, best first. Cantonese goes with traditional."""
    return (["chs"] if flag("lang_chs") else []) \
        + (["cht", "yue"] if flag("lang_cht") else []) + (["eng"] if flag("lang_eng") else [])


def load():
    providers = {"assrt": {"token": text("assrt_token")},
                 "opensubtitles": {"version": VERSION,
                                   "username": text("opensubtitles_username"),
                                   "password": text("opensubtitles_password")}}
    return Config(
        enabled=[n for n in provider_order() if flag(f"{n}_enabled")], providers=providers,
        prefs={"langs": languages(), "bilingual_only": flag("bilingual_only"),
               "human_only": not flag("show_ai")},
        proxy=text("proxy_url"))


def cache():
    return Cache(os.path.join(PROFILE, "cache.db"), log=log)
