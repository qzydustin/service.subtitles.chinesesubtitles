# -*- coding: utf-8 -*-
"""Phone-assisted download over real sockets on 127.0.0.1."""
import importlib
import json
import re
import socket
import sys
import threading
import time
import types
from contextlib import contextmanager
from urllib.parse import quote

import pytest

from core import handoff
from core.models import CANCELLED, OK, TIMEOUT

PAGE = "https://subhd.example/a/1?x=1&y=2"


@contextmanager
def running(**kwargs):
    session = handoff.HandoffSession("127.0.0.1", "绝命毒师 <b>", ["S04E13", "Face \"Off\".ass"],
                                     PAGE, allow_loopback=True, **kwargs)
    session.start()
    try:
        yield session
    finally:
        session.cancel()


def address(session):
    host, port = session.authority.split(":")
    return host, int(port)


def exchange(session, data):
    """Send raw bytes, half-close, and read the whole reply: (status, headers, body)."""
    with socket.create_connection(address(session), 5) as s:
        s.sendall(data)
        s.shutdown(socket.SHUT_WR)
        return parse(read_all(s))


def read_all(s):
    reply = b""
    while True:
        chunk = s.recv(65536)
        if not chunk:
            return reply
        reply += chunk


def parse(reply):
    head, _, body = reply.partition(b"\r\n\r\n")
    return int(head.split()[1]), head.decode("latin-1"), body.decode("utf-8")


def request(session, method="GET", path=None, body=b"", **headers):
    fields = {"Host": session.authority}
    if method == "POST":
        fields.update({"Origin": f"http://{session.authority}", "Content-Length": len(body),
                       "X-File-Name": "a.srt"})
    fields.update({k.replace("_", "-"): v for k, v in headers.items()})
    lines = [f"{method} {path or '/' + session.token} HTTP/1.1"]
    lines += [f"{k}: {v}" for k, v in fields.items() if v is not None]
    return "\r\n".join(lines).encode() + b"\r\n\r\n" + body


def upload(session, body=b"subtitle", **headers):
    return exchange(session, request(session, "POST", body=body, **headers))


@contextmanager
def caller(session, *answers):
    """Answers each received file in turn; yields the list of files."""
    files = []

    def run():
        for reason in answers:
            files.append(session.wait(5))
            session.answer(reason)

    thread = threading.Thread(target=run)
    thread.start()
    yield files
    thread.join(5)
    assert not thread.is_alive()


def refused(session):
    try:
        socket.create_connection(address(session), 2).close()
    except ConnectionRefusedError:
        return True
    return False


def until(condition, seconds=3):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


def test_page():
    with running() as session:
        status, head, body = exchange(session, request(session))
    assert status == 200
    nonce = re.search(r"script-src 'nonce-([^']+)'", head).group(1)
    assert body.count(f'nonce="{nonce}"') == 2 and "default-src 'none'" in head
    assert "Python" not in head
    assert "绝命毒师 &lt;b&gt;" in body and "Face &quot;Off&quot;.ass" in body
    assert 'href="https://subhd.example/a/1?x=1&amp;y=2"' in body and "noreferrer" in body
    assert session.token not in body


def test_page_for_a_file_of_ones_own():
    session = handoff.HandoffSession("127.0.0.1", "片", [], allow_loopback=True)
    page = handoff._page(session, "n", handoff._TEXTS["zh"])
    assert 'class="own"' in page and 'id="confirm" checked' in page


def test_page_speaks_the_phones_language():
    with running() as session:
        pages = [exchange(session, request(session, Accept_Language=wanted))[2]
                 for wanted in ("zh-CN,zh;q=0.9,en;q=0.8", "en-US,en;q=0.9")]
    assert 'lang="zh-CN"' in pages[0] and "发送到 Kodi" in pages[0]
    assert 'lang="en"' in pages[1] and "Send to Kodi" in pages[1]
    assert not re.search("发送|选择", pages[1])


def test_success_and_single_use():
    with running() as session:
        with caller(session, "") as files:
            status, _, body = upload(session, b"\x00\xffdata", X_File_Name=quote("字幕 1.zip"))
        assert (status, json.loads(body)) == (200, {"message": ""})
        assert (files[0].filename, files[0].data) == ("字幕 1.zip", b"\x00\xffdata")
        assert not session.active
        assert until(lambda: refused(session))


def test_rejected_then_accepted():
    with running() as session:
        with caller(session, "没有字幕", "") as files:
            status, _, body = upload(session, b"one")
            assert (status, json.loads(body)["message"]) == (422, "没有字幕")
            assert upload(session, b"two")[0] == 200
        assert [f.data for f in files] == [b"one", b"two"]


def test_one_upload_at_a_time():
    with running() as session:
        first = []
        thread = threading.Thread(target=lambda: first.append(upload(session, b"one")))
        thread.start()
        assert session.wait(5).data == b"one" and session.receiving
        assert upload(session, b"two")[0] == 409
        session.answer("")
        thread.join(5)
        assert first[0][0] == 200


def test_foreign_requests_get_a_bare_404():
    with running() as session:
        port = address(session)[1]
        replies = [
            exchange(session, request(session, path="/")),
            exchange(session, request(session, path="/" + "A" * 43)),
            exchange(session, request(session, path=f"/{session.token}/../")),
            exchange(session, request(session, path=f"/{session.token}?a")),
            exchange(session, request(session, path="/é")),
            exchange(session, request(session, Host=f"evil.example:{port}")),
            exchange(session, request(session, Host="127.0.0.1")),
            exchange(session, request(session, Host=None)),
            exchange(session, request(session, "OPTIONS")),
            exchange(session, request(session, "PUT")),
            upload(session, path="/" + "A" * 43),
            upload(session, Host=f"evil.example:{port}"),
            upload(session, Origin="https://evil.example"),
            upload(session, Origin="null"),
            upload(session, Origin=None),
        ]
        assert {(status, body) for status, _, body in replies} == {(404, "")}
        assert session.active and session.wait(0) is None


@pytest.mark.parametrize("length, status", [("11", 413), ("999999999999", 413), ("0", 400),
                                            ("-1", 400), ("1x", 400), ("²", 400), (None, 400)])
def test_bad_length(length, status):
    with running(max_bytes=10) as session:
        assert exchange(session, request(session, "POST", Content_Length=length))[0] == status
        assert session.wait(0) is None


def test_body_beyond_its_length_is_not_read():
    with running(max_bytes=10) as session:
        with caller(session, "") as files:
            assert upload(session, b"0123456789", Content_Length=4)
        assert files[0].data == b"0123"


def test_truncated_body_then_retry():
    with running() as session:
        assert upload(session, b"half", Content_Length=8)[0] == 400
        assert session.wait(0) is None
        with caller(session, ""):
            assert upload(session)[0] == 200


def test_slow_clients_do_not_block(monkeypatch):
    monkeypatch.setattr(handoff, "REQUEST_SECONDS", 0.6)
    monkeypatch.setattr(handoff, "UPLOAD_SECONDS", 0.6)
    with running() as session:
        dripping = socket.create_connection(address(session), 5)
        half = socket.create_connection(address(session), 5)
        half.sendall(request(session, "POST", Content_Length=100) + b"x")
        assert until(lambda: session.receiving)
        assert exchange(session, request(session))[0] == 200    # served meanwhile

        def drip():     # each byte resets the socket timeout, not the deadline
            try:
                dripping.sendall(b"G")
            except OSError:
                return True
            return False

        assert until(drip)
        assert until(lambda: not session.receiving)
        with caller(session, ""):
            assert upload(session)[0] == 200
        dripping.close()
        half.close()


@pytest.mark.parametrize("per_client, limit", [(99, handoff.MAX_CONNECTIONS),
                                               (handoff.MAX_PER_CLIENT, handoff.MAX_PER_CLIENT)])
def test_connection_limit(monkeypatch, per_client, limit):
    monkeypatch.setattr(handoff, "MAX_PER_CLIENT", per_client)
    with running() as session:
        idle = [socket.create_connection(address(session), 5)
                for _ in range(limit)]
        with socket.create_connection(address(session), 5) as extra:
            assert extra.recv(1) == b""
        for s in idle:
            s.close()
        assert until(lambda: not session._server._open)
        assert exchange(session, request(session))[0] == 200


def test_expiry():
    with running(ttl=0.5) as session:
        waiting = socket.create_connection(address(session), 5)
        assert until(lambda: not session.active)
        assert until(lambda: refused(session))
        assert waiting.recv(1) == b""
        waiting.close()


def test_cancel_closes_the_port_and_tells_the_phone():
    with running() as session:
        replies = []
        thread = threading.Thread(target=lambda: replies.append(upload(session)))
        thread.start()
        assert session.wait(5)
        session.cancel()
        assert refused(session)
        thread.join(5)
        assert replies[0][0] == 422


def test_nothing_is_logged(capfd):
    with running() as session:
        exchange(session, request(session))
        with socket.create_connection(address(session), 5) as s:
            s.sendall(b"\x00 garbage HTTP/x\r\n\r\n")
            assert read_all(s) == b""   # not HTTP: closed without a word
        s = socket.create_connection(address(session), 5)
        s.sendall(request(session, "POST", Content_Length=100))
        s.close()
        time.sleep(0.2)
    assert capfd.readouterr() == ("", "")


@pytest.mark.parametrize("raw, name", [
    ("../../etc/passwd", "passwd"), ("..%2F..%2Fa.srt", "a.srt"), ("C:\\x\\a.srt", "a.srt"),
    ("..", "subtitle"), ("", "subtitle"), ("a%00b%0D%0A.srt", "ab.srt"),
    ("a%E2%80%AEtrs.srt", "atrs.srt"), ("a.srt:evil", "a.srt_evil"), ("%FF.srt", "\ufffd.srt"),
    ("%ED%A0%80.zip", "\ufffd\ufffd\ufffd.zip")])
def test_hostile_names(raw, name):
    assert handoff.clean_name(raw) == name


def test_long_names():
    name = handoff.clean_name(quote("字" * 500 + ".ass"))
    assert name.endswith("字.ass") and len(name.encode()) <= handoff.MAX_NAME_BYTES
    assert len(handoff.clean_name("a." + "x" * 5000)) < 20


@pytest.mark.parametrize("host", ["0.0.0.0", "127.0.0.1", "8.8.8.8", "198.18.0.1", "169.254.1.1"])
def test_refused_hosts(host):
    with pytest.raises(ValueError):
        handoff.HandoffSession(host, "t", [], PAGE)


def test_refused_page():
    with pytest.raises(ValueError):
        handoff.HandoffSession("192.168.1.2", "t", [], "javascript:alert(1)")


def test_lan_address():
    address = handoff.lan_address()
    assert address is None or handoff.is_lan(address)


# ---- the dialog, with a stand-in for Kodi's modules ----

STRINGS = dict.fromkeys(("heading", "scan", "network", "waiting", "receiving", "checking",
                         "cancel"), "text") | {"remaining": "left {time}"}


@pytest.fixture
def kodi(monkeypatch):
    """The window under test, as `kodi.window`, once it is shown."""
    fake = types.SimpleNamespace(window=None, abort=False, closed=False)

    class Control:
        def __init__(self, *args, **kwargs):
            self.image = self.text = None

        def setImage(self, path, useCache=True):
            assert open(path, "rb").read(4) == b"\x89PNG" and not useCache

        def setText(self, text):
            self.text = text

        setLabel = setText

    class WindowDialog:
        def getWidth(self):
            return 1920

        def getHeight(self):
            return 1080

        def addControls(self, controls):
            pass

        def show(self):
            fake.window = self

        def close(self):
            fake.closed = True

    class Monitor:
        def waitForAbort(self, seconds):
            time.sleep(0.02)
            return fake.abort

    xbmc, xbmcgui = types.ModuleType("xbmc"), types.ModuleType("xbmcgui")
    xbmc.Monitor, xbmcgui.WindowDialog = Monitor, WindowDialog
    xbmcgui.ControlImage = xbmcgui.ControlLabel = xbmcgui.ControlTextBox = Control
    xbmcgui.ACTION_PREVIOUS_MENU, xbmcgui.ACTION_NAV_BACK = 10, 92
    monkeypatch.setitem(sys.modules, "xbmc", xbmc)
    monkeypatch.setitem(sys.modules, "xbmcgui", xbmcgui)
    monkeypatch.delitem(sys.modules, "kodi.handoff_dialog", raising=False)
    fake.dialog = importlib.import_module("kodi.handoff_dialog")
    yield fake
    sys.modules.pop("kodi.handoff_dialog", None)


@pytest.mark.parametrize("way, expected", [("file", OK), ("back", CANCELLED),
                                           ("shutdown", CANCELLED), ("expiry", TIMEOUT)])
def test_dialog_always_cleans_up(kodi, tmp_path, way, expected):
    session = handoff.HandoffSession("127.0.0.1", "t", ["s"], PAGE, allow_loopback=True,
                                     ttl=0.5 if way == "expiry" else 30)
    statuses = []

    def person():
        assert until(lambda: kodi.window)
        if way == "file":
            statuses.append(upload(session, b"bad")[0])
            statuses.append(upload(session, b"good")[0])
        elif way == "back":
            kodi.window.onAction(types.SimpleNamespace(getId=lambda: 92))
        elif way == "shutdown":
            kodi.abort = True

    thread = threading.Thread(target=person)
    thread.start()
    outcome = kodi.dialog.receive(session, lambda f: "" if f.data == b"good" else "no", STRINGS,
                                  str(tmp_path))
    thread.join(5)
    assert outcome == expected
    assert statuses == ([422, 200] if way == "file" else [])
    assert kodi.closed and refused(session) and not list(tmp_path.iterdir())
