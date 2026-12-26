# -*- coding: utf-8 -*-
"""Phone-assisted download: a person fetches the file from the official page
on a phone and hands it to Kodi over the local network.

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

    def __init__(self, host, title, details, page_url, ttl=600, max_bytes=MAX_FILE_BYTES,
                 allow_loopback=False):
        """title is the work; details are lines such as season/episode and the
        subtitle's name. allow_loopback is for tests."""
        if not is_lan(host) and not (allow_loopback and host == "127.0.0.1"):
            raise ValueError("not a LAN address")
        if urllib.parse.urlsplit(page_url).scheme not in ("http", "https"):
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
        self._verdicts.put("电视端已结束本次会话 / Session ended on the TV")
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
        self._reply(200, _page(self.server.session, nonce), "text/html", {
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
            return self._answer(400, "文件是空的 / The file is empty")
        if int(length) > session.max_bytes:
            return self._answer(413, "文件太大 / The file is too large")
        if not session.uploading.acquire(blocking=False):
            return self._answer(409, "正在接收另一个文件 / Another file is being received")
        try:
            self._receive(session, int(length))
        finally:
            session.uploading.release()

    def _receive(self, session, length):
        self.server.allow(self.connection, UPLOAD_SECONDS)
        data = self.rfile.read(length)
        if len(data) < length:
            return self._answer(400, "文件没有传完，请重试 / Upload incomplete, try again")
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

    def _answer(self, status, message):
        self._reply(status, json.dumps({"message": message}), "application/json")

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


def _page(session, nonce):
    return _PAGE.substitute(
        nonce=nonce, max_bytes=session.max_bytes, title=html.escape(session.title),
        details="".join(f"<p>{html.escape(line)}</p>" for line in session.details),
        page_url=html.escape(session.page_url))


_PAGE = Template("""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>发送字幕到 Kodi</title>
<style nonce="$nonce">
body { font: 17px/1.5 system-ui, sans-serif; max-width: 34em; margin: 0 auto; padding: 16px;
       color: #222; background: #fff; overflow-wrap: anywhere; }
h1 { font-size: 22px; } h2 { font-size: 19px; margin: 0; }
section { background: #f1f3f5; border-radius: 10px; padding: 12px 14px; }
section p { margin: 4px 0 0; }
small { color: #666; display: block; }
li { margin: 14px 0; }
a.site, button { display: block; box-sizing: border-box; width: 100%; padding: 13px; border: 0;
       border-radius: 10px; background: #1565c0; color: #fff; font: inherit; text-align: center;
       text-decoration: none; }
button:disabled { background: #9aa5b1; }
input[type=file] { width: 100%; font: inherit; }
input[type=checkbox] { width: 20px; height: 20px; vertical-align: middle; }
progress { width: 100%; }
#result { font-weight: bold; } .good { color: #1b7a2f; } .bad { color: #b3261e; }
</style>
</head>
<body>
<h1>发送字幕到 Kodi<small>Send a subtitle to Kodi</small></h1>
<section><h2>$title</h2>$details</section>
<div id="steps">
<ol>
<li>打开字幕的官方页面，按网站要求完成验证，下载字幕文件或压缩包。
<small>Open the official page, pass its check and download the file.</small>
<a class="site" href="$page_url" target="_blank"
rel="noopener noreferrer">打开官方页面 / Open page</a></li>
<li>回到本页，选择刚下载的文件，不用解压。
<small>Come back here and choose the downloaded file, no need to unpack it.</small>
<input type="file" id="file"></li>
<li><label><input type="checkbox" id="confirm"> 我确认文件是从上面的官方页面下载的
<small>I confirm that the file comes from the page above.</small></label></li>
</ol>
<button id="send" disabled>发送到 Kodi / Send</button>
<progress id="progress" max="1" value="0" hidden></progress>
</div>
<p id="result" role="status"></p>
<small>手机和 Kodi 要在同一个局域网。请用手机自带的浏览器打开本页。
Keep the phone on the same network as Kodi and use its normal browser.</small>
<script nonce="$nonce">
(function () {
  var get = function (id) { return document.getElementById(id); };
  var file = get('file'), confirmed = get('confirm'), send = get('send');
  var progress = get('progress'), result = get('result'), busy = false;
  function refresh() { send.disabled = busy || !confirmed.checked || !file.files.length; }
  function show(text, kind) { result.textContent = text; result.className = kind; }
  function finish(text) { busy = false; progress.hidden = true; refresh(); show(text, 'bad'); }
  file.addEventListener('change', function () { show('', ''); refresh(); });
  confirmed.addEventListener('change', refresh);
  send.addEventListener('click', function () {
    var chosen = file.files[0];
    if (!chosen.size) { show('文件是空的 / The file is empty', 'bad'); return; }
    if (chosen.size > $max_bytes) { show('文件太大 / The file is too large', 'bad'); return; }
    var request = new XMLHttpRequest();
    request.open('POST', location.pathname);
    request.setRequestHeader('X-File-Name', encodeURIComponent(chosen.name));
    request.setRequestHeader('Content-Type', 'application/octet-stream');
    request.upload.addEventListener('progress', function (e) {
      if (e.lengthComputable) { progress.value = e.loaded / e.total; }
    });
    request.upload.addEventListener('load', function () {
      show('已发送，Kodi 正在检查… / Kodi is checking the file…', '');
    });
    request.addEventListener('load', function () {
      if (request.status === 200) {
        get('steps').hidden = true;
        show('完成，字幕已交给 Kodi，可以关闭本页。 / Done, you can close this page.', 'good');
        return;
      }
      var message = '';
      try { message = JSON.parse(request.responseText).message; } catch (e) { }
      finish(message || '会话已失效，请在 Kodi 上重新开始 / Session over, start again in Kodi');
    });
    request.addEventListener('error', function () {
      finish('连接中断：请检查网络，或在 Kodi 上重新开始 / Connection lost');
    });
    busy = true; refresh(); progress.value = 0; progress.hidden = false;
    show('正在发送… / Sending…', '');
    request.send(chosen);
  });
  refresh();
}());
</script>
</body>
</html>
""")
