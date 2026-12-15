"""Command line: exit 0 when clean, 1 with findings, 2 when the check itself could not run."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import engine
from .checks import CHECKS, Finding, matches, run_checks
from .config import Config, ConfigError, find_config, load_config
from .site import SiteError, load_site
from .snapshot import SnapshotError, take_snapshot

EXIT_CLEAN, EXIT_FINDINGS, EXIT_ERROR = 0, 1, 2


MAX_FIELD = 700


def clean(text: str) -> str:
    """Text taken from the site or the engine must not be able to forge or recolor report lines."""
    text = "".join(" " if unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp") else ch for ch in str(text))
    return text if len(text) <= MAX_FIELD else text[:MAX_FIELD] + "…"


def known_rules() -> set[str]:
    own = set(CHECKS) | {name.split(".")[0] for name in CHECKS}
    structured = {f"SEO00232.{kind}" for kind in engine.STRUCTURED_DATA_TYPES}
    return own | set(engine.ENGINE_RULES) | structured


@dataclass
class Result:
    target: str
    pages: int
    platform: str
    findings: list[Finding] = field(default_factory=list)
    silenced: list[tuple[Finding, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    engine_ran: bool = False


def review(
    site_dir: Path,
    config: Config | None = None,
    use_engine: bool = True,
    platform: str | None = None,
    checks=None,
    engine_issues: list[dict] | None = None,
    engine_rules: tuple[str, ...] = engine.ENGINE_RULES,
    engine_types: tuple[str, ...] = engine.STRUCTURED_DATA_TYPES,
) -> Result:
    config = config or Config()
    site = load_site(site_dir, config.base_url, platform or config.platform)
    result = Result(str(site_dir), len(site.pages), site.platform)
    own = run_checks(site, checks)
    found = list(own)

    if site.platform != "cloudflare-pages":
        result.notes.append(
            "P2 y P3.no-404-page no se revisaron: aplican a un sitio estático en Cloudflare Pages "
            f"y este se revisó como «{site.platform}»."
        )
    if not site.snapshot:
        result.notes.append(
            "P8 (enlaces internos que dan 404) no se revisó: solo corre con --url, contra el sitio servido."
        )
    failed = sorted(
        path for path, record in ((site.snapshot or {}).get("responses") or {}).items()
        if isinstance(record, dict) and isinstance(record.get("status"), int) and record["status"] >= 500
        and not record.get("from")
    )
    if failed:
        result.notes.append(
            f"{len(failed)} dirección(es) respondieron con error del servidor (5xx) y NO se revisaron: "
            + ", ".join(failed[:5]) + (f" y {len(failed) - 5} más" if len(failed) > 5 else "")
            + ". Arregla esa respuesta y vuelve a correr."
        )
    if site.snapshot and site.snapshot.get("truncated"):
        result.notes.append("El guardado de páginas llegó al límite: hay páginas sin revisar.")

    if use_engine:
        try:
            issues = engine.run_raw(site_dir) if engine_issues is None else engine_issues
            found += engine.drop_covered_by_own(engine.filter_issues(issues, engine_rules, engine_types), own)
            result.engine_ran = True
            redirect_stubs = {p.rel for p in site.pages.values() if p.refresh}
            tiny = [rel for rel in engine.skipped_pages(site_dir) if rel not in redirect_stubs]
            if tiny:
                result.notes.append(
                    f"El motor no revisa HTML de menos de {engine.MIN_ENGINE_BYTES} bytes; quedaron fuera: "
                    + ", ".join(tiny[:5]) + (f" y {len(tiny) - 5} más" if len(tiny) > 5 else "") + "."
                )
        except engine.EngineUnavailable as error:
            result.notes.append(
                f"SIN MOTOR ({error}): solo corrieron las comprobaciones propias. NO se revisaron los datos "
                "estructurados (SEO00232), las canónicas duplicadas (SEO00094) ni el sitemap (SEO01158, SEO01155)."
            )
    else:
        result.notes.append("Motor apagado con --no-engine: solo corrieron las comprobaciones propias.")

    for finding in found:
        for name in ("file", "what", "why", "fix"):
            setattr(finding, name, clean(getattr(finding, name)))
        exception = next((e for e in config.ignore if matches(finding, e.rule, e.file)), None)
        if exception:
            exception.used = True
            result.silenced.append((finding, exception.reason))
        else:
            result.findings.append(finding)
    for exception in config.ignore:
        if not exception.used:
            result.notes.append(f"La excepción de {exception.rule} ya no hace falta: no silenció nada. Quítala.")
    result.notes = [clean(note) for note in result.notes]
    return result


def render_text(result: Result) -> str:
    motor = f"motor {engine.PACKAGE}@{engine.VERSION} en Docker sin red" if result.engine_ran else "sin motor"
    lines = [f"seo-code-check · {result.target} · {result.pages} páginas · {result.platform} · {motor}"]
    for note in result.notes:
        lines.append(f"  nota: {note}")
    lines.append("")
    if not result.findings:
        lines.append("LIMPIO: 0 hallazgos.")
    else:
        lines.append(f"{len(result.findings)} hallazgo(s):")
    for finding in result.findings:
        lines += [
            "",
            f"[{finding.check}] {finding.location}",
            f"  Qué:       {finding.what}",
            f"  Por qué:   {finding.why}",
            f"  Corregir:  {finding.fix}",
        ]
    if result.silenced:
        lines += ["", f"{len(result.silenced)} silenciado(s) por excepción declarada:"]
        for finding, reason in result.silenced:
            lines.append(f"  [{finding.check}] {finding.location} · motivo: {reason}")
    return "\n".join(lines) + "\n"


def render_json(result: Result) -> str:
    return json.dumps(
        {
            "target": result.target,
            "pages": result.pages,
            "platform": result.platform,
            "engineRan": result.engine_ran,
            "clean": not result.findings,
            "findings": [asdict(f) for f in result.findings],
            "silenced": [{**asdict(f), "reason": reason} for f, reason in result.silenced],
            "notes": result.notes,
        },
        ensure_ascii=False,
        indent=2,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="seo_check.py",
        description="Revisa un sitio compilado antes de publicarlo. Sale con 0 si está limpio y con 1 si hay hallazgos.",
    )
    parser.add_argument("site", nargs="?", help="carpeta compilada del sitio (dist)")
    parser.add_argument("--url", help="dirección local de un sitio que se genera en el servidor (http://127.0.0.1:4321)")
    parser.add_argument("--keep", help="con --url: carpeta donde dejar las páginas guardadas")
    parser.add_argument("--config", help="archivo de excepciones (por omisión busca seo-code-check.json junto a dist)")
    parser.add_argument("--platform", choices=("cloudflare-pages", "server", "other"))
    parser.add_argument("--no-engine", action="store_true", help="correr solo las comprobaciones propias")
    parser.add_argument("--require-engine", action="store_true", help="fallar (2) si el motor en Docker no puede correr")
    parser.add_argument("--json", action="store_true", help="salida en JSON")
    args = parser.parse_args(argv)

    if bool(args.site) == bool(args.url):
        parser.error("indica la carpeta compilada o --url, una de las dos")

    try:
        with tempfile.TemporaryDirectory(prefix="seo-code-check-pages-") as scratch:
            if args.url:
                site_dir = Path(args.keep) if args.keep else Path(scratch)
                take_snapshot(args.url, site_dir)
                config_anchor = Path.cwd() / "dist"
            else:
                site_dir = Path(args.site)
                if not site_dir.is_dir():
                    print(f"error: {args.site} no es una carpeta", file=sys.stderr)
                    return EXIT_ERROR
                config_anchor = site_dir
            config = load_config(find_config(config_anchor, args.config), known_rules())
            result = review(site_dir, config, use_engine=not args.no_engine, platform=args.platform)
            if args.url:
                result.target = args.url
    except (ConfigError, SnapshotError, SiteError, engine.EngineError) as error:
        print(f"error: {clean(error)}", file=sys.stderr)
        return EXIT_ERROR
    except Exception as error:  # a crash must never look like "findings" (1) or "clean" (0)
        print(f"error: el revisor falló y no revisó nada ({type(error).__name__}: {clean(error)})", file=sys.stderr)
        return EXIT_ERROR

    if result.pages == 0:
        print(f"error: no hay ningún .html en {result.target}; ¿es la carpeta compilada?", file=sys.stderr)
        return EXIT_ERROR
    print(render_json(result) if args.json else render_text(result), end="" if not args.json else "\n")
    if args.require_engine and not result.engine_ran:
        print("error: se pidió --require-engine y el motor no corrió", file=sys.stderr)
        return EXIT_ERROR
    return EXIT_FINDINGS if result.findings else EXIT_CLEAN
