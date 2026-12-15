"""Loads a built site folder into the model the checks read."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

SNAPSHOT_FILE = "_snapshot.json"
SITEMAP_NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
XHTML_NS = "{http://www.w3.org/1999/xhtml}"
DEFAULT_SITEMAPS = ("sitemap.xml", "sitemap-index.xml", "sitemap-0.xml")
MAX_FILE_BYTES = 5_000_000


class SiteError(Exception):
    pass


def norm_path(path: str) -> str:
    """One spelling per page: no query, no index.html, no .html, no trailing slash."""
    path = unquote(path.split("#", 1)[0].split("?", 1)[0])
    if not path.startswith("/"):
        path = "/" + path
    if path.endswith("/index.html"):
        path = path[: -len("index.html")]
    elif path.endswith(".html"):
        path = path[: -len(".html")]
    path = path.rstrip("/")
    return path or "/"


def norm_host(host: str | None) -> str | None:
    if not host:
        return None
    host = host.lower()
    return host[4:] if host.startswith("www.") else host


class HeadParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.canonical: str | None = None
        self.canonical_line: int | None = None
        self.alternates: dict[str, str] = {}
        self.robots: list[str] = []
        self.refresh: str | None = None
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "link":
            rel = a.get("rel", "").lower().split()
            href = a.get("href", "").strip()
            if "canonical" in rel and href and self.canonical is None:
                self.canonical = href
                self.canonical_line = self.getpos()[0]
            elif "alternate" in rel and a.get("hreflang") and href:
                self.alternates.setdefault(a["hreflang"].lower(), href)
        elif tag == "meta":
            name = a.get("name", "").lower()
            if name in ("robots", "googlebot"):
                self.robots += [t.strip().lower() for t in a.get("content", "").split(",")]
            elif a.get("http-equiv", "").lower() == "refresh":
                m = re.search(r"url\s*=\s*['\"]?([^'\";]+)", a.get("content", ""), re.I)
                if m and self.refresh is None:
                    self.refresh = m.group(1).strip()
        elif tag == "a":
            href = a.get("href", "").strip()
            if href:
                self.links.append(href)


def parse_html(text: str) -> HeadParser:
    parser = HeadParser()
    try:
        parser.feed(text)
        parser.close()
    except Exception:
        pass
    return parser


@dataclass
class Page:
    rel: str
    path: str
    canonical: str | None = None
    canonical_line: int | None = None
    alternates: dict[str, str] = field(default_factory=dict)
    robots: list[str] = field(default_factory=list)
    refresh: str | None = None


@dataclass
class Redirect:
    source: str
    dest: str
    status: int
    line: int


@dataclass
class HeaderRule:
    pattern: str
    headers: dict[str, str]
    line: int


@dataclass
class SitemapUrl:
    loc: str
    lastmod: str | None
    alternates: dict[str, str]
    file: str


@dataclass
class Site:
    root: Path
    pages: dict[str, Page] = field(default_factory=dict)
    redirects: list[Redirect] = field(default_factory=list)
    header_rules: list[HeaderRule] = field(default_factory=list)
    has_headers_file: bool = False
    robots_sitemaps: list[str] = field(default_factory=list)
    sitemap_urls: list[SitemapUrl] = field(default_factory=list)
    sitemap_errors: list[tuple[str, str]] = field(default_factory=list)
    sitemap_written: dict[str, float] = field(default_factory=dict)
    snapshot: dict | None = None
    host: str | None = None
    platform: str = "cloudflare-pages"

    def exists(self, rel: str) -> bool:
        return (self.root / rel).is_file()

    def page_at(self, path: str) -> Page | None:
        return self.pages.get(norm_path(path))

    def resolve(self, href: str, base_path: str = "/") -> str | None:
        """Site path a URL points to, or None when it leaves the site."""
        try:
            parts = urlsplit(urljoin("https://site.invalid" + base_path, href.strip()))
            host = norm_host(parts.hostname)
        except ValueError:
            return None
        if parts.scheme not in ("http", "https"):
            return None
        if host != "site.invalid" and self.host and host != self.host:
            return None
        return norm_path(parts.path)

    @property
    def sitemap_paths(self) -> set[str]:
        return {p for p in (self.resolve(u.loc) for u in self.sitemap_urls) if p}


def _read(path: Path) -> str:
    with path.open("rb") as handle:
        return handle.read(MAX_FILE_BYTES).decode("utf-8", errors="replace")


def _parse_redirects(text: str) -> list[Redirect]:
    rules = []
    for number, line in enumerate(text.splitlines(), 1):
        tokens = line.split()
        # A comment starts a token; "#" inside a destination is a fragment.
        for index, token in enumerate(tokens):
            if token.startswith("#"):
                tokens = tokens[:index]
                break
        if len(tokens) < 2:
            continue
        # Cloudflare Pages answers 302 when the rule carries no status.
        status = 302
        if len(tokens) >= 3 and tokens[2].rstrip("!").isdigit():
            status = int(tokens[2].rstrip("!"))
        rules.append(Redirect(tokens[0], tokens[1], status, number))
    return rules


def _parse_headers(text: str) -> list[HeaderRule]:
    rules: list[HeaderRule] = []
    for number, raw in enumerate(text.splitlines(), 1):
        if not raw.strip() or raw.strip().startswith("#"):
            continue
        if not raw[0].isspace():
            rules.append(HeaderRule(raw.strip(), {}, number))
        elif rules and ":" in raw:
            name, value = raw.strip().split(":", 1)
            name = name.strip().lower()
            # The same header may repeat inside a block; Cloudflare joins the values.
            rules[-1].headers[name] = ", ".join(filter(None, [rules[-1].headers.get(name), value.strip()]))
    return rules


def _parse_sitemap(site: Site, rel: str, seen: set[str]) -> None:
    if rel in seen or not site.exists(rel):
        return
    seen.add(rel)
    site.sitemap_written[rel] = (site.root / rel).stat().st_mtime
    try:
        tree = ET.fromstring((site.root / rel).read_bytes())
    except ET.ParseError as error:
        site.sitemap_errors.append((rel, str(error)))
        return
    if tree.tag == f"{SITEMAP_NS}sitemapindex":
        for loc in tree.iter(f"{SITEMAP_NS}loc"):
            child = urlsplit((loc.text or "").strip()).path.lstrip("/")
            if child and ".." not in child.split("/"):
                _parse_sitemap(site, child, seen)
        return
    for url in tree.iter(f"{SITEMAP_NS}url"):
        loc = (url.findtext(f"{SITEMAP_NS}loc") or "").strip()
        if not loc:
            continue
        lastmod = (url.findtext(f"{SITEMAP_NS}lastmod") or "").strip() or None
        alternates = {
            (link.get("hreflang") or "").lower(): link.get("href") or ""
            for link in url.findall(f"{XHTML_NS}link")
            if (link.get("rel") or "").lower() == "alternate" and link.get("hreflang")
        }
        site.sitemap_urls.append(SitemapUrl(loc, lastmod, alternates, rel))


def _guess_host(site: Site) -> str | None:
    hosts: Counter[str] = Counter()
    for url in [p.canonical for p in site.pages.values()] + [u.loc for u in site.sitemap_urls]:
        try:
            host = norm_host(urlsplit(url or "").hostname)
        except ValueError:
            continue
        if host:
            hosts[host] += 1
    return hosts.most_common(1)[0][0] if hosts else None


def load_site(root: Path, base_url: str | None = None, platform: str | None = None) -> Site:
    root = root.resolve()
    site = Site(root=root)

    snapshot_file = root / SNAPSHOT_FILE
    if snapshot_file.is_file():
        try:
            site.snapshot = json.loads(snapshot_file.read_text())
        except ValueError as error:
            raise SiteError(f"{SNAPSHOT_FILE} no es JSON válido ({error}); vuelve a guardar las páginas con --url") from error
        if not isinstance(site.snapshot, dict):
            raise SiteError(f"{SNAPSHOT_FILE} no tiene la forma esperada; vuelve a guardar las páginas con --url")
        site.platform = "server"
    if platform:
        site.platform = platform

    for file in sorted(root.rglob("*.html")):
        if not file.is_file() or file.is_symlink():
            continue
        rel = file.relative_to(root).as_posix()
        parsed = parse_html(_read(file))
        site.pages[norm_path(rel)] = Page(
            rel=rel,
            path=norm_path(rel),
            canonical=parsed.canonical,
            canonical_line=parsed.canonical_line,
            alternates=parsed.alternates,
            robots=parsed.robots,
            refresh=parsed.refresh,
        )

    if site.exists("_redirects"):
        site.redirects = _parse_redirects(_read(root / "_redirects"))
    if site.exists("_headers"):
        site.has_headers_file = True
        site.header_rules = _parse_headers(_read(root / "_headers"))
    if site.exists("robots.txt"):
        for line in _read(root / "robots.txt").splitlines():
            name, _, value = line.partition(":")
            if name.strip().lower() == "sitemap" and value.strip():
                site.robots_sitemaps.append(value.strip())

    seen: set[str] = set()
    for declared in site.robots_sitemaps:
        child = urlsplit(declared).path.lstrip("/")
        if ".." not in child.split("/"):
            _parse_sitemap(site, child, seen)
    for rel in DEFAULT_SITEMAPS:
        _parse_sitemap(site, rel, seen)

    site.host = norm_host(urlsplit(base_url).hostname) if base_url else _guess_host(site)
    return site
