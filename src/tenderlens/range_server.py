"""A tiny static file server that understands HTTP Range requests (standard library only).

``python -m http.server`` ignores the Range header and always answers 200 with the whole file. DuckDB-WASM reads Parquet files by byte ranges, so against
that server it prints "fall back to full HTTP read" for every file and downloads everything. GitHub Pages does support ranges, so the local preview
uses this server to behave like Pages.

    python -m tenderlens.range_server DIR [PORT]      serve DIR on localhost (default port 8765)
    python -m tenderlens.range_server --selftest DIR  start it on a free port, request a Parquet file with a Range header, print the result (exit 1 unless 206)
    python -m tenderlens.range_server DIR PORT --budget N   also count the requests of every page load; on Ctrl+C print a table and exit 1 if a page needed more than
                                                     N requests for Parquet files (GET /__stats shows the same numbers as JSON while the server runs)

A "page" starts with a request for an .html file; every later request (until the next .html) belongs to it. The counter exists to catch pages that
ask the network for the same file again and again: on GitHub Pages every one of those requests is a round trip.
"""
from __future__ import annotations

import functools
import http.client
import os
import re
import sys
import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

_RANGE = re.compile(r"^bytes=(\d*)-(\d*)$")


def parse_range(header: str, size: int) -> tuple[int, int] | None:
    """(first, last) byte, both inclusive, for a single range; None when the header is not a satisfiable single range."""
    m = _RANGE.match((header or "").strip())
    if not m or (m.group(1) == "" and m.group(2) == "") or size <= 0:
        return None
    if m.group(1) == "":                                  # suffix: the last n bytes
        n = int(m.group(2))
        return (max(size - n, 0), size - 1) if n > 0 else None
    first = int(m.group(1))
    last = int(m.group(2)) if m.group(2) else size - 1
    if first >= size or last < first:
        return None
    return first, min(last, size - 1)


class Stats:
    """Requests per page load. Thread-safe enough for a local preview (one browser)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.pages: list[dict] = []

    def record(self, method: str, path: str, status: int, ranged: bool) -> None:
        name = path.split("?", 1)[0]
        if name in ("/favicon.ico",) or name.startswith("/__"):
            return
        with self.lock:
            if name.endswith(".html") or name.endswith("/"):
                self.pages.append({"page": path, "requests": []})
            elif self.pages:
                self.pages[-1]["requests"].append({"method": method, "path": name, "status": status, "range": ranged})

    def summary(self) -> list[dict]:
        with self.lock:
            out = []
            for pg in self.pages:
                rq = pg["requests"]
                pq = [r for r in rq if r["path"].endswith(".parquet")]
                files: dict[str, int] = {}
                for r in pq:
                    files[r["path"].rsplit("/", 1)[-1]] = files.get(r["path"].rsplit("/", 1)[-1], 0) + 1
                out.append({"page": pg["page"], "requests": len(rq), "parquet": len(pq), "head": sum(1 for r in pq if r["method"] == "HEAD"),
                            "ranges": sum(1 for r in pq if r["range"]), "by_file": files})
            return out


STATS = Stats()


class RangeHandler(SimpleHTTPRequestHandler):
    def log_request(self, code="-", size="-"):
        try:
            STATS.record(self.command, self.path, int(code), bool(self.headers.get("Range")))
        except (TypeError, ValueError):
            pass
        super().log_request(code, size)

    def do_GET(self):
        if self.path.split("?", 1)[0] == "/__stats":
            body = json.dumps(STATS.summary()).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()

    def end_headers(self):
        self.send_header("Accept-Ranges", "bytes")
        super().end_headers()

    def send_head(self):
        rng = self.headers.get("Range")
        path = self.translate_path(self.path)
        if not rng or not os.path.isfile(path):
            return super().send_head()
        size = os.path.getsize(path)
        span = parse_range(rng, size)
        if span is None:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        first, last = span
        f = open(path, "rb")
        f.seek(first)
        self.send_response(206)
        self.send_header("Content-Type", self.guess_type(path))
        self.send_header("Content-Range", f"bytes {first}-{last}/{size}")
        self.send_header("Content-Length", str(last - first + 1))
        self.end_headers()
        self._remaining = last - first + 1
        return _Limited(f, last - first + 1)


class _Limited:
    """File-like object that gives out only n bytes (copyfile reads until it returns nothing)."""

    def __init__(self, f, n):
        self.f, self.n = f, n

    def read(self, size=-1):
        size = self.n if size is None or size < 0 else min(size, self.n)
        data = self.f.read(size)
        self.n -= len(data)
        return data

    def close(self):
        self.f.close()


def make_server(directory: str, port: int = 0, host: str = "127.0.0.1") -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), functools.partial(RangeHandler, directory=directory))


def selftest(directory: str) -> int:
    files = sorted(os.path.join(dp, f) for dp, _, fs in os.walk(directory) for f in fs if f == "bids.parquet")
    if not files:
        print("no bids.parquet under", directory)
        return 1
    rel = os.path.relpath(files[0], directory).replace(os.sep, "/")
    srv = make_server(directory)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=20)
        c.request("GET", "/" + rel, headers={"Range": "bytes=0-3"})
        r = c.getresponse()
        body = r.read()
        ok = r.status == 206 and body == b"PAR1" and r.getheader("Content-Range", "").startswith("bytes 0-3/")
        print(f"{r.status} {rel} Range bytes=0-3 -> {len(body)} bytes, Content-Range {r.getheader('Content-Range')}")
        return 0 if ok else 1
    finally:
        srv.shutdown()


def budget_table(summary: list[dict], budget: int) -> tuple[str, bool]:
    """(text, ok): one line per page load, FAIL when it needed more than ``budget`` requests for Parquet files."""
    lines, ok = [f"{'page':<62} {'parquet':>7} {'HEAD':>5} {'all':>5}  verdict (budget {budget} Parquet requests)"], True
    for p in summary:
        good = p["parquet"] <= budget
        ok = ok and good
        lines.append(f"{p['page'][:62]:<62} {p['parquet']:>7} {p['head']:>5} {p['requests']:>5}  {'ok' if good else 'FAIL'}"
                     + ("" if good else "   " + ", ".join(f"{f} x{n}" for f, n in sorted(p["by_file"].items(), key=lambda x: -x[1]))))
    return "\n".join(lines), ok


def main(argv: list[str] | None = None) -> int:
    a = list(sys.argv[1:] if argv is None else argv)
    budget = None
    if "--budget" in a:
        i = a.index("--budget")
        if i + 1 >= len(a) or not a[i + 1].isdigit():
            print("usage: python -m tenderlens.range_server DIR [PORT] [--budget N]   |   --selftest DIR")
            return 2
        budget = int(a[i + 1])
        a = a[:i] + a[i + 2:]
    if len(a) == 2 and a[0] == "--selftest":
        return selftest(a[1])
    if not 1 <= len(a) <= 2 or (len(a) == 2 and not a[1].isdigit()) or not os.path.isdir(a[0]):
        print("usage: python -m tenderlens.range_server DIR [PORT]   |   --selftest DIR")
        return 2
    srv = make_server(a[0], int(a[1]) if len(a) == 2 else 8765)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    pages = [p for p in STATS.summary() if p["requests"]]
    if budget is not None and pages:
        text, ok = budget_table(pages, budget)
        print("\n" + text)
        return 0 if ok else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
