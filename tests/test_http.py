# -*- coding: utf-8 -*-
"""The HTTP client against a local server that plays the proxy, so that
requests go to public names and nothing leaves the machine."""
import gzip
import socketserver
import threading
import time
from http.server import BaseHTTPRequestHandler

import pytest

from core import http
from core.http import NO_PROXY, Budget, HttpClient, check_url, redact
from core.models import (AUTH_FAILED, CANCELLED, NETWORK_ERROR, PARSE_ERROR, TIMEOUT,
                         ProviderError)

SITE = "http://site.example"


class Site(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        self.server.connections.add(self.client_address)
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.server.seen.append((self.command, self.path, dict(self.headers), body))
        reply = self.server.pages.get(self.path)
        if callable(reply):
            reply(self.wfile)
            self.close_connection = True
            return
        status, headers, content = reply or (404, {}, b"")
        self.send_response(status)
        for name, value in {**headers, "Content-Length": len(content)}.items():
            # raw UTF-8, as some sites send it
            self.send_header(name, str(value).encode().decode("latin-1"))
        self.end_headers()
        self.wfile.write(content)

    do_POST = do_GET

    def log_message(self, *args):
        pass


@pytest.fixture
def site():
    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = True
        block_on_close = False

    with Server(("127.0.0.1", 0), Site) as server:
        server.pages, server.seen, server.connections = {}, [], set()
        server.proxy = f"http://127.0.0.1:{server.server_address[1]}"
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield server
        server.shutdown()


def client(site, seconds=20, **kwargs):
    return HttpClient(Budget(seconds), proxy=site.proxy, **kwargs)


def failure(call):
    with pytest.raises(ProviderError) as e:
        call()
    return e.value


# ---- addresses ----

@pytest.mark.parametrize("url", [
    "http://127.0.0.1/", "http://127.1/", "http://2130706433/", "http://0x7f000001/",
    "http://0177.0.0.1/", "http://localhost/", "http://localhost./", "http://nas/",
    "http://nas.local/", "http://192.168.1.1/", "http://169.254.169.254/", "http://[::1]/",
    "http://[::ffff:127.0.0.1]/", "http:///x", "file:///etc/passwd", "ftp://site.example/"])
def test_local_addresses_are_refused(url):
    assert failure(lambda: check_url(url)).status == NETWORK_ERROR


@pytest.mark.parametrize("url", ["https://subhd.tv/a/1", "http://8.8.8.8/",
                                 "http://[2606:4700:4700::1111]/", "https://字幕.example/"])
def test_public_addresses_pass(url):
    check_url(url)


def test_redact_hides_everything_that_may_be_a_token():
    assert redact("https://u:p@h.example/download/TOKEN/x.srt?sign=S#f") == \
        "https://h.example/download/…"
    assert redact("https://h.example/search") == "https://h.example/search"
    assert redact("https://h.example/search?q=S") == "https://h.example/search/…"


# ---- proxy ----

def test_the_proxy_belongs_to_the_session(site, monkeypatch):
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")     # must lose, lower case included
    site.pages[SITE + "/a"] = (200, {}, b"through the proxy")
    assert client(site).get(SITE + "/a").text == "through the proxy"
    monkeypatch.setattr(http, "check_url", lambda url: None)
    site.pages["/direct"] = (200, {}, b"direct")
    assert HttpClient(Budget(5), proxy=NO_PROXY).get(site.proxy + "/direct").text == "direct"


def test_without_a_setting_kodis_proxy_is_used(site, monkeypatch):
    monkeypatch.delenv("http_proxy", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.setenv("HTTP_PROXY", site.proxy)
    site.pages[SITE + "/a"] = (200, {}, b"ok")
    assert HttpClient(Budget(5)).get(SITE + "/a").text == "ok"


@pytest.mark.parametrize("proxy", ["http://user:SECRET@h:port", "SECRET://h:1"])
def test_a_mistyped_proxy_is_a_network_error_without_the_password(proxy):
    lines = []
    e = failure(lambda: HttpClient(Budget(5), log=lines.append, proxy=proxy).get(SITE))
    assert e.status == NETWORK_ERROR and "SECRET" not in e.reason + "".join(lines)


# ---- redirects ----

def test_redirect_to_a_raw_utf8_address(site):
    site.pages[SITE + "/a"] = (302, {"Location": "/下载.srt?a=1&b=%20"}, b"")
    site.pages[SITE + "/%E4%B8%8B%E8%BD%BD.srt?a=1&b=%20"] = (200, {}, b"the file")
    assert client(site).get(SITE + "/a").content == b"the file"


def test_redirect_to_another_host_drops_the_secrets(site):
    site.pages[SITE + "/a"] = (302, {"Location": "http://other.example/b"}, b"")
    site.pages["http://other.example/b"] = (200, {}, b"ok")
    client(site).get(SITE + "/a", auth={"Api-Key": "SECRET"})
    assert [seen[2].get("Api-Key") for seen in site.seen] == ["SECRET", None]


def test_a_body_is_repeated_on_the_same_host_only(site):
    site.pages[SITE + "/login"] = (307, {"Location": "/v2/login"}, b"")
    site.pages[SITE + "/v2/login"] = (308, {"Location": "http://other.example/login"}, b"")
    e = failure(lambda: client(site).request("POST", SITE + "/login", json={"password": "SECRET"}))
    assert e.status == NETWORK_ERROR
    assert [seen[1] for seen in site.seen] == [SITE + "/login", SITE + "/v2/login"]
    assert all(b"SECRET" in seen[3] for seen in site.seen)


def test_a_redirected_post_becomes_a_get_without_the_body(site):
    site.pages[SITE + "/a"] = (302, {"Location": "/b"}, b"")
    client(site).request("POST", SITE + "/a", json={"x": 1})
    assert [(seen[0], seen[3]) for seen in site.seen][1] == ("GET", b"")


def test_a_few_redirects_in_a_row(site):
    for n in range(5):
        site.pages[f"{SITE}/{n}"] = (302, {"Location": f"/{n + 1}"}, b"")
    site.pages[SITE + "/5"] = (200, {}, b"ok")
    assert client(site).get(SITE + "/0").content == b"ok"


def test_redirect_to_a_local_address_and_loops(site):
    site.pages[SITE + "/a"] = (302, {"Location": "http://127.1/"}, b"")
    site.pages[SITE + "/loop"] = (302, {"Location": "/loop"}, b"")
    assert "unsafe" in failure(lambda: client(site).get(SITE + "/a")).reason
    assert "redirects" in failure(lambda: client(site).get(SITE + "/loop")).reason


# ---- requests and bodies ----

def test_unusual_characters_in_a_key(site):
    e = failure(lambda: client(site).get(SITE, auth={"Authorization": "Bearer abc，def"}))
    assert e.status == AUTH_FAILED and "abc" not in e.reason and not site.seen


def test_bodies_and_connection_reuse(site):
    big = bytes(range(256)) * 1000
    site.pages[SITE + "/big"] = (200, {}, big)
    site.pages[SITE + "/gzip"] = (200, {"Content-Encoding": "gzip"}, gzip.compress(big))
    site.pages[SITE + "/empty"] = (200, {}, b"")
    site.pages[SITE + "/chunked"] = lambda out: out.write(
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n2\r\nde\r\n0\r\n\r\n")
    c = client(site)
    assert [c.get(SITE + p).content for p in ("/big", "/gzip", "/empty", "/chunked")] == \
        [big, big, b"", b"abcde"]
    assert len(site.connections) == 1


def test_size_limit(site):
    site.pages[SITE + "/a"] = (200, {"Content-Encoding": "gzip"}, gzip.compress(bytes(10 ** 6)))
    e = failure(lambda: client(site).get(SITE + "/a", max_bytes=10 ** 5))
    assert e.status == PARSE_ERROR


def test_a_body_that_breaks_off(site):
    site.pages[SITE + "/a"] = lambda out: out.write(
        b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\nabc")
    assert failure(lambda: client(site).get(SITE + "/a")).status == NETWORK_ERROR
    assert len(site.seen) == 2
    # a download spends quota and a login counts, so a POST is never repeated
    failure(lambda: client(site).request("POST", SITE + "/a", json={}))
    assert len(site.seen) == 3


def test_a_body_packed_twice_is_refused(site):
    site.pages[SITE + "/a"] = (200, {"Content-Encoding": "gzip, gzip"},
                               gzip.compress(gzip.compress(b"x")))
    assert failure(lambda: client(site).get(SITE + "/a")).status == PARSE_ERROR


def drip(pause):
    def send(out):
        out.write(b"HTTP/1.1 200 OK\r\nContent-Length: 60000\r\n\r\n")
        try:
            for _ in range(int(6 / pause)):
                out.write(b"x")
                time.sleep(pause)
        except OSError:
            pass
    return send


def test_a_slow_server_cannot_outlast_the_budget(site):
    site.pages[SITE + "/drip"], site.pages[SITE + "/stall"] = drip(0.1), drip(5)
    start = time.monotonic()
    assert failure(lambda: client(site, 0.5).get(SITE + "/drip")).status == TIMEOUT
    assert failure(lambda: client(site, timeout=0.3).get(SITE + "/stall")).status == TIMEOUT
    assert time.monotonic() - start < 2


def test_a_silent_server_holds_a_request_no_longer_than_the_budget(site):
    site.pages[SITE + "/a"] = lambda out: time.sleep(3)
    start = time.monotonic()
    assert failure(lambda: client(site, 0.3).get(SITE + "/a")).status == TIMEOUT
    assert time.monotonic() - start < 1


def test_the_client_knows_whether_the_site_ever_answered(site):
    site.pages[SITE + "/silent"] = lambda out: time.sleep(3)
    site.pages[SITE + "/error"] = (502, {}, b"")
    c = client(site, timeout=0.2)
    assert c.answered is None
    failure(lambda: c.get(SITE + "/silent"))
    assert c.answered is False
    c.get(SITE + "/error")
    assert c.answered is True
    failure(lambda: c.get(SITE + "/silent"))
    assert c.answered is True       # a slow page later on does not make the site silent


# ---- budget ----

def test_requests_are_spaced(site):
    c = client(site, interval=0.3)
    start = time.monotonic()
    c.get(SITE)
    c.get(SITE)
    assert time.monotonic() - start >= 0.3


def test_the_number_of_requests_is_limited(site):
    c = client(site)
    c.budget.requests = 1
    c.get(SITE)
    assert failure(lambda: c.get(SITE)).status == TIMEOUT and len(site.seen) == 1


def test_a_cancelled_task_sends_and_waits_for_nothing(site):
    c, cancelled = client(site), threading.Event()
    c.budget = Budget(20, cancelled=cancelled)
    cancelled.set()
    assert failure(lambda: c.get(SITE)).status == CANCELLED and not site.seen
    assert failure(lambda: c.budget.sleep(5)).status == CANCELLED


def test_a_deadline_only_ever_gets_later():
    budget = Budget(0)
    assert failure(budget.check).status == TIMEOUT
    budget.extend(time.monotonic() + 5)
    budget.check()
    budget.extend(time.monotonic())
    assert budget.remaining() > 4


# ---- headers ----

def test_retry_after():
    assert http.retry_after({"Retry-After": " 90 "}) == 90
    assert http.retry_after({"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}) is None
    assert http.retry_after({}) is None


def test_a_file_name_loses_its_html_entities():
    assert http.filename_from_headers('attachment; filename="a&amp;b.srt"') == "a&b.srt"
