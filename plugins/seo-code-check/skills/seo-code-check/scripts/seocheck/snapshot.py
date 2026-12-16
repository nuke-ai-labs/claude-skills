"""Saves the pages of a locally running site into a folder the checks can read.

For sites rendered on the server, whose build leaves no HTML. Only local
addresses are accepted: this is a pre-publish check, not a crawler.
"""

from __future__ import annotations

import ipaddress
import json
import re
import secrets
import socket
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from collections import deque
from pathlib import Path
from urllib.parse import quote, unquote, urljoin, urlsplit

from .site import SITEMAP_NS, SNAPSHOT_FILE, norm_host, parse_html

MAX_PAGES = 300
MAX_SITEMAPS = 50
MAX_BYTES = 5_000_000
TIMEOUT = 20
ASSET = re.compile(r"\.(?!html?$)[a-z0-9]{2,5}$", re.I)


class SnapshotError(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _require_local(base: str) -> None:
    parts = urlsplit(base)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise SnapshotError(f"dirección no válida: {base}")
    try:
        infos = socket.getaddrinfo(parts.hostname, parts.port or 80, proto=socket.IPPROTO_TCP)
    except socket.gaierror as error:
        raise SnapshotError(f"no se pudo resolver {parts.hostname}: {error}") from error
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        local = address.is_loopback or (address.is_private and not address.is_link_local)
        if not local or address.is_unspecified:
            raise SnapshotError(
                f"{parts.hostname} no es una dirección local. Este modo revisa un servidor que corre en esta "
                "máquina o en un contenedor suyo antes de publicar; para un sitio ya publicado está Search Console."
            )


class Fetcher:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))

    def get(self, path: str) -> tuple[int, dict[str, str], bytes]:
        # Escapes the site wrote stay as they are (%2F is not a slash); only raw spaces and accents are encoded.
        target = self.base + quote(path, safe="/%:@!$&'()*+,;=~-._")
        request = urllib.request.Request(target, headers={"User-Agent": "seo-code-check"})
        try:
            with self.opener.open(request, timeout=TIMEOUT) as response:
                return response.status, {k.lower(): v for k, v in response.headers.items()}, response.read(MAX_BYTES)
        except urllib.error.HTTPError as error:
            return error.code, {k.lower(): v for k, v in error.headers.items()}, error.read(MAX_BYTES)
        except (urllib.error.URLError, OSError) as error:
            raise SnapshotError(f"no se pudo leer {self.base + path}: {error}") from error


_KEPT_ESCAPES = re.compile(r"(%(?:2[fF]|3[fF]|23|25))")


def _decoded(path: str) -> str:
    """One spelling per address (/caf%C3%A9 is /café), keeping the escapes that would change the path."""
    try:
        return "".join(
            part if _KEPT_ESCAPES.fullmatch(part) else unquote(part, errors="strict")
            for part in _KEPT_ESCAPES.split(path)
        )
    except UnicodeDecodeError:
        return path


def _target_file(out: Path, path: str) -> Path | None:
    segments = [s for s in path.split("/") if s]
    if any(s in (".", "..") or "\\" in s or "\x00" in s for s in segments):
        return None
    if not segments:
        return out / "index.html"
    if segments[-1].endswith(".html"):
        return out.joinpath(*segments)
    return out.joinpath(*segments, "index.html")


def _sitemap_file(out: Path, name: str) -> Path | None:
    segments = name.split("/")
    if not name.endswith(".xml") or any(s in ("", ".", "..") or "\\" in s or "\x00" in s for s in segments):
        return None
    return out.joinpath(*segments)


def take_snapshot(base: str, out: Path, max_pages: int = MAX_PAGES) -> dict:
    _require_local(base)
    fetcher = Fetcher(base)
    # Leftover files would be reviewed as if the server had just answered them.
    if out.is_symlink() or (out.exists() and (not out.is_dir() or any(out.iterdir()))):
        raise SnapshotError(f"{out} ya tiene contenido; indica una carpeta nueva o vacía para guardar las páginas")
    out.mkdir(parents=True, exist_ok=True)
    local_host = norm_host(urlsplit(base).hostname)
    site_hosts = {local_host}
    queue: deque[str] = deque(["/"])
    queued = {"/"}
    responses: dict[str, dict] = {}
    linked_from: dict[str, str] = {}
    landing = {"/"}

    def enqueue(href: str, from_path: str, source: str | None = None) -> None:
        parts = urlsplit(urljoin("http://site.invalid" + from_path, href))
        host = norm_host(parts.hostname)
        if parts.scheme not in ("http", "https") or (host != "site.invalid" and host not in site_hosts):
            return
        path = parts.path or "/"
        same = _decoded(path)
        if same not in queued and not ASSET.search(path) and len(queued) < max_pages:
            queued.add(same)
            queue.append(path)
            linked_from[path] = source or from_path

    sitemaps: deque[str] = deque(["sitemap.xml", "sitemap-index.xml"])
    status, headers, body = fetcher.get("/robots.txt")
    # A server with a soft 404 answers these with the home page; that is not a robots.txt or a sitemap.
    if status == 200 and "html" not in headers.get("content-type", ""):
        (out / "robots.txt").write_bytes(body)
        for line in body.decode("utf-8", errors="replace").splitlines():
            name, _, value = line.partition(":")
            if name.strip().lower() == "sitemap" and value.strip():
                sitemaps.appendleft(urlsplit(value.strip()).path.lstrip("/"))
    fetched: set[str] = set()
    while sitemaps and len(fetched) < MAX_SITEMAPS:
        name = sitemaps.popleft()
        target = _sitemap_file(out, name)
        if name in fetched or target is None:
            continue
        fetched.add(name)
        status, headers, body = fetcher.get("/" + name)
        if status != 200 or "html" in headers.get("content-type", ""):
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
        try:
            tree = ET.fromstring(body)
        except ET.ParseError:
            continue
        for loc in tree.iter(f"{SITEMAP_NS}loc"):
            parts = urlsplit((loc.text or "").strip())
            # The sitemap carries the production domain; its paths are fetched from the local server.
            site_hosts.add(norm_host(parts.hostname))
            if tree.tag == f"{SITEMAP_NS}sitemapindex":
                sitemaps.append(parts.path.lstrip("/"))
            else:
                enqueue(parts.path or "/", "/", name)

    while queue:
        path = queue.popleft()
        status, headers, body = fetcher.get(path)
        record = {"status": status}
        if path in linked_from:
            record["from"] = linked_from[path]
        if headers.get("location"):
            record["location"] = headers["location"]
            enqueue(headers["location"], path)
            if path in landing:
                landing.add(urlsplit(urljoin("http://site.invalid" + path, headers["location"])).path or "/")
        if headers.get("x-robots-tag"):
            record["xRobotsTag"] = headers["x-robots-tag"]
        responses[path] = record
        if status != 200 or "html" not in headers.get("content-type", ""):
            continue
        target = _target_file(out, path)
        if target is None:
            continue
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body)
        except OSError:
            record["notSaved"] = True
            continue
        parsed = parse_html(body.decode("utf-8", errors="replace"))
        # Only the home page vouches for the domain: an article may name its original on another site.
        if parsed.canonical and path in landing:
            site_hosts.add(norm_host(urlsplit(parsed.canonical).hostname) or local_host)
        for href in parsed.links:
            enqueue(href, path)

    probe_path = "/seo-code-check-" + secrets.token_hex(6)
    probe_status, _, _ = fetcher.get(probe_path)
    snapshot = {
        "base": base,
        "root": responses.get("/", {}),
        "probe": {"path": probe_path, "status": probe_status},
        "responses": responses,
        "truncated": len(queued) >= max_pages,
    }
    (out / SNAPSHOT_FILE).write_text(json.dumps(snapshot, indent=2))
    return snapshot
