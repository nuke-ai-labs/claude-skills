"""Tiny local server that answers like Cloudflare Pages, for the cases that test --url."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

TYPES = {".html": "text/html; charset=utf-8", ".xml": "application/xml", ".txt": "text/plain; charset=utf-8"}


def _redirects(root: Path) -> list[tuple[str, str, int]]:
    file = root / "_redirects"
    rules = []
    if file.is_file():
        for line in file.read_text().splitlines():
            tokens = line.split("#", 1)[0].split()
            if len(tokens) >= 2:
                rules.append((tokens[0], tokens[1], int(tokens[2]) if len(tokens) > 2 else 302))
    return rules


def serve(root: Path) -> tuple[ThreadingHTTPServer, str]:
    rules = _redirects(root)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

        def do_GET(self) -> None:
            path = unquote(self.path.split("?", 1)[0])
            for source, dest, status in rules:
                if path == source:
                    self.send_response(status)
                    self.send_header("Location", dest)
                    self.end_headers()
                    return
            if (root / (path.strip("/") + ".500")).is_file():
                self.send_error(500)
                return
            if ".." in path.split("/"):
                self.send_error(400)
                return
            base = root / path.lstrip("/")
            candidates = [base, base.with_name(base.name + ".html"), base / "index.html"]
            file = next((c for c in candidates if c.is_file() and not c.name.startswith("_")), None)
            status = 200
            if file is None:
                if (root / "404.html").is_file():
                    file, status = root / "404.html", 404
                else:
                    # No 404.html: Pages assumes a single-page app and answers 200 with the home page.
                    file = root / "index.html"
            body = file.read_bytes()
            self.send_response(status)
            self.send_header("Content-Type", TYPES.get(file.suffix, "application/octet-stream"))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"
