# -*- coding: utf-8 -*-
"""Subtitles from a phone: a person hands Kodi a file over the local network,
one fetched from a site's own page or one they have.

A HandoffSession is a small HTTP server for one file. It listens on one LAN
address, answers only under a random path, and ends with the first accepted
file, on cancel or at its expiry.
"""
import html
import ipaddress
import json
import os
import queue
import re
import secrets
import socket
import socketserver
import threading
import time
import unicodedata
import urllib.parse
from http.server import BaseHTTPRequestHandler
from string import Template

from .http import MAX_FILE_BYTES
from .models import DownloadedFile

MAX_CONNECTIONS = 8
MAX_PER_CLIENT = 4  # so that one device cannot keep the phone out
IDLE_SECONDS = 10       # silence allowed within a request
REQUEST_SECONDS = 10    # for a whole request without a file
UPLOAD_SECONDS = 120    # for a whole file
MAX_NAME_BYTES = 200

# Not ipaddress.is_private: that includes 0.0.0.0 and 198.18.0.0/15, which proxy
# apps give to their tunnel interface.
_LAN = [ipaddress.ip_network(n) for n in ("192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12")]


def is_lan(address):
    return any(ipaddress.ip_address(address) in network for network in _LAN)


def lan_address():
    """This machine's private IPv4 address, or None.

    Connecting a UDP socket sends nothing, it only makes the system pick a
    route. The first target follows the default route; the others help when
    that one leads into a VPN.
    """
    for target in ("192.0.2.1", "192.168.0.1", "10.0.0.1", "172.16.0.1"):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            try:
                probe.connect((target, 9))
            except OSError:     # no route
                continue
            address = probe.getsockname()[0]
        if is_lan(address):
            return address
    return None


def clean_name(raw):
    """A plain file name from the phone's hint: no folders, no control or
    direction characters, nothing a file system refuses, bounded length."""
    name = urllib.parse.unquote(raw).replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(c for c in name if unicodedata.category(c)[0] != "C")
    stem, ext = os.path.splitext(re.sub(r'[<>:"|?*]', "_", name).strip(" ."))
    ext = ext[:10]
    room = MAX_NAME_BYTES - len(ext.encode("utf-8"))
    return (stem.encode("utf-8")[:room].decode("utf-8", "ignore") or "subtitle") + ext


class HandoffSession:
    """One task's upload page. The caller polls and must cancel() in the end:

        session.start()
        while session.active:
            file = session.wait(0.5)
            if file:
                session.answer("" if usable(file) else "why not")
    """

    def __init__(self, host, title, details, page_url="", ttl=600, max_bytes=MAX_FILE_BYTES,
                 allow_loopback=False):
        """title is the work; details are lines such as season/episode and the
        subtitle's name. page_url is where to fetch the file, "" for a file
        the person has. allow_loopback is for tests."""
        if not is_lan(host) and not (allow_loopback and host == "127.0.0.1"):
            raise ValueError("not a LAN address")
        if page_url and urllib.parse.urlsplit(page_url).scheme not in ("http", "https"):
            raise ValueError("not a web page")
        self.host, self.title, self.details, self.page_url = host, title, details, page_url
        self.ttl, self.max_bytes = ttl, max_bytes
        self.token = secrets.token_urlsafe(32)
        self.closed = threading.Event()
        self.uploading = threading.Lock()   # held from an upload's start to its reply
        self._files = queue.SimpleQueue()
        self._verdicts = queue.SimpleQueue()
        self._replied = threading.Event()
        self._thread = None

    # ---- the caller's side ----

    def start(self):
        """Open the port. OSError when the system refuses."""
        self._deadline = time.monotonic() + self.ttl
        self._server = _Server((self.host, 0), _Handler)
        self._server.session = self
        self.authority = f"{self.host}:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._serve, name="handoff", daemon=True)
        self._thread.start()

    @property
    def url(self):
        return f"http://{self.authority}/{self.token}"

    @property
    def active(self):
        return not self.closed.is_set() and self.remaining() > 0

    @property
    def receiving(self):
        return self.uploading.locked()

    def remaining(self):
        """Seconds until expiry."""
        return max(0, self._deadline - time.monotonic())

    def wait(self, timeout):
        """The next DownloadedFile, or None. Each one needs an answer()."""
        try:
            return self._files.get(timeout=timeout)
        except queue.Empty:
            return None

    def answer(self, reason=""):
        """Tell the phone that the file is accepted, which ends the session,
        or why not; then it may send another one."""
        if not reason:
            self.closed.set()
        self._verdicts.put(reason)
        if not reason:
            self._replied.wait(2)   # the process may end right after this

    def cancel(self):
        """End the session, whatever its state; the port is closed on return."""
        self.closed.set()
        self._verdicts.put("ended")
        if self._thread:
            self._thread.join(3)

    # ---- the server's side ----

    def _serve(self):
        try:
            while self.active:
                self._server.handle_request()
                self._server.drop_late()
        finally:
            self.closed.set()
            self._server.server_close()
            self._server.drop_late(everything=True)

    def judge(self, file):
        """Hand a received file to the caller; its verdict, "" for accepted."""
        self._files.put(file)
        return self._verdicts.get()

    def replied(self):
        self._replied.set()


class _Server(socketserver.ThreadingTCPServer):
    """Bounded connections, each with a deadline that dripping bytes cannot extend."""
    daemon_threads = True
    timeout = 0.25      # of handle_request, so also how often drop_late runs

    def __init__(self, *args):
        self._open = {}     # connection -> (client address, deadline)
        self._lock = threading.Lock()
        super().__init__(*args)

    def process_request(self, request, client_address):
        with self._lock:
            same = sum(host == client_address[0] for host, _ in self._open.values())
            full = len(self._open) >= MAX_CONNECTIONS or same >= MAX_PER_CLIENT
            if not full:
                self._open[request] = client_address[0], time.monotonic() + REQUEST_SECONDS
        if full:
            self.shutdown_request(request)
        else:
            super().process_request(request, client_address)

    def shutdown_request(self, request):
        self.release(request)
        super().shutdown_request(request)

    def release(self, request):
        """No deadline any more, and not cut off when the session ends."""
        with self._lock:
            self._open.pop(request, None)

    def allow(self, request, seconds):
        with self._lock:
            self._open[request] = self._open[request][0], time.monotonic() + seconds

    def drop_late(self, everything=False):
        with self._lock:
            late = [r for r, (_, deadline) in self._open.items()
                    if everything or deadline < time.monotonic()]
        for request in late:
            try:
                request.shutdown(socket.SHUT_RDWR)  # wakes its thread, which closes it
            except OSError:
                pass

    def handle_error(self, request, client_address):
        """A dropped connection is no news, and a traceback would go to Kodi's log."""


class _Handler(BaseHTTPRequestHandler):
    timeout = IDLE_SECONDS

    def log_message(self, *args):
        """Nothing: request lines hold the token."""

    def send_error(self, *args, **kwargs):
        self._reply(404)

    def do_GET(self):
        if not self._authorised():
            return self._reply(404)
        nonce = secrets.token_urlsafe(16)
        self._reply(200, _page(self.server.session, nonce, self._texts()), "text/html", {
            "Content-Security-Policy":
                f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
                "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
            # not no-referrer: that may turn the upload's Origin into "null"
            "Referrer-Policy": "same-origin"})

    def do_POST(self):
        session = self.server.session
        if (not self._authorised()
                or self.headers.get_all("Origin") != [f"http://{session.authority}"]):
            return self._reply(404)
        length = self.headers.get("Content-Length", "")
        if not re.fullmatch(r"[0-9]{1,12}", length) or int(length) == 0:
            return self._answer(400, "empty")
        if int(length) > session.max_bytes:
            return self._answer(413, "large")
        if not session.uploading.acquire(blocking=False):
            return self._answer(409, "busy")
        try:
            self._receive(session, int(length))
        finally:
            session.uploading.release()

    def _receive(self, session, length):
        self.server.allow(self.connection, UPLOAD_SECONDS)
        data = self.rfile.read(length)
        if len(data) < length:
            return self._answer(400, "cut")
        self.server.release(self.connection)    # it still gets the verdict
        reason = session.judge(DownloadedFile(clean_name(self.headers.get("X-File-Name", "")),
                                              data))
        if reason:
            return self._answer(422, reason)
        try:
            self._answer(200, "")
        finally:
            session.replied()

    def _authorised(self):
        """Right path, and addressed by our own address: a foreign name in
        Host means that a web page rebound its DNS name to us."""
        session = self.server.session
        return (not session.closed.is_set()
                and self.headers.get_all("Host") == [session.authority]
                and secrets.compare_digest(self.path.encode("latin-1"),
                                           f"/{session.token}".encode("latin-1")))

    def _texts(self):
        """The page's texts in the phone's language."""
        return _TEXTS["zh" if "zh" in self.headers.get("Accept-Language", "zh").lower() else "en"]

    def _answer(self, status, message):
        """message: a key of _TEXTS, or what the caller of the session said."""
        self._reply(status, json.dumps({"message": self._texts().get(message, message)}),
                    "application/json")

    def _reply(self, status, body="", kind="text/plain", headers=()):
        """send_response_only: no Server header that names the Python version."""
        body = body.encode("utf-8", "replace")
        self.send_response_only(status)
        for name, value in {"Content-Type": f"{kind}; charset=utf-8",
                            "Content-Length": len(body), "Cache-Control": "no-store",
                            "X-Content-Type-Options": "nosniff", "Connection": "close",
                            **dict(headers)}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)


def _page(session, nonce, texts):
    scripted = ("empty", "large", "sending", "checking", "over", "lost")
    return _PAGE.substitute(
        {key: html.escape(text) for key, text in texts.items()},
        nonce=nonce, max_bytes=session.max_bytes, title=html.escape(session.title),
        details="".join(f"<p>{html.escape(line)}</p>" for line in session.details),
        page_url=html.escape(session.page_url),
        kind="fetch" if session.page_url else "own", checked="" if session.page_url else "checked",
        texts=json.dumps({key: texts[key] for key in scripted}))


_TEXTS = {
    "zh": {
        "lang": "zh-CN", "heading": "发送字幕到 Kodi",
        "get": "下载字幕", "get_hint": "在字幕页面完成验证并下载，无需解压。", "open": "打开字幕页面",
        "pick": "选择文件", "pick_hint": "返回本页，选择刚下载的文件。", "choose": "点击选择文件",
        "own_hint": "字幕文件或压缩包均可，无需解压。",
        "confirm": "文件来自上面的字幕页面", "send": "发送到 Kodi",
        "done": "发送成功", "done_hint": "Kodi 已收到字幕，可以关闭本页。",
        "network": "手机和 Kodi 需在同一局域网内。如遇问题，请改用手机自带的浏览器。",
        "sending": "正在发送…", "checking": "Kodi 正在检查文件…",
        "empty": "文件为空", "large": "文件过大", "busy": "正在接收另一个文件",
        "cut": "文件传输不完整，请重试", "ended": "Kodi 已结束本次传输",
        "over": "页面已失效，请在 Kodi 上重新开始", "lost": "连接中断，请检查网络，或在 Kodi 上重新开始"},
    "en": {
        "lang": "en", "heading": "Send a subtitle to Kodi",
        "get": "Download", "get_hint": "Pass the site's check and download. No need to unpack.",
        "open": "Open the subtitle page",
        "pick": "Choose the file", "pick_hint": "Come back here with the file you downloaded.",
        "choose": "Tap to choose a file",
        "own_hint": "A subtitle file or an archive. No need to unpack.",
        "confirm": "The file comes from the page above", "send": "Send to Kodi",
        "done": "Delivered", "done_hint": "Kodi has the subtitle. You can close this page.",
        "network": "Keep the phone on the same network as Kodi, and use its normal browser.",
        "sending": "Sending…", "checking": "Kodi is checking the file…",
        "empty": "The file is empty", "large": "The file is too large",
        "busy": "Another file is being received", "cut": "Upload incomplete, try again",
        "ended": "Session ended on the TV", "over": "Session over, start again in Kodi",
        "lost": "Connection lost. Check the network, or start again in Kodi."},
}

_PAGE = Template("""<!DOCTYPE html>
<html lang="$lang">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>$heading</title>
<style nonce="$nonce">
:root { --page: #f5f5f7; --card: #fff; --text: #1d1d1f; --soft: #6e6e73; --line: #d2d2d7;
        --main: #0b62c4; --tint: #e8f1fc; --good: #1b7a2f; --bad: #b3261e; }
@media (prefers-color-scheme: dark) {
  :root { --page: #000; --card: #1c1c1e; --text: #f5f5f7; --soft: #a1a1a6; --line: #48484a;
          --main: #6cb0ff; --tint: #14304f; --good: #5fd17a; --bad: #ff8a80; }
}
* { box-sizing: border-box; margin: 0; }
[hidden], .own .fetching, .fetch .owned { display: none !important; }
body { font: 16px/1.5 system-ui, sans-serif; color: var(--text); background: var(--page);
       max-width: 30rem; margin: 0 auto; padding: 24px 16px 32px; overflow-wrap: anywhere; }
header { padding: 0 4px 20px; }
header p, .hint, footer { color: var(--soft); font-size: 14px; }
h1 { font-size: 24px; line-height: 1.3; margin: 2px 0 4px; }
h2 { font-size: 17px; }
section { background: var(--card); border-radius: 16px; padding: 18px 16px 16px;
          margin-bottom: 12px; }
.hint { margin: 2px 0 14px; }
a.site, .file, button { display: block; width: 100%; padding: 13px 16px; border-radius: 12px;
       font: inherit; font-weight: 600; text-align: center; text-decoration: none; }
a.site { background: var(--tint); color: var(--main); }
.file { position: relative; border: 1.5px dashed var(--line); color: var(--main); }
.file.chosen { border-style: solid; border-color: var(--main); color: var(--text); }
.file input { position: absolute; top: 0; left: 0; width: 100%; height: 100%; opacity: 0; }
.file:focus-within, a:focus-visible, button:focus-visible { outline: 3px solid var(--main);
       outline-offset: 2px; }
.confirm { display: flex; align-items: center; gap: 10px; padding: 14px 2px 0; }
.confirm input { width: 20px; height: 20px; flex: none; accent-color: var(--main); }
button { border: 0; background: var(--main); color: var(--card); margin-top: 16px; }
button:disabled { background: var(--line); color: var(--soft); }
progress { display: block; width: 100%; height: 6px; margin-top: 16px; accent-color: var(--main); }
#result { font-weight: 600; text-align: center; }
#result.bad { color: var(--bad); }
#result:not(:empty) { padding: 12px 0 4px; }
#done { text-align: center; padding: 40px 16px; }
#done svg { width: 56px; height: 56px; color: var(--good); }
#done h2 { font-size: 22px; margin-top: 8px; }
footer { padding: 8px 4px 0; }
</style>
</head>
<body>
<header><p>$heading</p><h1>$title</h1>$details</header>
<main id="steps" class="$kind">
<section class="fetching"><h2>1. $get</h2><p class="hint">$get_hint</p>
<a class="site" href="$page_url" target="_blank" rel="noopener noreferrer">$open</a></section>
<section><h2><span class="fetching">2. </span>$pick</h2>
<p class="hint fetching">$pick_hint</p><p class="hint owned">$own_hint</p>
<label class="file" id="box"><span id="name">$choose</span><input type="file" id="file"></label>
<label class="confirm fetching"><input type="checkbox" id="confirm" $checked>$confirm</label>
<button id="send" disabled>$send</button>
<progress id="progress" max="1" value="0" hidden></progress>
<p id="result" role="status"></p></section>
</main>
<section id="done" role="status" hidden>
<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"
stroke-linejoin="round" aria-hidden="true">
<circle cx="12" cy="12" r="10"/><path d="M7.5 12.5l3 3 6-6.5"/></svg>
<h2>$done</h2><p class="hint">$done_hint</p></section>
<footer id="foot">$network</footer>
<script nonce="$nonce">
(function () {
  var texts = $texts;
  var get = function (id) { return document.getElementById(id); };
  var file = get('file'), confirmed = get('confirm'), send = get('send'), name = get('name');
  var progress = get('progress'), result = get('result'), busy = false, unset = name.textContent;
  function refresh() {
    send.disabled = busy || !confirmed.checked || !file.files.length;
    name.textContent = file.files.length ? file.files[0].name : unset;
    get('box').className = file.files.length ? 'file chosen' : 'file';
  }
  function show(text, kind) { result.textContent = text; result.className = kind; }
  function finish(text) { busy = false; progress.hidden = true; refresh(); show(text, 'bad'); }
  file.addEventListener('change', function () { show('', ''); refresh(); });
  confirmed.addEventListener('change', refresh);
  send.addEventListener('click', function () {
    var chosen = file.files[0];
    if (!chosen.size) { show(texts.empty, 'bad'); return; }
    if (chosen.size > $max_bytes) { show(texts.large, 'bad'); return; }
    var request = new XMLHttpRequest();
    request.open('POST', location.pathname);
    request.setRequestHeader('X-File-Name', encodeURIComponent(chosen.name));
    request.setRequestHeader('Content-Type', 'application/octet-stream');
    request.upload.addEventListener('progress', function (e) {
      if (e.lengthComputable) { progress.value = e.loaded / e.total; }
    });
    request.upload.addEventListener('load', function () { show(texts.checking, ''); });
    request.addEventListener('load', function () {
      if (request.status === 200) {
        get('steps').hidden = get('foot').hidden = true;
        get('done').hidden = false;
        return;
      }
      var message = '';
      try { message = JSON.parse(request.responseText).message; } catch (e) { }
      finish(message || texts.over);
    });
    request.addEventListener('error', function () { finish(texts.lost); });
    busy = true; refresh(); progress.value = 0; progress.hidden = false;
    show(texts.sending, '');
    request.send(chosen);
  });
  refresh();
}());
</script>
</body>
</html>
""")
