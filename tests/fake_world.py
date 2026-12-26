# -*- coding: utf-8 -*-
"""Everything around the add-on for test_journeys: the four sites, which answer in the
place of requests.Session, and a Kodi with a player, a user and a file system. Between
the two the add-on's own code runs unchanged."""
import collections
import io
import json
import os
import re
import shutil
import threading
import time
import types
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field

import requests
import xbmc
import xbmcgui
import xbmcplugin
import xbmcvfs

from core.handoff import HandoffSession
from core.providers.subhd import SubHD
from core.providers.zimuku import Zimuku
from kodi import actions, common, config, media, plugin

RESOURCES = os.path.join(os.path.dirname(__file__), "..", "resources")
HOSTS = {"zimuku.org": "zimuku", "subhd.tv": "subhd", "api.assrt.net": "assrt",
         "api.opensubtitles.com": "opensubtitles"}
CHALLENGE = '<script>stringToHex(1)</script><img class="verifyimg" src="data:image/png;base64,AA">'


# ---- files ----

def srt(text="你好", minutes=47):
    """A subtitle whose cues reach to the end of a video of that length."""
    return "".join(f"{n}\n{n // 60:02d}:{n % 60:02d}:00,000 --> {n // 60:02d}:{n % 60:02d}:01,000\n"
                   f"{text}\n\n" for n in range(minutes) for _ in "ab").encode()


def zipped(files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return data.getvalue()


def rar(files):
    """Bytes with the signature of a rar, which only the fake Kodi can read."""
    return b"Rar!\x1a\x07\x01\x00" + json.dumps(
        {name: content.decode() for name, content in files.items()}).encode()


# ---- the sites ----

@dataclass
class Sub:
    """A row of a work's page; `episode` is a number, "pack" or None."""
    id: str
    title: str
    episode: object = None
    data: bytes = srt()
    filename: str = "a.srt"


@dataclass
class Work:
    """A film or a season as Zimuku and SubHD list it."""
    id: str
    title: str
    year: int
    series: bool = False
    subs: list = field(default_factory=list)
    on: tuple = ("zimuku", "subhd")


class Web:
    def __init__(self):
        self.works, self.assrt_rows, self.os_rows = [], [], []
        self.files = {}         # url -> bytes
        self.down = set()       # sites that do not answer
        self.slow = {}          # site -> seconds until it answers
        self.challenge = False  # Zimuku asks for digits that nobody can read before a download
        self.log = []           # the site of every request
        self.on_request = lambda: None

    def request(self, session, method, url, headers=None, **kwargs):
        """Takes the place of requests.Session.request."""
        parts = urllib.parse.urlsplit(url)
        site = HOSTS.get(parts.hostname, parts.hostname)
        self.log.append(site)
        self.on_request()
        time.sleep(self.slow.get(site, 0))
        if site in self.down:
            raise requests.ConnectTimeout
        path, query = urllib.parse.unquote(parts.path), dict(urllib.parse.parse_qsl(parts.query))
        found = self.files.get(url) or getattr(self, site)(path, query)
        body = found if isinstance(found, bytes) else (
            found if isinstance(found, str) else json.dumps(found or {})).encode()
        return Reply(200 if found else 404, body)

    def _found(self, site, words):
        return [w for w in self.works if site in w.on and all(
            word in f"{w.title} ({w.year})".casefold() for word in words.casefold().split())]

    def _work(self, site, path):
        return next((w for w in self.works if site in w.on and w.id in path), None)

    def zimuku(self, path, query):
        if path == "/search":
            found = self._found("zimuku", query["q"])
            return '<input name="q">' + "".join(
                f'<div class="item"><div class="title"><p class="tt"><a href="/subs/{w.id}.html">'
                f'{w.title} ({w.year})</a></p></div></div>' for w in found)
        kind, name = path.strip("/").split("/")[:2]
        name = name.split(".")[0]
        if kind == "subs":
            work = self._work("zimuku", path)
            return f'<h1>{work.title} ({work.year}) 字幕下载</h1><div class="subs box"><table><tbody>' \
                + "".join(f'<tr><td><a href="/detail/{s.id}.html">{s.title}</a></td>'
                          '<td class="lang"><img alt="简体中文"></td></tr>' for s in work.subs) \
                + (f'</tbody></table></div><a href="https://movie.douban.com/subject/{work.id}/">')
        if kind == "detail":
            return f'<li class="dlsub"><a href="/dld/{name}.html"></a></li>'
        if kind == "dld":
            return CHALLENGE if self.challenge else f'<a rel="nofollow" href="/download/{name}">'
        return next(s.data for w in self.works for s in w.subs if s.id == name)

    def subhd(self, path, query):
        if path.startswith("/search/"):
            return "的搜索结果" + "".join(
                f'<div class="mb-4"><a href="/d/{w.id}"><img alt="{w.title}"></a></div>'
                for w in self._found("subhd", path[len("/search/"):]))
        work = self._work("subhd", path)

        def header(episode):
            text = "合集" if episode == "pack" else f"第 {episode} 集"
            return f'<div class="bg-light">{text}</div>' if work.series else ""

        return work and (
            f'<h1>{work.title} ({work.year})</h1><div><span>{"电视" if work.series else "电影"}</span>'
            '</div><div class="bg-white shadow-sm rounded-3 mb-5">' + "".join(
                header(s.episode) + f'<div><a class="link-dark" href="/a/{s.id}">{s.title}</a>'
                '<span class="fw-bold">简体</span></div>' for s in work.subs) + "</div>")

    def assrt(self, path, query):
        rows = [row for row in self.assrt_rows if str(row["id"]) == query.get("id") or all(
            word in row["videoname"].casefold().replace(".", " ")
            for word in query.get("q", "-").casefold().split())]
        return {"status": 0, "sub": {"subs": rows}}

    def assrt_row(self, number, name):
        url = f"http://file.assrt.net/{number}"
        self.files[url] = srt(name)
        self.assrt_rows.append({"id": number, "native_name": "", "videoname": name, "url": url,
                                "filename": "a.srt", "lang": {"langlist": {"langchs": True}}})

    def opensubtitles(self, path, query):
        if path.endswith("/download"):
            return {"link": "https://dl.opensubtitles.com/a.srt"}
        return {"data": [row for row in self.os_rows if all(
            str(row["attributes"]["feature_details"].get(key)) == query[key] for key in query
            if key.endswith(("_id", "_number", "year"))) and query.get("query", "") in
            row["attributes"]["release"].casefold().replace(".", " ")]}

    def os_row(self, number, name, **details):
        self.files["https://dl.opensubtitles.com/a.srt"] = srt("opensubtitles")
        self.os_rows.append({"attributes": {
            "language": "zh-CN", "release": name, "files": [{"file_id": number}],
            "feature_details": details}})


class Reply:
    """What the add-on's HttpClient uses of a requests.Response."""

    def __init__(self, status, body):
        self.status_code, self.headers = status, requests.structures.CaseInsensitiveDict()
        data = io.BytesIO(body)
        self.raw = types.SimpleNamespace(read1=lambda size, decode_content: data.read(size))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


# ---- Kodi ----

class Row(xbmcgui.ListItem):
    def __init__(self, label="", label2="", **kwargs):
        self.label2 = label2

    def setArt(self, art):
        pass

    def setProperty(self, key, value):
        pass


class File(io.BytesIO):
    """A file of the disk, or one in a fake rar."""

    def __init__(self, path):
        if path.startswith("rar://"):
            archive, _, name = path[len("rar://"):].partition("/")
            super().__init__(packed(archive)[name].encode())
        else:
            with open(path, "rb") as f:
                super().__init__(f.read())

    def size(self):
        return len(self.getvalue())

    def readBytes(self, size):
        return bytearray(self.read(size))


def packed(quoted):
    with open(urllib.parse.unquote_plus(quoted), "rb") as f:
        return json.loads(f.read()[8:])


def listdir(path):
    if path.startswith("rar://"):
        return [], list(packed(path[len("rar://"):].rstrip("/")))
    return [], sorted(os.listdir(path)) if os.path.isdir(path) else []


class World:
    """One Kodi with the add-on. What the user sees is in `seen`; `answers` are
    given to the dialogs in turn: a part of the row to pick or None for Back, yes
    or no, or the text to type. A dialog without an answer is an error."""

    def __init__(self, monkeypatch, tmp_path):
        self.web, self.root = Web(), tmp_path
        self.seen, self.answers, self.rows = [], [], []
        self.path, self.tag, self.show, self.minutes = "", {}, {}, 47
        self.kodi_settings = {}
        self.window = True              # the subtitle window is open
        self.uploads, self.phone = [], []    # what the phone sends, and is answered
        self.logs = []
        self._install(monkeypatch)

    # ---- what a user does ----

    def play(self, path, minutes=47, show=None, **tag):
        """Start a file, with what Kodi's library knows of it."""
        path = self.root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        self.path, self.tag, self.show, self.minutes = str(path), tag, show or {}, minutes

    def search(self, text=None, answers=()):
        """The sites' rows, without the last one for an upload; Counter of the requests in `requests`."""
        self.rows = self._run(answers, {"action": "search"} if text is None else
                              {"action": "manualsearch", "searchstring": text})
        self.upload = [url for url, _ in self.rows if "action=upload" in url]
        assert not self.upload or self.rows[-1][0] in self.upload
        return [row.label2 for url, row in self.rows if url not in self.upload]

    def download(self, label, answers=()):
        """The content of the file that Kodi is given for a row, None without one."""
        url = next(url for url, row in self.rows if label in row.label2)
        loaded = self._run(answers, dict(urllib.parse.parse_qsl(url.split("?", 1)[1])))
        self.loaded = loaded[0][0] if loaded else None
        if loaded:
            with open(self.loaded, encoding="utf-8") as f:
                return f.read()

    def _run(self, answers, params):
        """Call the add-on as Kodi does."""
        self.listed, self.seen, self.answers, self.web.log = [], [], list(answers), []
        self.monkeypatch.setattr("sys.argv", ["plugin://x/", "7",
                                              "?" + urllib.parse.urlencode(params)])
        plugin.run()
        assert not self.answers, "a dialog did not come"
        self.requests = collections.Counter(self.web.log)
        return self.listed

    # ---- dialogs ----

    def _answer(self, *shown):
        self.seen.append(shown)
        assert self.answers, f"nobody expected {shown}"
        return self.answers.pop(0)

    def select(self, title, options):
        answer = self._answer(title, *options)
        return -1 if answer is None else next(
            n for n, option in enumerate(options) if answer in option)

    # ---- the phone ----

    def _use_phone(self, url):
        page = urllib.request.urlopen(url)
        assert page.status == 200
        for name, data in self.uploads:
            request = urllib.request.Request(url, data, {
                "Origin": url.rsplit("/", 1)[0], "X-File-Name": urllib.parse.quote(name),
                "Content-Type": "application/octet-stream"})
            try:
                self.phone.append(urllib.request.urlopen(request).status)
            except urllib.error.HTTPError as e:
                self.phone.append(e.code)

    # ---- putting it in place ----

    def _install(self, monkeypatch):
        world, self.monkeypatch = self, monkeypatch
        root = ET.parse(os.path.join(RESOURCES, "settings.xml"))
        self.settings = {s.get("id"): s.findtext("default") or "" for s in root.iter("setting")}
        self.settings["assrt_token"] = "TOKEN"
        with open(os.path.join(RESOURCES, "language", "resource.language.zh_CN", "strings.po"),
                  encoding="utf-8") as f:
            strings = {int(number): text.replace('\\"', '"') for number, text in re.findall(
                r'msgctxt "#(\d+)"\nmsgid ".*"\nmsgstr "(.*)"', f.read())}
        addon = types.SimpleNamespace(getSetting=lambda key: self.settings.get(key, ""),
                                      setSetting=self.settings.__setitem__)
        profile = str(self.root / "profile")
        for module in (common, config, media, plugin, actions):
            for name, value in (("ADDON", addon), ("L", strings.__getitem__), ("PROFILE", profile),
                                ("TEMP", os.path.join(profile, "temp"))):
                if hasattr(module, name):
                    monkeypatch.setattr(module, name, value)

        class Player:
            def getPlayingFile(self):
                return world.path

            def getTotalTime(self):
                return world.minutes * 60.0

            def getVideoInfoTag(self):
                tag = {"Title": "", "TVShowTitle": "", "OriginalTitle": "", "Year": 0,
                       "Season": -1, "Episode": -1, **world.tag}
                return types.SimpleNamespace(
                    getUniqueID=lambda key: tag.get(key, ""),
                    **{"get" + key: lambda value=value: value for key, value in tag.items()})

        class Dialog:
            def select(self, title, options):
                return world.select(title, options)

            def yesno(self, heading, message):
                return world._answer(message)

            def input(self, heading, default="", **kwargs):
                return world._answer(heading)

            def notification(self, heading, text, *args):
                world.seen.append(text)

        class Session(HandoffSession):
            def __init__(self, *args):
                super().__init__(*args, allow_loopback=True)

            def start(self):
                super().start()
                threading.Thread(target=world._use_phone, args=(self.url,), daemon=True).start()

        def jsonrpc(request):
            key = json.loads(request)["params"].get("setting")
            return json.dumps({"result": {"tvshowdetails": world.show,
                                          "value": world.kodi_settings.get(key, 0)}})

        def add(handle, url, listitem, isFolder):
            world.listed.append((url, listitem))

        def copy(source, target):
            shutil.copyfile(source, target)
            return True

        for owner, fakes in (
                (xbmc, {"Player": Player, "executeJSONRPC": jsonrpc,
                        "getCondVisibility": lambda condition: world.window,
                        "getInfoLabel": lambda label: "1" if world.show else "",
                        "log": lambda message, level=0: world.logs.append(message)}),
                (xbmc.Monitor, {"abortRequested": lambda monitor: False,
                                "waitForAbort": lambda monitor, seconds: time.sleep(0.01)}),
                (xbmcgui, {"Dialog": Dialog, "ListItem": Row}),
                (xbmcplugin, {"addDirectoryItem": add, "endOfDirectory": lambda handle: None}),
                (xbmcvfs, {"listdir": listdir, "File": File, "copy": copy,
                           "exists": os.path.exists, "translatePath": lambda path: profile}),
                (plugin, {"HandoffSession": Session, "lan_address": lambda: "127.0.0.1"}),
                (Zimuku, {"http_interval": 0}), (SubHD, {"http_interval": 0}),
                (requests.Session, {"request": lambda session, *args, **kwargs:
                                    world.web.request(session, *args, **kwargs)})):
            for name, fake in fakes.items():
                monkeypatch.setattr(owner, name, fake)
