"""Persistent stdlib HTTP/HTTPS client with explicit connect & read timeouts and zero CAPTCHA retries."""

from __future__ import annotations

import gzip
import http.client
import ssl
import threading
import urllib.error
import urllib.parse
import urllib.request
import zlib
from email.message import Message
from typing import Mapping

from .config import DEFAULT_CONNECT_TIMEOUT, DEFAULT_READ_TIMEOUT

DESKTOP_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

IPHONE_SAFARI_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.0 Mobile/15E148 Safari/604.1"
)

CAPTCHA_URL_PATTERNS: tuple[str, ...] = (
    "/antispider/",
    "wappoc_appmsgcaptcha",
    "secitptpage/verify",
    "sorry/index",
    "/captcha/",
)

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_MAX_BODY_BYTES = 16 * 1024 * 1024  # 16 MiB safety cap


def is_captcha_url(url: str) -> bool:
    """Return True if URL already points to an anti-bot / CAPTCHA verification endpoint."""
    low = (url or "").lower()
    return any(pat in low for pat in CAPTCHA_URL_PATTERNS)


class _TimedHTTPConnection(http.client.HTTPConnection):
    """HTTPConnection applying separate `connect_timeout` and post-connect `read_timeout`."""

    def __init__(
        self,
        host: str,
        port: int | None = None,
        *,
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
        read_timeout: float = DEFAULT_READ_TIMEOUT,
    ) -> None:
        super().__init__(host, port=port, timeout=connect_timeout)
        self.connect_timeout = connect_timeout
        self.read_timeout = read_timeout

    def connect(self) -> None:
        self.timeout = self.connect_timeout
        super().connect()
        if self.sock is not None:
            self.sock.settimeout(self.read_timeout)


class _TimedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection applying separate `connect_timeout` (TCP+TLS) and `read_timeout`."""

    def __init__(
        self,
        host: str,
        port: int | None = None,
        *,
        context: ssl.SSLContext | None = None,
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
        read_timeout: float = DEFAULT_READ_TIMEOUT,
    ) -> None:
        super().__init__(host, port=port, timeout=connect_timeout, context=context)
        self.connect_timeout = connect_timeout
        self.read_timeout = read_timeout

    def connect(self) -> None:
        self.timeout = self.connect_timeout
        super().connect()
        if self.sock is not None:
            self.sock.settimeout(self.read_timeout)


def _decompress_body(raw: bytes, content_encoding: str) -> bytes:
    enc = (content_encoding or "").strip().lower()
    if not raw or not enc:
        return raw
    if enc in ("gzip", "x-gzip"):
        try:
            return gzip.decompress(raw)
        except OSError:
            return raw
    if enc == "deflate":
        try:
            return zlib.decompress(raw)
        except zlib.error:
            try:
                return zlib.decompress(raw, -zlib.MAX_WBITS)
            except zlib.error:
                return raw
    return raw


def _should_use_env_proxy(scheme: str, host: str) -> bool:
    if not host or host in ("127.0.0.1", "localhost", "::1"):
        return False
    proxies = urllib.request.getproxies()
    if not proxies:
        return False
    if scheme not in proxies and "all" not in proxies:
        return False
    return not urllib.request.proxy_bypass(host)


class HttpSession:
    """Thread-safe persistent HTTP/1.1 keep-alive session with explicit connect/read timeouts."""

    def __init__(
        self,
        *,
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
        read_timeout: float = DEFAULT_READ_TIMEOUT,
        max_per_host: int = 4,
        max_redirects: int = 5,
    ) -> None:
        self.connect_timeout = connect_timeout
        self.read_timeout = read_timeout
        self.max_per_host = max(1, max_per_host)
        self.max_redirects = max(0, max_redirects)
        self._ssl_ctx = ssl.create_default_context()
        self._lock = threading.Lock()
        self._pool: dict[tuple[str, str, int], list[http.client.HTTPConnection]] = {}
        self._proxy_opener = urllib.request.build_opener()

    def pooled_connection_count(self) -> int:
        with self._lock:
            return sum(len(conns) for conns in self._pool.values())

    def close(self) -> None:
        with self._lock:
            all_conns = [c for conns in self._pool.values() for c in conns]
            self._pool.clear()
        for conn in all_conns:
            try:
                conn.close()
            except Exception:
                pass

    def __enter__(self) -> HttpSession:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _acquire_conn(
        self,
        scheme: str,
        host: str,
        port: int,
        c_timeout: float,
        r_timeout: float,
    ) -> tuple[http.client.HTTPConnection, bool]:
        key = (scheme, host, port)
        with self._lock:
            bucket = self._pool.get(key)
            while bucket:
                conn = bucket.pop()
                if conn.sock is not None:
                    try:
                        conn.sock.settimeout(r_timeout)
                        return conn, True
                    except OSError:
                        try:
                            conn.close()
                        except Exception:
                            pass
        if scheme == "https":
            return (
                _TimedHTTPSConnection(
                    host,
                    port=port,
                    context=self._ssl_ctx,
                    connect_timeout=c_timeout,
                    read_timeout=r_timeout,
                ),
                False,
            )
        return (
            _TimedHTTPConnection(
                host,
                port=port,
                connect_timeout=c_timeout,
                read_timeout=r_timeout,
            ),
            False,
        )

    def _release_conn(self, scheme: str, host: str, port: int, conn: http.client.HTTPConnection) -> None:
        if conn.sock is None:
            return
        key = (scheme, host, port)
        with self._lock:
            bucket = self._pool.setdefault(key, [])
            if len(bucket) < self.max_per_host:
                bucket.append(conn)
                return
        try:
            conn.close()
        except Exception:
            pass

    def _request_once_direct(
        self,
        url: str,
        headers: dict[str, str],
        c_timeout: float,
        r_timeout: float,
    ) -> tuple[int, dict[str, str], bytes]:
        parts = urllib.parse.urlsplit(url)
        scheme = parts.scheme.lower()
        if scheme not in ("http", "https") or not parts.hostname:
            raise urllib.error.URLError(f"Unsupported URL: {url}")
        host = parts.hostname
        port = parts.port or (443 if scheme == "https" else 80)
        target = parts.path or "/"
        if parts.query:
            target = f"{target}?{parts.query}"

        req_headers = {
            "Connection": "keep-alive",
            "Accept-Encoding": "gzip, deflate",
            **headers,
        }

        conn, reused = self._acquire_conn(scheme, host, port, c_timeout, r_timeout)
        try:
            conn.request("GET", target, headers=req_headers)
            resp = conn.getresponse()
        except (
            http.client.BadStatusLine,
            http.client.CannotSendRequest,
            ConnectionError,
            EOFError,
            OSError,
        ) as exc:
            try:
                conn.close()
            except Exception:
                pass
            if not reused or isinstance(exc, TimeoutError):
                raise
            # Idle keep-alive socket was closed by server; open one fresh connection (not a retry on failure).
            conn, _ = self._acquire_conn(scheme, host, port, c_timeout, r_timeout)
            conn.request("GET", target, headers=req_headers)
            resp = conn.getresponse()

        try:
            status = resp.status
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            raw = resp.read(_MAX_BODY_BYTES)
            will_close = bool(resp.will_close) or resp_headers.get("connection", "").lower() == "close"
        except BaseException:
            try:
                conn.close()
            except Exception:
                pass
            raise

        if will_close:
            try:
                conn.close()
            except Exception:
                pass
        else:
            self._release_conn(scheme, host, port, conn)

        body = _decompress_body(raw, resp_headers.get("content-encoding", ""))
        return status, resp_headers, body

    def get_bytes(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        connect_timeout: float | None = None,
        read_timeout: float | None = None,
    ) -> tuple[str, bytes]:
        """Perform HTTP GET returning `(final_url, body_bytes)`.

        Short-circuits immediately without extra network hops if redirected to a CAPTCHA gate.
        """
        c_timeout = connect_timeout if connect_timeout is not None else self.connect_timeout
        r_timeout = read_timeout if read_timeout is not None else self.read_timeout
        hdrs = {"User-Agent": DESKTOP_UA, **(dict(headers) if headers else {})}

        parts = urllib.parse.urlsplit(url)
        if _should_use_env_proxy(parts.scheme.lower(), parts.hostname or ""):
            req = urllib.request.Request(url, headers={"Accept-Encoding": "gzip, deflate", **hdrs})
            with self._proxy_opener.open(req, timeout=max(c_timeout, r_timeout)) as resp:
                final_u = resp.geturl()
                raw = resp.read(_MAX_BODY_BYTES)
                enc = resp.headers.get("Content-Encoding", "")
                return final_u, _decompress_body(raw, enc)

        current_url = url
        for _hop in range(self.max_redirects + 1):
            if is_captcha_url(current_url):
                return current_url, b""

            status, resp_headers, body = self._request_once_direct(
                current_url, hdrs, c_timeout, r_timeout
            )
            if status in _REDIRECT_STATUSES:
                loc = (resp_headers.get("location") or "").strip()
                if not loc:
                    break
                next_url = urllib.parse.urljoin(current_url, loc)
                if is_captcha_url(next_url):
                    return next_url, b""
                current_url = next_url
                continue

            if status >= 400:
                msg = Message()
                for k, v in resp_headers.items():
                    msg[k] = v
                raise urllib.error.HTTPError(current_url, status, f"HTTP {status}", msg, None)

            return current_url, body

        raise urllib.error.URLError(f"Too many redirects (> {self.max_redirects}) for {url}")

    def get_text(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        connect_timeout: float | None = None,
        read_timeout: float | None = None,
        encoding: str = "utf-8",
    ) -> tuple[str, str]:
        """Perform HTTP GET returning `(final_url, decoded_text)`."""
        final_url, raw = self.get_bytes(
            url,
            headers=headers,
            connect_timeout=connect_timeout,
            read_timeout=read_timeout,
        )
        return final_url, raw.decode(encoding, errors="replace")


_SHARED_LOCK = threading.Lock()
_SHARED_SESSION: HttpSession | None = None


def get_shared_session(
    *,
    connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
    read_timeout: float = DEFAULT_READ_TIMEOUT,
) -> HttpSession:
    """Return process-wide shared persistent `HttpSession`."""
    global _SHARED_SESSION
    with _SHARED_LOCK:
        if _SHARED_SESSION is None:
            _SHARED_SESSION = HttpSession(
                connect_timeout=connect_timeout,
                read_timeout=read_timeout,
            )
        return _SHARED_SESSION
