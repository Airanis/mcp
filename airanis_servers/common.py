"""What the servers share: the language, a guard against internal addresses, a polite HTTP client."""
from __future__ import annotations

import ipaddress
import os
import socket
from urllib.parse import urlsplit
from urllib.request import getproxies

import httpx

LANG = (os.environ.get("AIRANIS_LANG") or "en").split("_")[0].lower()
USER_AGENT = os.environ.get("AIRANIS_USER_AGENT", "Airanis-MCP/1.0 (+https://airanis.org)")
WEB_PORTS = {80, 443, 8080, 8443}


def words(table: dict[str, object]):
    """The entry of a {"en": …, "fr": …} table for AIRANIS_LANG (English when missing)."""
    return table.get(LANG, table["en"])


def say(en: str, fr: str) -> str:
    """A short text the server writes itself (a title, a label), in AIRANIS_LANG."""
    return fr if LANG == "fr" else en


def public_url(url: str) -> str:
    """The URL if it points to a public web address; ValueError otherwise (localhost, private networks, link-local,
    other ports…). Without it, the model, or a page that asks it to, could read the services of the local network."""
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("only http(s) addresses")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    if port not in WEB_PORTS:
        raise ValueError(f"port {port} not allowed")
    try:
        infos = socket.getaddrinfo(parts.hostname, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise ValueError(f"unknown host {parts.hostname}") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if not ip.is_global or ip.is_multicast:
            raise ValueError(f"{parts.hostname} is not a public address")
    return url.strip()


def check_peer(response: httpx.Response) -> None:
    """ValueError when the connection really goes to an internal address: a name may answer a public address when it is
    checked and another one when it is opened. Behind a proxy, which resolves names itself, the peer is the proxy."""
    if any(getproxies().get(k) for k in ("http", "https", "all")):
        return
    stream = response.extensions.get("network_stream")
    peer = stream.get_extra_info("server_addr") if stream else None
    if peer:
        ip = ipaddress.ip_address(str(peer[0]).split("%")[0])
        if not ip.is_global or ip.is_multicast:
            raise ValueError("not a public address")


def client(timeout: float = 20.0, **kwargs) -> httpx.Client:
    """An HTTP client with an identifiable User-Agent; it honours HTTPS_PROXY/HTTP_PROXY (trust_env)."""
    kwargs.setdefault("follow_redirects", False)
    return httpx.Client(timeout=timeout, headers={"User-Agent": USER_AGENT}, **kwargs)


class Page:
    def __init__(self, url: str, status: int, content_type: str, charset: str, body: bytes):
        self.url, self.status, self.content_type, self.charset, self.body = url, status, content_type, charset, body

    @property
    def text(self) -> str:
        return self.body.decode(self.charset or "utf-8", errors="replace")


def get_public(url: str, max_bytes: int = 2_000_000, timeout: float = 20.0) -> Page:
    """GET of a public address, following up to 5 redirects, each one checked again; the body is capped."""
    with client(timeout) as http:
        for _ in range(6):
            public_url(url)
            with http.stream("GET", url) as r:
                check_peer(r)
                if r.is_redirect and r.headers.get("location"):
                    url = str(r.url.join(r.headers["location"]))
                    continue
                body = b""
                for chunk in r.iter_bytes():
                    body += chunk
                    if len(body) > max_bytes:
                        raise ValueError("page too large")
                kind = r.headers.get("content-type", "")
                return Page(str(r.url), r.status_code, kind.split(";")[0].strip().lower(), r.charset_encoding or "", body)
    raise ValueError("too many redirects")
