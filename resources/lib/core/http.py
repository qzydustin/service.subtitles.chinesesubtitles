# -*- coding: utf-8 -*-
"""HTTP for providers: one deadline, bounded sizes, own redirects, clean logs."""
import html
import ipaddress
import os
import re
import socket
import threading
import time
import urllib.parse

import requests
from urllib3.exceptions import HTTPError, ReadTimeoutError

from .models import (AUTH_FAILED, CANCELLED, NETWORK_ERROR, PARSE_ERROR, RATE_LIMITED, TIMEOUT,
                     ProviderError)

UA = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36')
BROWSER_HEADERS = {'User-Agent': UA,
                   'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
                   'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8'}
NO_PROXY = "none"     # as the proxy: connect directly, whatever the environment says
MAX_REDIRECTS = 5
CONNECT_TIME = 5       # seconds; a site that is up accepts at once
MAX_PAGE_BYTES = 8 * 1024 * 1024
MAX_FILE_BYTES = 64 * 1024 * 1024


def noop_log(message):
    """Default logger; every core entry point accepts a `log` callable."""


class Budget:
    """Time and request allowance of one task, shared with its canceller."""

    def __init__(self, seconds, requests=30, cancelled=None):
        self.deadline = time.monotonic() + seconds
        self.requests = requests
        self._cancelled = cancelled or threading.Event()

    def cancel(self):
        self._cancelled.set()

    def extend(self, deadline):
        """Move the deadline (of time.monotonic) back, never forward."""
        self.deadline = max(self.deadline, deadline)

    def remaining(self):
        return self.deadline - time.monotonic()

    def check(self):
        """Raise when the task must stop."""
        if self._cancelled.is_set():
            raise ProviderError(CANCELLED)
        if self.remaining() <= 0:
            raise ProviderError(TIMEOUT, "time budget used up")

    def spend(self):
        """Account for one request about to be sent."""
        self.check()
        self.requests -= 1
        if self.requests < 0:
            raise ProviderError(TIMEOUT, "request budget used up")

    def sleep(self, seconds):
        """Wait, ending early on cancellation; TIMEOUT when it cannot fit."""
        if seconds >= self.remaining():
            raise ProviderError(TIMEOUT, "time budget used up")
        self._cancelled.wait(seconds)
        self.check()


def redact(url):
    """A URL that is safe to log: the host and the first folder. Download
    links carry their token further down the path or in the query."""
    parts = urllib.parse.urlsplit(url)
    head, more, _ = parts.path[1:].partition("/")
    return f"{parts.scheme}://{parts.hostname or ''}/{head}" + ("/…" if more or parts.query else "")


def check_url(url):
    """Refuse anything but a plain web address of a public host."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").rstrip(".")
    try:
        # inet_aton also reads the short forms that connect() accepts: 127.1, 0x7f000001
        packed = host if ":" in host else socket.inet_aton(host)
        local = not ipaddress.ip_address(packed).is_global
    except (OSError, UnicodeError):  # a name, not an address
        local = "." not in host or host.endswith((".local", ".localhost"))
    except ValueError:
        local = True
    if parts.scheme not in ("http", "https") or local:
        raise ProviderError(NETWORK_ERROR, "unsafe address refused")


class Response:
    """Status, headers and the size-capped body of a finished request."""

    def __init__(self, status, headers, content, url):
        self.status, self.headers, self.content, self.url = status, headers, content, url

    @property
    def text(self):
        return self.content.decode("utf-8", "replace")

    def json(self):
        import json
        try:
            return json.loads(self.content)
        except ValueError:
            raise ProviderError(PARSE_ERROR, "the reply is not JSON")


class HttpClient:
    """One provider's session: cookies, spacing between requests, budget.

    `headers` in the constructor go out with every request. Secrets are
    passed per call as `auth`: they are dropped when a redirect leaves the
    host, and nothing here logs headers, queries or bodies. `proxy` is an
    address, NO_PROXY, or "" for the one in the environment, where Kodi puts
    its own. The environment is never written: all of Kodi shares it.
    """

    def __init__(self, budget, headers=None, timeout=10, interval=0.0, log=noop_log,
                 proxy=""):
        self.budget, self.timeout, self.interval, self.log = budget, timeout, interval, log
        self.answered = None    # whether the site ever sent a response, None before a request
        self._last = 0.0
        self._session = requests.Session()
        self._session.headers.update(BROWSER_HEADERS if headers is None else headers)
        if proxy:
            self._session.trust_env = False
            if proxy != NO_PROXY:
                self._session.proxies = {"http": proxy, "https": proxy}

    def get(self, url, **kwargs):
        return self.request("GET", url, **kwargs)

    def post(self, url, **kwargs):
        return self.request("POST", url, **kwargs)

    def request(self, method, url, params=None, json=None, headers=None, auth=None,
                max_bytes=MAX_PAGE_BYTES):
        """Send and follow redirects. Any HTTP status is returned, except
        that call ok() maps the failing ones; transport trouble raises."""
        if not all(value.isascii() for value in (auth or {}).values()):
            raise ProviderError(AUTH_FAILED, "the key or token contains unusual characters")
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        for _ in range(MAX_REDIRECTS + 1):
            resp = self._send(method, url, json, {**(headers or {}), **(auth or {})}, max_bytes)
            target = resp.headers.get("Location")
            if resp.status not in (301, 302, 303, 307, 308) or not target:
                return resp
            try:  # http.client decodes headers as latin-1, sites send raw UTF-8
                target = target.encode("latin-1").decode("utf-8")
            except UnicodeError:
                pass
            target = requests.utils.requote_uri(urllib.parse.urljoin(url, target))
            if resp.status in (301, 302, 303):
                method, json = "GET", None
            if urllib.parse.urlsplit(target)[:2] != urllib.parse.urlsplit(url)[:2]:
                auth = None
                if json is not None:  # it may hold a password
                    raise ProviderError(NETWORK_ERROR, "redirected to another host")
            url = target
        raise ProviderError(NETWORK_ERROR, "too many redirects")

    def _send(self, method, url, json, headers, max_bytes):
        check_url(url)
        wait = self._last + self.interval - time.monotonic()
        if wait > 0:
            self.budget.sleep(wait)
        for attempt in (1, 2):
            self.budget.spend()
            self._last = time.monotonic()
            self.answered = bool(self.answered)
            timeout = max(0.1, min(self.timeout, self.budget.remaining()))
            timeout = min(CONNECT_TIME, timeout), timeout
            try:
                with self._session.request(method, url, json=json, headers=headers, stream=True,
                                           allow_redirects=False, timeout=timeout) as resp:
                    self.answered = True
                    return Response(resp.status_code, resp.headers, self._read(resp, max_bytes),
                                    url)
            except (requests.Timeout, ReadTimeoutError):
                raise ProviderError(TIMEOUT,
                                    f"{urllib.parse.urlsplit(url).hostname} did not answer")
            except (requests.RequestException, HTTPError) as e:
                self.log(f"{method} {redact(url)}: {type(e).__name__}")
                # a dropped connection is worth one more try, but only when
                # sending twice cannot do anything twice
                if attempt == 2 or method != "GET":
                    raise ProviderError(NETWORK_ERROR, type(e).__name__)

    def _read(self, resp, max_bytes):
        # read1 hands over what has arrived. A read of fixed size waits until it
        # is complete, and on a slow server that outlasts the budget by far.
        if "," in resp.headers.get("Content-Encoding", ""):  # packed twice, only bombs are
            raise ProviderError(PARSE_ERROR, "unexpected content encoding")
        chunks, size = [], 0
        while True:
            chunk = resp.raw.read1(65536, decode_content=True)
            if not chunk:
                return b"".join(chunks)
            self.budget.check()
            size += len(chunk)
            if size > max_bytes:
                raise ProviderError(PARSE_ERROR, "the reply is too large")
            chunks.append(chunk)


def retry_after(headers):
    """Seconds of a Retry-After header, or None (the date form is not used by our sites)."""
    value = (headers.get("Retry-After") or "").strip()
    return int(value) if value.isdigit() else None


def ok(resp):
    """The response itself when it is a 2xx, else the matching ProviderError.
    403 is left to the provider to interpret first: it may be a challenge."""
    if 200 <= resp.status < 300:
        return resp
    if resp.status == 429:
        raise ProviderError(RATE_LIMITED, "HTTP 429", retry_after=retry_after(resp.headers))
    if resp.status == 401:
        raise ProviderError(AUTH_FAILED, "HTTP 401")
    raise ProviderError(NETWORK_ERROR, f"HTTP {resp.status}")


def filename_from_headers(content_disposition, url=None, default=None):
    """Best-effort filename from a Content-Disposition header, falling back to the URL tail."""
    if content_disposition:
        cd = content_disposition.strip()
        # RFC 5987 filename* wins over the legacy filename parameter
        star = re.findall(r"filename\*\s*=\s*(\".*?\"|[^;]+)", cd, flags=re.IGNORECASE)
        if star:
            raw = star[0].strip().strip('"').strip("'")
            if "''" in raw:
                raw = raw.split("''", 1)[1]
            return html.unescape(urllib.parse.unquote(raw))
        plain = re.findall(r"filename\s*=\s*(\".*?\"|[^;]+)", cd, flags=re.IGNORECASE)
        if plain:
            raw = plain[0].strip().strip('"').strip("'")
            try:  # sites send raw UTF-8 here, which http.client decoded as latin-1
                raw = raw.encode("latin-1").decode("utf-8")
            except UnicodeError:
                pass
            return html.unescape(raw)
    if url:
        tail = os.path.basename(urllib.parse.unquote(urllib.parse.urlsplit(url).path))
        if tail:
            return tail
    return default
