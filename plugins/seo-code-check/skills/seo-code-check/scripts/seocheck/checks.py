"""Own checks. Each one is a pattern that already cost a Search Console error.

Every check is registered in CHECKS under its own id so the mutation test can
remove it and prove that a test case depends on it.
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

from urllib.parse import unquote, urljoin, urlsplit

from .site import Site

TEMPORARY = {302, 303, 307}
MAX_LISTED = 5


@dataclass
class Finding:
    rule: str
    check: str
    file: str
    what: str
    why: str
    fix: str
    line: int | None = None

    @property
    def location(self) -> str:
        return f"{self.file}:{self.line}" if self.line else self.file


@dataclass
class RootRedirect:
    dest: str
    status: int | None
    file: str
    line: int | None
    kind: str


def root_redirect(site: Site) -> RootRedirect | None:
    """How "/" answers: the server's real status, else _redirects, else a meta refresh stub."""
    if site.snapshot:
        root = site.snapshot.get("root", {})
        if 300 <= root.get("status", 0) < 400 and root.get("location"):
            dest = site.resolve(root["location"])
            return RootRedirect(dest, root["status"], "(respuesta de /)", None, "observed") if dest else None
    else:
        for rule in site.redirects:
            if rule.source == "/":
                dest = site.resolve(rule.dest)
                return RootRedirect(dest, rule.status, "_redirects", rule.line, "redirects") if dest else None
    home = site.page_at("/")
    if home and home.refresh:
        dest = site.resolve(home.refresh)
        if dest and dest != "/":
            return RootRedirect(dest, None, home.rel, None, "meta-refresh")
    return None


def _declared_official(site: Site, path: str) -> bool:
    if path in site.sitemap_paths:
        return True
    return any(
        page.canonical and site.resolve(page.canonical, page.path) == path for page in site.pages.values()
    )


def _listed(items: list[str]) -> str:
    shown = ", ".join(items[:MAX_LISTED])
    return shown + (f" y {len(items) - MAX_LISTED} más" if len(items) > MAX_LISTED else "")


WHY_P1 = (
    "Con un redirect temporal Google sigue indexando «/» y trata la dirección de destino, "
    "que el sitio declara como oficial, como duplicada."
)


def p1_redirects(site: Site) -> list[Finding]:
    root = root_redirect(site)
    if not root or root.kind != "redirects" or root.status not in TEMPORARY:
        return []
    if not _declared_official(site, root.dest):
        return []
    return [
        Finding(
            "P1", "P1.redirects", root.file,
            f"«/» redirige a {root.dest} con un {root.status} temporal.",
            WHY_P1,
            f"Cambia el estado a 301 en _redirects: «/ {root.dest} 301».",
            root.line,
        )
    ]


def p1_meta_refresh(site: Site) -> list[Finding]:
    root = root_redirect(site)
    if not root or root.kind != "meta-refresh" or not _declared_official(site, root.dest):
        return []
    return [
        Finding(
            "P1", "P1.meta-refresh", root.file,
            f"«/» responde 200 con una página de salto a {root.dest} por meta refresh.",
            "Google toma el nombre del sitio de la raíz del dominio; una página de salto no le da "
            "ninguna señal y compite con la dirección que el sitio declara como oficial.",
            f"Haz que «/» responda un redirect real: «/ {root.dest} 301» en _redirects (o en el servidor).",
        )
    ]


def p1_observed(site: Site) -> list[Finding]:
    root = root_redirect(site)
    if not root or root.kind != "observed" or root.status not in TEMPORARY:
        return []
    if not _declared_official(site, root.dest):
        return []
    return [
        Finding(
            "P1", "P1.observed", root.file,
            f"«/» respondió {root.status} (temporal) hacia {root.dest}.",
            WHY_P1,
            "Responde 301 o 308 desde el servidor para esa ruta.",
        )
    ]


def _pattern_matches(pattern: str, url: str) -> bool:
    regex = re.escape(pattern).replace(r"\*", ".*")
    regex = re.sub(r":[A-Za-z_]\w*", "[^./]+", regex)
    return re.fullmatch(regex, url) is not None


def _noindex_covers(site: Site, sample: str) -> bool:
    """`sample` carries the word "project"; a rule may name the real project instead of a placeholder."""
    for rule in site.header_rules:
        if not rule.pattern.startswith("http") or "noindex" not in rule.headers.get("x-robots-tag", "").lower():
            continue
        named = re.search(r"([a-z0-9-]+)\.pages\.dev", rule.pattern.lower())
        project = named.group(1) if named else "project"
        if _pattern_matches(rule.pattern.lower(), sample.replace("project", project)):
            return True
    return False


def _p2(site: Site, check: str, sample: str, label: str, rule_line: str) -> list[Finding]:
    if site.platform != "cloudflare-pages" or _noindex_covers(site, sample):
        return []
    return [
        Finding(
            "P2", check, "_headers",
            f"{label} «X-Robots-Tag: noindex»"
            + ("." if site.has_headers_file else " (no hay archivo _headers)."),
            "Cloudflare Pages sirve el mismo sitio en *.pages.dev; sin noindex Google puede "
            "indexar esa copia y la reporta como duplicada del dominio real.",
            f"Agrega a _headers el bloque «{rule_line}» con «X-Robots-Tag: noindex» "
            "(«:project» y «:version» se escriben tal cual: son comodines de Cloudflare).",
        )
    ]


def p2_pages_dev_alias(site: Site) -> list[Finding]:
    return _p2(
        site, "P2.pages-dev-alias", "https://project.pages.dev/any/page",
        "El alias de producción <proyecto>.pages.dev no lleva", "https://:project.pages.dev/*",
    )


def p2_pages_dev_previews(site: Site) -> list[Finding]:
    return _p2(
        site, "P2.pages-dev-previews", "https://abc123.project.pages.dev/any/page",
        "Los preview <versión>.<proyecto>.pages.dev no llevan", "https://:version.:project.pages.dev/*",
    )


WHY_P3 = (
    "Una dirección que no existe y responde 200 es un «soft 404»: Google la rastrea, "
    "la reporta en Search Console y gasta ahí el presupuesto de rastreo."
)


def p3_no_404_page(site: Site) -> list[Finding]:
    if site.platform != "cloudflare-pages" or site.exists("404.html"):
        return []
    return [
        Finding(
            "P3", "P3.no-404-page", "404.html",
            "No existe 404.html en la raíz del sitio compilado.",
            "Sin ese archivo Cloudflare Pages trata el sitio como SPA y responde 200 con la portada "
            "en cualquier dirección inexistente. " + WHY_P3,
            "Crea la página 404 (en Astro, src/pages/404.astro) para que el build emita 404.html.",
        )
    ]


def p3_soft_404(site: Site) -> list[Finding]:
    probe = (site.snapshot or {}).get("probe")
    if not probe or probe.get("status") in (404, 410):
        return []
    return [
        Finding(
            "P3", "P3.soft-404", "(respuesta del servidor)",
            f"Una dirección inventada ({probe.get('path')}) respondió {probe.get('status')} en vez de 404.",
            WHY_P3,
            "Haz que las rutas sin contenido respondan 404 (en Astro SSR: Astro.rewrite('/404') o "
            "«return new Response(null, {status: 404})»).",
        )
    ]


def p4_x_default(site: Site) -> list[Finding]:
    root = root_redirect(site)
    if not root:
        return []

    def wrong_default(alternates: dict[str, str], own: str | None) -> str | None:
        """x-default of a set of versions that includes the root target, when it points elsewhere."""
        href = alternates.get("x-default")
        if not href:
            return None
        versions = {site.resolve(v, own or "/") for k, v in alternates.items() if k != "x-default"} | {own}
        return href if root.dest in versions and site.resolve(href, own or "/") != root.dest else None

    declared = []
    pages = [(p, wrong_default(p.alternates, p.path)) for p in site.pages.values()]
    pages = sorted([(p, h) for p, h in pages if h], key=lambda item: item[0].path != root.dest)
    if pages:
        page, href = pages[0]
        lang = next((k for k, v in page.alternates.items() if k != "x-default" and v == href), None)
        same_template = sum(
            1 for other in site.pages.values()
            if lang and other is not page and other.alternates.get("x-default")
            and other.alternates.get(lang) == other.alternates["x-default"]
        )
        declared.append((page.rel, href, same_template))
    for url in site.sitemap_urls:
        href = wrong_default(url.alternates, site.resolve(url.loc))
        if href:
            declared.append((url.file, href, 0))
            break
    return [
        Finding(
            "P4", "P4.x-default", file,
            f"«/» redirige a {root.dest}, pero aquí x-default apunta a {href}."
            + (f" Otras {others} páginas declaran x-default en ese mismo idioma: sale de la plantilla." if others else ""),
            "El redirect de la raíz y x-default le dicen a Google cuál es la versión por omisión; "
            "si no coinciden, elige una por su cuenta y puede mostrar el idioma equivocado.",
            f"Que x-default apunte, en cada página, a la versión del idioma de {root.dest} "
            "(o cambia el destino de «/» a ese otro idioma): una sola versión por omisión en todo el sitio.",
        )
        for file, href, others in declared
    ]


def _home_paths(site: Site) -> set[str]:
    root = root_redirect(site)
    return {"/"} | ({root.dest} if root else set())


def p4_sitemap_canonical(site: Site) -> list[Finding]:
    home = _home_paths(site)
    mismatched = []
    for url in site.sitemap_urls:
        path = site.resolve(url.loc)
        page = site.page_at(path) if path else None
        if not page or not page.canonical:
            continue
        official = site.resolve(page.canonical, page.path)
        # A page that points at the home page is P5's finding; one cause, one line.
        if official and official != path and official not in home:
            mismatched.append(f"{path} (declara {official})")
    if not mismatched:
        return []
    return [
        Finding(
            "P4", "P4.sitemap-canonical", site.sitemap_urls[0].file,
            f"El sitemap lista direcciones que declaran otra como oficial: {_listed(mismatched)}.",
            "El sitemap dice «indexa esta» y la canónica dice «la oficial es otra»; Google las reporta "
            "como «Página alternativa con etiqueta canónica adecuada» y deja de confiar en el sitemap.",
            "Lista en el sitemap solo la dirección oficial, o corrige la canónica de esas páginas.",
        )
    ]


def _form(url: str, base: str | None = None) -> str | None:
    """The URL exactly as written (scheme, host, path), made absolute against `base`."""
    try:
        parts = urlsplit(urljoin(base, url.strip()) if base else url.strip())
        host = (parts.hostname or "").lower()
    except ValueError:
        return None
    return f"{parts.scheme}://{host}{unquote(parts.path) or '/'}"


def p4_sitemap_canonical_form(site: Site) -> list[Finding]:
    """Same page, written differently: www, http, trailing slash or .html. Google reports each one."""
    different = []
    for url in site.sitemap_urls:
        path = site.resolve(url.loc)
        page = site.page_at(path) if path else None
        if not page or not page.canonical or site.resolve(page.canonical, page.path) != path:
            continue
        # A relative canonical takes the scheme and host the page is served on: the ones the sitemap lists.
        listed, official = _form(url.loc), _form(page.canonical, url.loc)
        if listed and official and listed != official:
            different.append(f"{url.loc} (la página declara {page.canonical})")
    if not different:
        return []
    return [
        Finding(
            "P4", "P4.sitemap-canonical-form", site.sitemap_urls[0].file,
            f"El sitemap escribe {len(different)} dirección(es) de otra forma que su canónica: {_listed(different)}.",
            "Para Google «www» o no, http o https, con o sin barra final y con o sin «.html» son direcciones "
            "distintas: reporta la del sitemap como «Página alternativa con etiqueta canónica adecuada» o "
            "«Página con redirección».",
            "Escribe en el sitemap exactamente la misma dirección que declara la canónica (la que el servidor "
            "responde con 200 sin redirigir).",
        )
    ]


def p4_root_in_sitemap(site: Site) -> list[Finding]:
    root = root_redirect(site)
    if not root or not site.sitemap_urls:
        return []
    paths = site.sitemap_paths
    file = site.sitemap_urls[0].file
    why = (
        "Google reporta cada dirección del sitemap que redirige («Página con redirección») y "
        "espera encontrar ahí la dirección final."
    )
    findings = []
    if "/" in paths:
        findings.append(
            Finding(
                "P4", "P4.root-in-sitemap", file,
                f"El sitemap lista «/», que redirige a {root.dest}.",
                why, f"Quita «/» del sitemap y deja {root.dest}.",
            )
        )
    if root.dest not in paths:
        findings.append(
            Finding(
                "P4", "P4.root-in-sitemap", file,
                f"«/» redirige a {root.dest}, que no está en el sitemap.",
                why, f"Agrega {root.dest} al sitemap.",
            )
        )
    return findings


def p5_canonical_to_home(site: Site) -> list[Finding]:
    home = _home_paths(site)
    offenders = [
        page
        for page in site.pages.values()
        if page.path not in home
        and not page.refresh
        and page.rel != "404.html"
        and page.canonical
        and site.resolve(page.canonical, page.path) in home
    ]
    return [
        Finding(
            "P5", "P5.canonical-to-home", page.rel,
            f"Esta página no es la portada y la declara como su dirección oficial ({page.canonical}).",
            "Esa canónica le dice a Google «no me indexes, indexa la portada»: la página sale del índice.",
            "Cada página declara su propia dirección. Suele ser un valor por omisión en el layout: "
            "calcula la canónica desde la ruta de la página.",
            page.canonical_line,
        )
        for page in offenders
    ]


def _moment(value: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


WHY_P6 = (
    "Es la hora en que se generó el sitemap, no la del último cambio; cuando Google ve que lastmod "
    "no es confiable lo ignora en todo el sitio."
)
GENERATION_WINDOW = 600
SAME_BUILD_SECONDS = 60
SAME_DAY_MIN_PAGES = 10
# A date from git or a CMS has whole seconds, and one commit gives several pages the same one: only
# when it is this close to the file is it the generator's clock. `new Date()` carries milliseconds.
COMMIT_WINDOW = 90
_SUBSECOND = re.compile(r"\.\d*[1-9]")


def p6_lastmod_build_time(site: Site) -> list[Finding]:
    stamps = [u.lastmod for u in site.sitemap_urls if u.lastmod]
    # A date without time is also what a few pages really edited the same day look like.
    needed = 3 if all("T" in s for s in stamps) else SAME_DAY_MIN_PAGES
    if len(stamps) < needed or len(stamps) != len(site.sitemap_urls):
        return []
    moments = [_moment(s) for s in stamps]
    if None in moments or (max(moments) - min(moments)).total_seconds() > SAME_BUILD_SECONDS:
        return []
    written = site.sitemap_written.get(site.sitemap_urls[0].file)
    if needed == SAME_DAY_MIN_PAGES and written and abs(moments[0].timestamp() - written) > 2 * 86400:
        # An old shared day is a real date (a launch, a migration), not this build.
        return []
    return [
        Finding(
            "P6", "P6.lastmod-build-time", site.sitemap_urls[0].file,
            f"Las {len(stamps)} direcciones del sitemap tienen el mismo lastmod ({stamps[0]}).",
            WHY_P6,
            "Usa la fecha real de cada contenido o quita lastmod.",
        )
    ]


def p6_lastmod_generation_time(site: Site) -> list[Finding]:
    """Some pages carry real dates and the rest carry the moment the sitemap was written."""
    findings = []
    for file, written in site.sitemap_written.items():
        urls = [u for u in site.sitemap_urls if u.file == file]
        # Date-only values cannot be told apart from a page really edited that day.
        recent = sorted(
            (
                (m.timestamp(), u) for u in urls
                if u.lastmod and "T" in u.lastmod and (m := _moment(u.lastmod))
                and abs(m.timestamp() - written) <= (GENERATION_WINDOW if _SUBSECOND.search(u.lastmod) else COMMIT_WINDOW)
            ),
            key=lambda pair: pair[0],
        )
        # Pages stamped by the same run are seconds apart; real recent edits are not.
        fresh: list = []
        for start in range(len(recent)):
            group = [u for stamp, u in recent[start:] if stamp - recent[start][0] <= SAME_BUILD_SECONDS]
            fresh = max(fresh, group, key=len)
        if len(fresh) < 3 or len(fresh) == len(urls):
            continue
        findings.append(
            Finding(
                "P6", "P6.lastmod-generation-time", file,
                f"{len(fresh)} de las {len(urls)} direcciones del sitemap llevan como lastmod el momento "
                f"en que se generó: {_listed([u.loc for u in fresh])}.",
                WHY_P6,
                "Quita lastmod de las páginas que no tienen fecha real de cambio (suele ser un "
                "«new Date()» en la plantilla del sitemap para las páginas fijas).",
            )
        )
    return findings


def p7_sitemap_malformed(site: Site) -> list[Finding]:
    return [
        Finding(
            "P7", "P7.sitemap-malformed", file,
            f"El sitemap no es XML válido: {error}. Lo que lista no se pudo revisar (fechas, canónicas, enlaces).",
            "Google lo rechaza completo («No se ha podido leer el sitemap») y no descubre las direcciones.",
            "Corrige la plantilla que lo genera; suele ser una etiqueta sin cerrar o un «&» sin escapar.",
        )
        for file, error in site.sitemap_errors
    ]


def p8_broken_link(site: Site) -> list[Finding]:
    responses = (site.snapshot or {}).get("responses", {})
    broken = [
        f"{path} (desde {record['from']})"
        for path, record in responses.items()
        if record.get("status") in (404, 410) and record.get("from")
    ]
    if not broken:
        return []
    return [
        Finding(
            "P8", "P8.broken-link", "(respuesta del servidor)",
            f"{len(broken)} dirección(es) que el propio sitio enlaza o lista en su sitemap respondieron 404: "
            f"{_listed(broken)}.",
            "Google sigue cada enlace interno y cada dirección del sitemap; las que no existen salen en "
            "Search Console como «No se ha encontrado (404)» y la página a la que debían llevar no recibe el enlace.",
            "Corrige el href en la página que enlaza (suele ser una ruta vieja como «pagina.html»), "
            "o quita la dirección del sitemap.",
        )
    ]


def p8_server_error(site: Site) -> list[Finding]:
    responses = (site.snapshot or {}).get("responses", {})
    failed = [
        f"{path} ({record['status']}, desde {record['from']})"
        for path, record in responses.items()
        if isinstance(record.get("status"), int) and record["status"] >= 500 and record.get("from")
    ]
    if not failed:
        return []
    return [
        Finding(
            "P8", "P8.server-error", "(respuesta del servidor)",
            f"{len(failed)} dirección(es) que el propio sitio enlaza o lista en su sitemap respondieron con "
            f"error del servidor: {_listed(failed)}. Esas páginas no se revisaron.",
            "Google reporta cada una como «Error del servidor (5xx)» y baja el ritmo de rastreo de todo el sitio.",
            "Si la dirección no debería existir, corrige el enlace y haz que la ruta responda 404; si debería "
            "existir, arregla la página. Si falla solo porque el servidor local corre con datos simulados, "
            "levántalo con datos parecidos a los reales.",
        )
    ]


Check = Callable[[Site], list[Finding]]

CHECKS: dict[str, Check] = {
    "P1.redirects": p1_redirects,
    "P1.meta-refresh": p1_meta_refresh,
    "P1.observed": p1_observed,
    "P2.pages-dev-alias": p2_pages_dev_alias,
    "P2.pages-dev-previews": p2_pages_dev_previews,
    "P3.no-404-page": p3_no_404_page,
    "P3.soft-404": p3_soft_404,
    "P4.x-default": p4_x_default,
    "P4.sitemap-canonical": p4_sitemap_canonical,
    "P4.sitemap-canonical-form": p4_sitemap_canonical_form,
    "P4.root-in-sitemap": p4_root_in_sitemap,
    "P5.canonical-to-home": p5_canonical_to_home,
    "P6.lastmod-build-time": p6_lastmod_build_time,
    "P6.lastmod-generation-time": p6_lastmod_generation_time,
    "P7.sitemap-malformed": p7_sitemap_malformed,
    "P8.broken-link": p8_broken_link,
    "P8.server-error": p8_server_error,
}


def run_checks(site: Site, checks: dict[str, Check] | None = None) -> list[Finding]:
    findings: list[Finding] = []
    for check in (CHECKS if checks is None else checks).values():
        findings += check(site)
    return findings


def matches(finding: Finding, rule: str, file_glob: str | None) -> bool:
    if rule not in (finding.rule, finding.check):
        return False
    return file_glob is None or fnmatch.fnmatch(finding.file, file_glob)
