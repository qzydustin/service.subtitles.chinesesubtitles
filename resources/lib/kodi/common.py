# -*- coding: utf-8 -*-
"""What the Kodi modules share: the add-on, its strings, the log, dialogs."""
import json
import os

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

ADDON = xbmcaddon.Addon()
ADDON_ID = ADDON.getAddonInfo("id")
NAME = ADDON.getAddonInfo("name")
PROFILE = xbmcvfs.translatePath(ADDON.getAddonInfo("profile"))
TEMP = os.path.join(PROFILE, "temp")
ICON = os.path.join(xbmcvfs.translatePath(ADDON.getAddonInfo("path")), "resources", "icon.png")

L = ADDON.getLocalizedString


def log(message, level=xbmc.LOGINFO):
    xbmc.log(f"{NAME} :: {message}", level=level)


def notify(text, milliseconds=4000):
    xbmcgui.Dialog().notification(NAME, text, ICON, milliseconds)


def choose(title, options):
    """Dialog picker; None when the user cancels."""
    index = xbmcgui.Dialog().select(title, options)
    return None if index < 0 else index


def status_text(status, reason=""):
    """A core status in the user's language. The reason is in English: it is for
    the health check, whose text goes into bug reports, and otherwise for the log."""
    text = L(STATUS_STRINGS[status])
    return f"{text} ({reason})" if reason else text


STATUS_STRINGS = {"ok": 30800, "no_results": 30801, "disabled": 30802, "not_configured": 30803,
                  "authentication_failed": 30804, "rate_limited": 30805, "network_error": 30806,
                  "timeout": 30807, "challenge_required": 30808, "parse_error": 30809,
                  "download_unavailable": 30810, "invalid_file": 30811, "cancelled": 30812}


def jsonrpc(method, params):
    """One JSON-RPC roundtrip; {} when anything fails."""
    try:
        reply = json.loads(xbmc.executeJSONRPC(json.dumps({
            "jsonrpc": "2.0", "id": 1, "method": method, "params": params})))
        return reply.get("result", {})
    except Exception as e:
        log(f"JSON-RPC {method} failed: {e}", xbmc.LOGWARNING)
        return {}


def kodi_setting(key):
    """One of Kodi's own settings, None when it cannot be read."""
    return jsonrpc("Settings.GetSettingValue", {"setting": key}).get("value")
