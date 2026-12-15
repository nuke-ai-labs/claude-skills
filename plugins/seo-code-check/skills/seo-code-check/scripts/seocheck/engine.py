"""Runs the pinned third-party checker inside Docker and keeps only the chosen rules.

The package is untrusted: it runs without network, without capabilities, on a
read-only mount of the site. Only the issues of the rules in ENGINE_RULES are
kept, and the pieces of them that reach the report (a label, page paths) are
cleaned of control characters and cut by the CLI like every other finding.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .checks import Finding

ENGINE_DIR = Path(__file__).resolve().parents[2] / "engine"
PACKAGE = "@capgo/seo-checker"
VERSION = "0.0.13"
INTEGRITY = "sha512-A5Een5f10LwSYOdf8ivRe9z7rtH1HlFIMUYX4YyYeaMY46aYe5Qu5RiA9leJMYHOg1cNvUDGZ/7P8TuHGyQSiA=="
CLI = f"/engine/node_modules/{PACKAGE}/dist/cli.js"

STRUCTURED_DATA_TYPES = ("Product", "Offer", "Event")
ENGINE_RULES = ("SEO00232", "SEO00094", "SEO01158", "SEO01155")


class EngineUnavailable(Exception):
    """Docker is not there: the caller reports it and runs the own checks only."""


class EngineError(Exception):
    """Docker is there but the engine failed: never report that as a clean site."""


def _docker(*args: str, timeout: int = 600) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise EngineError(f"docker {args[0]} no terminó en {timeout} s") from error


def _check_lock() -> None:
    lock = json.loads((ENGINE_DIR / "package-lock.json").read_text())
    entry = lock.get("packages", {}).get(f"node_modules/{PACKAGE}", {})
    if entry.get("version") != VERSION or entry.get("integrity") != INTEGRITY:
        raise EngineError(
            f"engine/package-lock.json no trae {PACKAGE}@{VERSION} con el hash esperado; no se construye."
        )


def image_tag() -> str:
    digest = hashlib.sha256()
    for name in ("Dockerfile", "package.json", "package-lock.json"):
        digest.update((ENGINE_DIR / name).read_bytes())
    return f"seo-code-check-engine:{VERSION}-{digest.hexdigest()[:12]}"


def ensure_image() -> str:
    if shutil.which("docker") is None:
        raise EngineUnavailable("no se encontró el comando docker")
    try:
        if _docker("info", "--format", "{{.ServerVersion}}", timeout=20).returncode != 0:
            raise EngineUnavailable("docker está instalado pero no responde")
    except EngineError as error:
        raise EngineUnavailable("docker no respondió a tiempo") from error
    tag = image_tag()
    if _docker("image", "inspect", tag, timeout=30).returncode == 0:
        return tag
    _check_lock()
    built = _docker("build", "--quiet", "--tag", tag, str(ENGINE_DIR))
    if built.returncode != 0:
        raise EngineError("no se pudo construir la imagen del motor:\n" + built.stderr[-800:])
    return tag


def run_raw(site_dir: Path) -> list[dict]:
    """Every issue the engine reports for the folder, unfiltered."""
    tag = ensure_image()
    if ":" in str(site_dir.resolve()):
        raise EngineError(f"la ruta {site_dir} lleva «:» y Docker no puede montarla; copia el sitio a otra carpeta")
    with tempfile.TemporaryDirectory(prefix="seo-code-check-") as out:
        os.chmod(out, 0o700)
        (Path(out) / "config.json").write_text(
            json.dumps({"distPath": "/site", "baseUrl": "https://site.invalid", "languages": ["en"]})
        )
        run = _docker(
            "run", "--rm",
            "--network", "none",
            "--read-only", "--tmpfs", "/tmp",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--memory", "1g", "--pids-limit", "256",
            "--user", f"{os.getuid()}:{os.getgid()}",
            "--env", "HOME=/tmp",
            "--volume", f"{site_dir.resolve()}:/site:ro",
            "--volume", f"{out}:/out",
            "--workdir", "/tmp",
            tag,
            "node", CLI, "--dist", "/site", "--config", "/out/config.json",
            "--output", "json", "--report", "/out/report.json",
            timeout=300,
        )
        report = Path(out) / "report.json"
        if not report.is_file():
            raise EngineError(f"el motor no dejó reporte (salida {run.returncode}):\n{run.stderr[-800:]}")
        try:
            return json.loads(report.read_text())["issues"]
        except (ValueError, KeyError) as error:
            raise EngineError(f"reporte del motor ilegible: {error}") from error


MIN_ENGINE_BYTES = 500


def skipped_pages(site_dir: Path) -> list[str]:
    """The engine silently ignores HTML files under 500 bytes; say which ones so a clean run is not misread."""
    return sorted(
        file.relative_to(site_dir).as_posix()
        for file in site_dir.rglob("*.html")
        if file.is_file() and file.stat().st_size < MIN_ENGINE_BYTES
    )


def _label(issue: dict) -> str:
    return str(issue.get("element") or "")[:120]


def _structured_data(issue: dict, types: tuple[str, ...]) -> Finding | None:
    label = _label(issue)
    kind = label.split(":", 1)[0]
    if kind not in types:
        return None
    return Finding(
        "SEO00232", f"SEO00232.{kind}", issue.get("relativePath") or "?",
        f"Datos estructurados incompletos en {kind}: {label.split(':', 1)[-1].strip().replace('missing ', 'falta ')}.",
        "Sin ese campo Google no muestra el resultado enriquecido (precio, fecha, lugar) y lo "
        "reporta como error en Search Console.",
        "Completa el campo en el JSON-LD, o quita el bloque si la página no es eso (suele venir anidado "
        "en otro: «makesOffer», «itemOffered», «event»; si la página no vende ni anuncia nada, se quita).",
    )


def _duplicate_canonical(issue: dict) -> list[Finding]:
    listed = issue.get("relativePath") or "?"
    # 404.html answers 404 and is never indexed, so what it declares cannot duplicate anything.
    pages = [p.strip() for p in listed.split(",") if p.strip() != "404.html"]
    if "more)" not in listed and len(pages) < 2:
        return []
    # One finding per page, so that an exception for one file leaves the others reported.
    return [
        Finding(
            "SEO00094", "SEO00094", page.split(" (+")[0],
            f"Esta página declara la misma dirección oficial ({_label(issue)}) que otras: "
            f"{re.sub(r'[(][+](\d+) more[)]', r'(y \1 más que el motor no nombra)', listed)}.",
            "Google indexa una sola y descarta las demás como duplicadas.",
            "Cada página declara su propia dirección como canónica.",
        )
        for page in pages
    ]


def _no_sitemap(issue: dict) -> Finding:
    return Finding(
        "SEO01158", "SEO01158", "sitemap.xml",
        "El sitio compilado no trae sitemap.",
        "Sin sitemap Google solo descubre lo que alcanza por enlaces y tarda más en ver páginas nuevas.",
        "Genera sitemap.xml en el build (en Astro: @astrojs/sitemap o una ruta sitemap.xml.ts).",
    )


def _sitemap_unannounced(issue: dict) -> Finding:
    return Finding(
        "SEO01155", "SEO01155", "robots.txt",
        "robots.txt no anuncia el sitemap.",
        "Es la única forma de que los buscadores lo encuentren sin que alguien lo dé de alta a mano.",
        "Agrega a robots.txt la línea «Sitemap: https://<dominio>/sitemap.xml».",
    )


def filter_issues(
    issues: list[dict],
    rules: tuple[str, ...] = ENGINE_RULES,
    types: tuple[str, ...] = STRUCTURED_DATA_TYPES,
) -> list[Finding]:
    findings: list[Finding] = []
    seen: set[tuple[str, str, str]] = set()
    for issue in issues:
        rule = issue.get("ruleId")
        if rule not in rules:
            continue
        if rule == "SEO00232":
            found = [_structured_data(issue, types)]
        elif rule == "SEO00094":
            found = _duplicate_canonical(issue)
        elif rule == "SEO01158":
            found = [_no_sitemap(issue)]
        else:
            found = [_sitemap_unannounced(issue)]
        for finding in found:
            if finding and (finding.check, finding.file, finding.what) not in seen:
                seen.add((finding.check, finding.file, finding.what))
                findings.append(finding)
    return _one_per_block(findings)


def _one_per_block(findings: list[Finding]) -> list[Finding]:
    """The engine reports each missing field on its own; one block of a page is one thing to fix."""
    merged: dict[tuple[str, str], Finding] = {}
    out: list[Finding] = []
    for finding in findings:
        key = (finding.check, finding.file)
        if finding.rule == "SEO00232" and key in merged:
            first = merged[key]
            first.what = first.what.rstrip(".") + ", " + finding.what.split(": ", 1)[-1]
            continue
        if finding.rule == "SEO00232":
            merged[key] = finding
        out.append(finding)
    return out


def drop_covered_by_own(engine: list[Finding], own: list[Finding]) -> list[Finding]:
    """P5 names the pages and the cause; the engine's duplicate-canonical line for the same pages adds nothing."""
    p5_pages = {f.file for f in own if f.rule == "P5"}
    kept = []
    for finding in engine:
        if finding.rule == "SEO00094" and p5_pages:
            named = finding.what.rsplit(":", 1)[-1].rstrip(".").split(",")
            others = [p.split(" (")[0].strip() for p in named]
            others = [p for p in others if p not in ("index.html", "404.html")]
            # The pages P5 already names, and the home they all point at, are the same defect.
            if finding.file in p5_pages or (others and all(p in p5_pages for p in others)):
                continue
        kept.append(finding)
    return kept
