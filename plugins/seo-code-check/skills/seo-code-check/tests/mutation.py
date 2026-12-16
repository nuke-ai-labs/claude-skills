#!/usr/bin/env python3
"""Mutation test: break the reviewer on purpose and confirm the test cases notice.

Removes each own check, each engine rule and each structured-data type, one at
a time, and reruns the cases. Then edits a copy of the code to break what the
command promises (exit codes, exceptions need a reason, saying so when Docker
is missing) and reruns the behaviour tests there. A mutation that leaves every
test green means that piece is not really tested: exit 1.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

import run  # noqa: E402
from seocheck import engine  # noqa: E402
from seocheck.checks import CHECKS  # noqa: E402

CODE_MUTATIONS = [
    ("los hallazgos ya no cambian la salida", "scripts/seocheck/cli.py",
     "return EXIT_FINDINGS if result.findings else EXIT_CLEAN", "return EXIT_CLEAN"),
    ("una excepción ya no necesita motivo", "scripts/seocheck/config.py",
     "if not isinstance(reason, str) or len(reason.strip()) < MIN_REASON:", "if False:"),
    ("un «n/a» cuenta como motivo", "scripts/seocheck/config.py", "MIN_REASON = 20", "MIN_REASON = 1"),
    ("excepción para una regla inexistente", "scripts/seocheck/config.py",
     "if rule not in known_rules:", "if False:"),
    ("las excepciones no se aplican", "scripts/seocheck/cli.py",
     "exception = next((e for e in config.ignore if matches(finding, e.rule, e.file)), None)", "exception = None"),
    ("no se avisa que falta Docker", "scripts/seocheck/cli.py", 'f"SIN MOTOR ({error}): ', 'f"({error}): '),
    ("--require-engine no hace nada", "scripts/seocheck/cli.py",
     "if args.require_engine and not result.engine_ran:", "if False:"),
    ("una carpeta vacía sale limpia", "scripts/seocheck/cli.py", "if result.pages == 0:", "if False:"),
    ("no se avisa de excepciones que sobran", "scripts/seocheck/cli.py", "if not exception.used:", "if False:"),
    ("no se avisa de lo que no se revisó", "scripts/seocheck/cli.py",
     'if site.platform != "cloudflare-pages":', "if False:"),
    ("no se avisa de las páginas con error 5xx", "scripts/seocheck/cli.py", "if failed:", "if False:"),
    ("la excepción con «file» silencia toda la regla", "scripts/seocheck/checks.py",
     "return file_glob is None or fnmatch.fnmatch(finding.file, file_glob)", "return True"),
    ("el texto del sitio llega al reporte sin limpiar", "scripts/seocheck/cli.py",
     'text = "".join(" " if unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp") else ch for ch in str(text))',
     "text = str(text)"),
    ("un fallo del motor se reporta como «sin motor»", "scripts/seocheck/cli.py",
     "except engine.EngineUnavailable as error:", "except (engine.EngineUnavailable, engine.EngineError) as error:"),
    ("--keep acepta una carpeta con archivos viejos", "scripts/seocheck/snapshot.py",
     "if out.is_symlink() or (out.exists() and (not out.is_dir() or any(out.iterdir()))):", "if False:"),
    ("--url acepta direcciones link-local", "scripts/seocheck/snapshot.py",
     "local = address.is_loopback or (address.is_private and not address.is_link_local)",
     "local = address.is_loopback or address.is_private"),
    ("cualquier destino cuenta como dirección oficial", "scripts/seocheck/checks.py",
     "    if path in site.sitemap_paths:\n        return True", "    return True", "P1-root-temporary-not-official"),
    ("no se quita el duplicado que P5 ya explica", "scripts/seocheck/engine.py",
     "if finding.file in p5_pages or (others and all(p in p5_pages for p in others)):", "if False:", "SEO00094"),
    ("404.html cuenta como canónica duplicada", "scripts/seocheck/engine.py",
     'if p.strip() != "404.html"', "if True", "SEO00094"),
    ("«#» en un destino de _redirects corta la regla", "scripts/seocheck/site.py",
     '            if token.startswith("#"):', '            if "#" in token:', "P1-root-temporary-redirect"),
    ("encabezado repetido en _headers pisa al anterior", "scripts/seocheck/site.py",
     'rules[-1].headers[name] = ", ".join(filter(None, [rules[-1].headers.get(name), value.strip()]))',
     "rules[-1].headers[name] = value.strip()", "P2-preview-noindex"),
    ("el original en otro dominio cuenta como sitio propio", "scripts/seocheck/snapshot.py",
     "if parsed.canonical and path in landing:", "if parsed.canonical:", "P8-broken-link-server"),
    ("la canónica de la portada no dice cuál es el dominio", "scripts/seocheck/snapshot.py",
     "if parsed.canonical and path in landing:", "if False:", "P8-broken-link-server"),
    ("no se sigue el redirect de la portada para saber el dominio", "scripts/seocheck/snapshot.py",
     "            if path in landing:", "            if False:", "P8-broken-link-server"),
    ("--url no lee los sitemaps hijos de un índice", "scripts/seocheck/snapshot.py",
     "                sitemaps.append(parts.path.lstrip(\"/\"))", "                pass", "P6-sitemap-index-server"),
    ("--url acepta 0.0.0.0", "scripts/seocheck/snapshot.py", "if not local or address.is_unspecified:", "if not local:"),
    ("el texto largo del sitio no se corta", "scripts/seocheck/cli.py",
     "return text if len(text) <= MAX_FIELD else text[:MAX_FIELD] + \"…\"", "return text"),
    ("--url no sigue la línea Sitemap de robots.txt", "scripts/seocheck/snapshot.py",
     "                sitemaps.appendleft(urlsplit(value.strip()).path.lstrip(\"/\"))", "                pass",
     "P6-sitemap-index-server"),
    ("no se lee el sitemap que anuncia robots.txt", "scripts/seocheck/site.py",
     "    for declared in site.robots_sitemaps:", "    for declared in []:", "P6-sitemap-index-server"),
    ("todas las fechas «ahora» dan dos hallazgos", "scripts/seocheck/checks.py",
     "if len(fresh) < 3 or len(fresh) == len(urls):", "if len(fresh) < 3:", "P6-sitemap-lastmod"),
    ("fechas recientes reales cuentan como hora de generación", "scripts/seocheck/checks.py",
     "group = [u for stamp, u in recent[start:] if stamp - recent[start][0] <= SAME_BUILD_SECONDS]",
     "group = [u for stamp, u in recent[start:]]", "P6-sitemap-lastmod"),
    ("tres páginas del mismo día sin hora cuentan como compilación", "scripts/seocheck/checks.py",
     "SAME_DAY_MIN_PAGES = 10", "SAME_DAY_MIN_PAGES = 3", "P6-sitemap-lastmod"),
    ("canónica relativa comparada sin el dominio del sitemap", "scripts/seocheck/checks.py",
     "listed, official = _form(url.loc), _form(page.canonical, url.loc)",
     "listed, official = _form(url.loc), _form(page.canonical, 'https://example.com/')", "P4-sitemap-canonical-form"),
    ("rutas codificadas y sin codificar son páginas distintas", "scripts/seocheck/site.py",
     'path = unquote(path.split("#", 1)[0].split("?", 1)[0])', 'path = path.split("#", 1)[0].split("?", 1)[0]',
     "P4-sitemap-canonical"),
    ("enlaces con acentos o espacios tumban --url", "scripts/seocheck/snapshot.py",
     "target = self.base + quote(path, safe=\"/%:@!$&'()*+,;=~-._\")", "target = self.base + path", "P8-broken-link-server"),
    ("--url vuelve a codificar un enlace ya codificado", "scripts/seocheck/snapshot.py",
     "target = self.base + quote(path, safe=\"/%:@!$&'()*+,;=~-._\")",
     "target = self.base + quote(path, safe=\"/:@!$&'()*+,;=~-._\")", "P8-broken-link-server"),
    ("una fecha de commit reciente cuenta como hora de generación", "scripts/seocheck/checks.py",
     "COMMIT_WINDOW = 90", "COMMIT_WINDOW = 600", "P6-sitemap-lastmod"),
    ("una fecha de segundos enteros nunca cuenta como hora de generación", "scripts/seocheck/checks.py",
     "COMMIT_WINDOW = 90", "COMMIT_WINDOW = 1", "P6-sitemap-lastmod"),
    ("la misma página escrita de dos formas se pide dos veces", "scripts/seocheck/snapshot.py",
     "        same = _decoded(path)", "        same = path"),
    ("«%3F» y «%2F» cuentan como «?» y «/» al rastrear", "scripts/seocheck/snapshot.py",
     "part if _KEPT_ESCAPES.fullmatch(part) else unquote(part, errors=\"strict\")", "unquote(part)"),
    ("un sitemap generado minutos antes ya no se reconoce", "scripts/seocheck/checks.py",
     "GENERATION_WINDOW = 600", "GENERATION_WINDOW = 90", "P6-sitemap-lastmod"),
    ("un mismo día antiguo sin hora cuenta como compilación", "scripts/seocheck/checks.py",
     "> 2 * 86400:", "> 10 ** 12:", "P6-sitemap-lastmod"),
    ("diez páginas del mismo día de hoy ya no se marcan", "scripts/seocheck/checks.py",
     "SAME_DAY_MIN_PAGES = 10", "SAME_DAY_MIN_PAGES = 11", "P6-sitemap-lastmod"),
    ("«(+N more)» se queda en el nombre del archivo", "scripts/seocheck/engine.py",
     'page.split(" (+")[0]', "page", "behaviour/dup"),
    ("no se quita el duplicado cuando el motor corta la lista", "scripts/seocheck/engine.py",
     'others = [p.split(" (")[0].strip() for p in named]', "others = [p.strip() for p in named]", "behaviour/dup"),
    ("canónica duplicada vuelve a ser un solo hallazgo", "scripts/seocheck/engine.py",
     "        for page in pages\n    ]", "        for page in pages[:1]\n    ]", "behaviour/exception-with-file"),
    ("lastmod se compara por minuto de reloj", "scripts/seocheck/checks.py",
     "SAME_BUILD_SECONDS = 60", "SAME_BUILD_SECONDS = 0.05", "P6-sitemap-lastmod"),
]


def killed_by(outcomes: list[run.Outcome]) -> list[str]:
    return [o.name for o in outcomes if not o.ok and not o.skipped]


def report(label: str, killers: list[str]) -> bool:
    if killers:
        shown = ", ".join(killers[:3]) + (f" y {len(killers) - 3} más" if len(killers) > 3 else "")
        print(f"detectada   {label:44} ← {shown}")
    else:
        print(f"SOBREVIVE   {label:44} ningún caso se puso rojo")
    return bool(killers)


def main() -> int:
    with_docker = run.docker_available()
    baseline = run.run_all(with_docker=with_docker, behaviour=False)
    if killed_by(baseline):
        print("Los casos ya fallan sin mutar nada; corre primero tests/run.py.")
        return 1

    results = []
    for check in CHECKS:
        mutated = {name: fn for name, fn in CHECKS.items() if name != check}
        outcomes = run.run_all(run.Mutation(checks=mutated), with_docker=with_docker, behaviour=False)
        results.append(report(f"sin la comprobación {check}", killed_by(outcomes)))

    if with_docker:
        for rule in engine.ENGINE_RULES:
            rules = tuple(r for r in engine.ENGINE_RULES if r != rule)
            outcomes = run.run_all(run.Mutation(engine_rules=rules), only="SEO", with_docker=True, behaviour=False)
            results.append(report(f"sin la regla del motor {rule}", killed_by(outcomes)))
        for kind in engine.STRUCTURED_DATA_TYPES:
            types = tuple(t for t in engine.STRUCTURED_DATA_TYPES if t != kind)
            outcomes = run.run_all(run.Mutation(engine_types=types), only="SEO", with_docker=True, behaviour=False)
            results.append(report(f"sin el tipo {kind} en SEO00232", killed_by(outcomes)))
        outcomes = run.run_all(
            run.Mutation(engine_types=engine.STRUCTURED_DATA_TYPES + ("Organization",)),
            only="SEO", with_docker=True, behaviour=False,
        )
        results.append(report("el filtro deja pasar otros tipos (Organization)", killed_by(outcomes)))
    else:
        print("SALTADO     mutaciones del motor: Docker no está disponible")

    for label, rel, old, new, *only in CODE_MUTATIONS:
        with tempfile.TemporaryDirectory(prefix="seo-code-check-mutant-") as tmp:
            copy = Path(tmp) / "repo"
            shutil.copytree(ROOT, copy, ignore=shutil.ignore_patterns(".git", ".claude", "__pycache__"))
            source = (copy / rel).read_text()
            if source.count(old) != 1:
                print(f"ERROR       {label}: el texto a mutar ya no está una sola vez en {rel}")
                results.append(False)
                continue
            (copy / rel).write_text(source.replace(old, new))
            done = subprocess.run(
                [sys.executable, str(copy / "tests" / "run.py"), only[0] if only else "behaviour/"],
                capture_output=True, text=True, timeout=600,
            )
            if "pasa " not in done.stdout:
                print(f"ERROR       {label}: las pruebas no corrieron sobre la copia\n{done.stdout}{done.stderr}")
                results.append(False)
                continue
            killers = [line.split()[1] for line in done.stdout.splitlines() if line.startswith("FALLA")]
            results.append(report(label, killers))

    survived = results.count(False)
    print(f"\n{len(results) - survived} de {len(results)} mutaciones detectadas"
          + (f"; {survived} sobreviven" if survived else ""))
    return 1 if survived or not with_docker else 0


if __name__ == "__main__":
    sys.exit(main())
