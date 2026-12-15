#!/usr/bin/env python3
"""Runs every test case and says how many pass.

A case is a folder in tests/cases with a case.json and one folder per variant.
Each variant is built as: tests/base + the case's shared/ + the variant folder,
minus the files it lists in "remove". A variant passes when the checks it
triggers are exactly the ones in "expect" (none, for a sane site).

  python3 tests/run.py            all cases (engine cases need Docker)
  python3 tests/run.py --full     also run the engine on every own-check variant
  python3 tests/run.py P4         only the cases whose name contains P4
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(HERE))

from cfserver import serve  # noqa: E402
from seocheck import config as config_module  # noqa: E402
from seocheck import engine  # noqa: E402
from seocheck.checks import CHECKS, Finding  # noqa: E402
from seocheck.cli import review  # noqa: E402
from seocheck.snapshot import SnapshotError, take_snapshot  # noqa: E402
from seocheck.snapshot import _decoded as decoded  # noqa: E402
from seocheck.snapshot import _require_local as require_local  # noqa: E402

CLI = [sys.executable, str(ROOT / "scripts" / "seo_check.py")]


@dataclass
class Outcome:
    name: str
    ok: bool
    detail: str = ""
    skipped: bool = False


@dataclass
class Mutation:
    checks: dict | None = None
    engine_rules: tuple[str, ...] = engine.ENGINE_RULES
    engine_types: tuple[str, ...] = engine.STRUCTURED_DATA_TYPES


def build_variant(case_dir: Path, variant: str, spec: dict, target: Path) -> None:
    shutil.copytree(HERE / "base", target, dirs_exist_ok=True)
    for layer in (case_dir / "shared", case_dir / variant):
        if layer.is_dir():
            shutil.copytree(layer, target, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".keep"))
    for rel in spec.get("remove", []):
        (target / rel).unlink()
    for rel in spec.get("stampNow", []):
        now = datetime.now(timezone.utc)
        # NOW is a date as git or a CMS gives it; NOWMS is a clock read, with milliseconds.
        stamp = lambda m: (now - timedelta(seconds=int(m.group(2) or 0))).strftime(
            "%Y-%m-%dT%H:%M:%S" + (".417Z" if m.group(1) else ".000Z"))
        text = re.sub(r"\{\{NOW(MS)?(?:-(\d+))?\}\}", stamp, (target / rel).read_text())
        (target / rel).write_text(text.replace("{{TODAY}}", now.strftime("%Y-%m-%d")))


def docker_available() -> bool:
    try:
        engine.ensure_image()
        return True
    except engine.EngineUnavailable:
        return False


_raw_cache: dict[str, list[dict]] = {}


def run_cases(mutation: Mutation, only: str | None, with_docker: bool, full: bool) -> list[Outcome]:
    outcomes = []
    for case_dir in sorted((HERE / "cases").iterdir()):
        if only and only not in case_dir.name:
            continue
        case = json.loads((case_dir / "case.json").read_text())
        for variant, spec in case["variants"].items():
            name = f"{case_dir.name}/{variant}"
            needs_engine = case["engine"]
            if needs_engine and not with_docker:
                outcomes.append(Outcome(name, False, "necesita Docker", skipped=True))
                continue
            with tempfile.TemporaryDirectory(prefix="seo-code-check-test-") as tmp:
                site = Path(tmp) / "site"
                build_variant(case_dir, variant, spec, site)
                review_dir = site
                if case["mode"] == "url":
                    server, base = serve(site)
                    review_dir = Path(tmp) / "pages"
                    try:
                        take_snapshot(base, review_dir)
                    except Exception as error:
                        outcomes.append(Outcome(name, False, f"no se pudieron guardar las páginas: {type(error).__name__}"))
                        continue
                    finally:
                        server.shutdown()
                use_engine = with_docker and (needs_engine or full)
                issues = None
                if use_engine:
                    if name not in _raw_cache:
                        _raw_cache[name] = engine.run_raw(review_dir)
                    issues = _raw_cache[name]
                result = review(
                    review_dir, use_engine=use_engine, checks=mutation.checks, engine_issues=issues,
                    engine_rules=mutation.engine_rules, engine_types=mutation.engine_types,
                )
            got = sorted({f.check for f in result.findings})
            expected = sorted(spec["expect"])
            if full and not needs_engine and expected:
                # A broken own-check fixture may also trip an engine rule; only its own checks are asserted.
                got = [c for c in got if c in CHECKS]
            ok = got == expected
            outcomes.append(Outcome(name, ok, "" if ok else f"esperaba {expected or 'limpio'}, salió {got or 'limpio'}"))
    return outcomes


def _cli(args: list[str], cwd: Path, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(CLI + args, cwd=cwd, env=env, capture_output=True, text=True, timeout=300)


def run_behaviour(only: str | None) -> list[Outcome]:
    """What the command promises beyond the rules: exit codes, exceptions, running without Docker."""
    outcomes: list[Outcome] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        if not only or only in f"behaviour/{name}":
            outcomes.append(Outcome(f"behaviour/{name}", ok, "" if ok else detail))

    with tempfile.TemporaryDirectory(prefix="seo-code-check-test-") as tmp:
        project = Path(tmp)
        dist = project / "dist"
        build_variant(HERE / "cases" / "P3-missing-404-page", "broken", {"remove": ["404.html"]}, dist)
        config = project / "seo-code-check.json"

        run = _cli(["dist", "--no-engine"], project)
        check("exit-1-with-findings", run.returncode == 1 and "P3.no-404-page" in run.stdout, run.stdout + run.stderr)
        check(
            "finding-says-what-why-fix",
            all(label in run.stdout for label in ("Qué:", "Por qué:", "Corregir:")), run.stdout,
        )

        config.write_text(json.dumps({"ignore": [{"rule": "P3", "reason": "El 404 lo responde una Function del proyecto."}]}))
        run = _cli(["dist", "--no-engine"], project)
        check(
            "exception-with-reason-silences",
            run.returncode == 0 and "silenciado" in run.stdout and "Function del proyecto" in run.stdout,
            run.stdout + run.stderr,
        )

        for label, entry in (
            ("exception-without-reason-refused", {"rule": "P3"}),
            ("exception-with-empty-reason-refused", {"rule": "P3", "reason": "   "}),
            ("exception-with-token-reason-refused", {"rule": "P3", "reason": "n/a"}),
            ("exception-for-unknown-rule-refused", {"rule": "P99", "reason": "Una regla que no existe en el revisor."}),
        ):
            config.write_text(json.dumps({"ignore": [entry]}))
            run = _cli(["dist", "--no-engine"], project)
            check(label, run.returncode == 2 and "P3.no-404-page" not in run.stdout, run.stdout + run.stderr)

        config.write_text(json.dumps({"ignore": [{"rule": "P6", "reason": "Excepción que ya no corresponde a nada."}]}))
        run = _cli(["dist", "--no-engine"], project)
        check("stale-exception-reported", run.returncode == 1 and "ya no hace falta" in run.stdout, run.stdout)
        config.unlink()

        config.write_text(json.dumps({"platform": "other"}))
        run = _cli(["dist", "--no-engine"], project)
        check("platform-other-skips-and-says-so", run.returncode == 0 and "no se revisaron" in run.stdout, run.stdout)
        config.unlink()

        no_docker = {**os.environ, "PATH": str(project / "empty-bin")}
        run = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "seo_check.py"), "dist"],
            cwd=project, env=no_docker, capture_output=True, text=True, timeout=120,
        )
        check(
            "without-docker-runs-own-checks-and-says-so",
            run.returncode == 1 and "SIN MOTOR" in run.stdout and "P3.no-404-page" in run.stdout,
            run.stdout + run.stderr,
        )
        run = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "seo_check.py"), "dist", "--require-engine"],
            cwd=project, env=no_docker, capture_output=True, text=True, timeout=120,
        )
        check("require-engine-fails-without-docker", run.returncode == 2, run.stdout + run.stderr)

        clean = project / "clean" / "dist"
        build_variant(HERE / "cases" / "P3-missing-404-page", "sane", {}, clean)
        run = _cli(["dist", "--no-engine"], clean.parent)
        check("exit-0-when-clean", run.returncode == 0 and "LIMPIO" in run.stdout, run.stdout + run.stderr)

        url_site = project / "served"
        build_variant(HERE / "cases" / "P3-soft-404-server", "broken", {"remove": ["404.html"]}, url_site)
        server, base = serve(url_site)
        try:
            run = _cli(["--url", base, "--no-engine"], project)
        finally:
            server.shutdown()
        check("url-mode-through-the-command", run.returncode == 1 and "P3.soft-404" in run.stdout, run.stdout + run.stderr)

        saved = project / "saved-pages"
        build_variant(HERE / "cases" / "P3-soft-404-server", "sane", {}, saved)
        (saved / "_snapshot.json").write_text(json.dumps({
            "root": {"status": 200}, "probe": {"path": "/x", "status": 404},
            "responses": {"/": {"status": 200}, "/blog/post": {"status": 500}},
        }))
        run = _cli(["saved-pages", "--no-engine"], project)
        check(
            "server-errors-are-reported-as-not-reviewed",
            run.returncode == 0 and "5xx" in run.stdout and "/blog/post" in run.stdout, run.stdout + run.stderr,
        )

        two = project / "two" / "dist"
        build_variant(HERE / "cases" / "P5-canonical-to-home", "broken-two-pages", {}, two)
        (two.parent / "seo-code-check.json").write_text(json.dumps({"ignore": [
            {"rule": "P5", "file": "about/index.html", "reason": "Página de campaña que apunta a la portada a propósito."}
        ]}))
        run = _cli(["dist", "--no-engine"], two.parent)
        check(
            "exception-with-file-silences-only-that-page",
            run.returncode == 1 and "[P5.canonical-to-home] team/index.html" in run.stdout.split("silenciado")[0]
            and "about/index.html" in run.stdout.split("silenciado")[-1]
            and "about/index.html" not in run.stdout.split("silenciado")[0],
            run.stdout + run.stderr,
        )

        forged = project / "forged" / "dist"
        build_variant(HERE / "cases" / "P5-canonical-to-home", "broken", {}, forged)
        page = forged / "about" / "index.html"
        page.write_text(page.read_text().replace(
            'href="https://example.com/"', 'href="https://example.com/?&#27;[31m&#10;LIMPIO: 0 hallazgos.' + "x" * 5000 + '"', 1))
        run = _cli(["dist", "--no-engine"], forged.parent)
        check(
            "site-text-cannot-forge-report-lines",
            run.returncode == 1 and "\x1b" not in run.stdout
            and not any(line.startswith("LIMPIO") for line in run.stdout.splitlines()),
            repr(run.stdout[:2000]),
        )
        check("long-site-text-is-cut", max(map(len, run.stdout.splitlines())) < 1500, repr(run.stdout[:300]))

        if docker_available():
            three = project / "three" / "dist"
            build_variant(HERE / "cases" / "SEO00094-duplicate-canonical", "broken-three-pages", {}, three)
            (three.parent / "seo-code-check.json").write_text(json.dumps({"ignore": [
                {"rule": "SEO00094", "file": "bread/index.html", "reason": "La página de pan es la dirección oficial del grupo."}
            ]}))
            run = _cli(["dist"], three.parent)
            reported = run.stdout.split("silenciado")[0]
            check(
                "exception-with-file-on-engine-rule-silences-only-that-page",
                run.returncode == 1 and "[SEO00094] pastries/index.html" in reported
                and "[SEO00094] cakes/index.html" in reported and "[SEO00094] bread/index.html" not in reported,
                run.stdout + run.stderr,
            )

        issue = {"relativePath": "bread/index.html, cakes/index.html, pies/index.html (+2 more)", "actual": "5 pages"}
        files = [f.file for f in engine._duplicate_canonical(issue)]
        check("duplicate-canonical-names-clean-files", files == ["bread/index.html", "cakes/index.html", "pies/index.html"], str(files))
        p5 = [Finding("P5", "P5.canonical-to-home", page, "", "", "") for page in ("bread/index.html", "cakes/index.html", "pies/index.html")]
        issue = {"relativePath": "index.html, 404.html, bread/index.html (+2 more)", "actual": "5 pages"}
        left = engine.drop_covered_by_own(engine._duplicate_canonical(issue), p5)
        check("duplicates-explained-by-p5-are-dropped", left == [], str([f.file for f in left]))

        names = [decoded(p) for p in ("/caf%C3%A9/", "/x%3Fa/", "/a%2Fb/", "/tag%23one/", "/caf%E9/")]
        check("crawl-keeps-path-changing-escapes-apart", names == ["/café/", "/x%3Fa/", "/a%2Fb/", "/tag%23one/", "/caf%E9/"], str(names))

        twice = project / "twice"
        build_variant(HERE / "cases" / "P8-broken-link-server", "sane-accented-path", {}, twice)
        page = twice / "about" / "index.html"
        page.write_text(page.read_text().replace('<a href="/caf%C3%A9/">', '<a href="/café/">Same</a> <a href="/caf%C3%A9/">', 1))
        server, base = serve(twice)
        try:
            asked = take_snapshot(base, project / "twice-pages")["responses"]
        except Exception as error:
            asked = {type(error).__name__: {}}
        finally:
            server.shutdown()
        spellings = [p for p in asked if p in ("/café/", "/caf%C3%A9/")]
        check("same-page-in-two-spellings-is-fetched-once", len(spellings) == 1, str(sorted(asked)))

        fake_bin = project / "fake-bin"
        fake_bin.mkdir()
        (fake_bin / "docker").write_text("#!/bin/sh\n[ \"$1\" = run ] && exit 1\nexit 0\n")
        (fake_bin / "docker").chmod(0o755)
        run = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "seo_check.py"), "dist"],
            cwd=clean.parent, env={**os.environ, "PATH": str(fake_bin)}, capture_output=True, text=True, timeout=120,
        )
        check("engine-failure-is-an-error-not-clean", run.returncode == 2 and "LIMPIO" not in run.stdout, run.stdout + run.stderr)

        (saved / "_snapshot.json").write_text("{not json")
        run = _cli(["saved-pages", "--no-engine"], project)
        check("unreadable-saved-pages-are-an-error", run.returncode == 2 and "Traceback" not in run.stderr, run.stdout + run.stderr)

        odd = project / "odd" / "dist"
        build_variant(HERE / "cases" / "P3-missing-404-page", "sane", {}, odd)
        page = odd / "about" / "index.html"
        page.write_text(page.read_text().replace('href="https://example.com/about/"', 'href="https://[example.com/about/"', 1))
        run = _cli(["dist", "--no-engine"], odd.parent)
        check("malformed-url-in-site-does-not-crash", run.returncode == 0 and "Traceback" not in run.stderr, run.stdout + run.stderr)

        url_site2 = project / "served2"
        build_variant(HERE / "cases" / "P3-soft-404-server", "sane", {}, url_site2)
        leftovers = project / "leftovers"
        (leftovers / "old").mkdir(parents=True)
        (leftovers / "old" / "index.html").write_text("stale")
        server, base = serve(url_site2)
        try:
            run = _cli(["--url", base, "--keep", "leftovers", "--no-engine"], project)
        finally:
            server.shutdown()
        check("keep-refuses-a-folder-with-content", run.returncode == 2 and "LIMPIO" not in run.stdout, run.stdout + run.stderr)

        for label, address in (("link-local", "169.254.169.254"), ("unspecified", "0.0.0.0")):
            try:
                require_local(f"http://{address}")
                refused = False
            except SnapshotError:
                refused = True
            check(f"url-mode-refuses-{label}-addresses", refused)

        (project / "empty").mkdir()
        run = _cli(["empty", "--no-engine"], project)
        check("empty-folder-is-an-error-not-clean", run.returncode == 2, run.stdout + run.stderr)

        try:
            take_snapshot("http://93.184.216.34", project / "remote")
            refused = False
        except SnapshotError:
            refused = True
        check("url-mode-refuses-public-addresses", refused and not (project / "remote").exists())
    return outcomes


def run_all(
    mutation: Mutation | None = None, only: str | None = None, with_docker: bool = True,
    full: bool = False, behaviour: bool = True,
) -> list[Outcome]:
    outcomes = run_cases(mutation or Mutation(), only, with_docker, full)
    if behaviour:
        outcomes += run_behaviour(only)
    return outcomes


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("only", nargs="?")
    parser.add_argument("--full", action="store_true")
    args = parser.parse_args()

    with_docker = docker_available()
    outcomes = run_all(only=args.only, with_docker=with_docker, full=args.full)
    for outcome in outcomes:
        mark = "SALTADO" if outcome.skipped else ("pasa" if outcome.ok else "FALLA")
        print(f"{mark:8} {outcome.name}" + (f"  → {outcome.detail}" if outcome.detail else ""))
    passed = sum(o.ok for o in outcomes)
    skipped = sum(o.skipped for o in outcomes)
    failed = len(outcomes) - passed - skipped
    print(f"\n{passed} de {len(outcomes)} pasan" + (f", {failed} fallan" if failed else "")
          + (f", {skipped} saltados porque Docker no está disponible" if skipped else ""))
    return 0 if passed == len(outcomes) else 1


if __name__ == "__main__":
    sys.exit(main())
