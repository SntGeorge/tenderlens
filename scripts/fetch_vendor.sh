#!/usr/bin/env bash
# Fetch the third-party files the site serves from its own domain into site/vendor/ (git-ignored except the module), from the npm registry,
# each checked against a pinned SHA-384 hash: the DuckDB-WASM engine (wasm + worker) of the explorer and Apache ECharts of the summary charts.
# A file with another hash is refused and nothing is written for it. The pages workflow runs this before the build.
# Usage: scripts/fetch_vendor.sh [out dir, default site/vendor]
set -euo pipefail
if [ $# -gt 1 ] || { [ $# -eq 1 ] && [[ "$1" == -* ]]; }; then
  echo "usage: scripts/fetch_vendor.sh [out dir, default site/vendor]" >&2
  exit 2
fi
OUT="${1:-site/vendor}"
mkdir -p "$OUT"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
fetch() {
  local pkg="$1" path="$2" name="$3" want="$4" tgz
  if [ -f "$OUT/$name" ] && [ "sha384-$(openssl dgst -sha384 -binary "$OUT/$name" | openssl base64 -A)" = "$want" ]; then
    echo "$OUT/$name ok (already there)"; return
  fi
  tgz="$(cd "$WORK" && npm pack --silent "$pkg")"
  tar xzf "$WORK/$tgz" -C "$WORK" "package/$path"
  got="sha384-$(openssl dgst -sha384 -binary "$WORK/package/$path" | openssl base64 -A)"
  if [ "$got" != "$want" ]; then
    echo "hash mismatch for $name: refused" >&2
    exit 1
  fi
  mv "$WORK/package/$path" "$OUT/$name"
  echo "$OUT/$name ok"
}
fetch @duckdb/duckdb-wasm@1.28.0 dist/duckdb-eh.wasm duckdb-eh.wasm "sha384-X+z3uPDAPgNRg46jE81hoYcFpqIldlaUZDbfXldV3vYqL/cNDokT3bLYHRyJKnb+"
fetch @duckdb/duckdb-wasm@1.28.0 dist/duckdb-browser-eh.worker.js duckdb-browser-eh.worker.js "sha384-C3TwR86mkPkyV/7hsKtVRUaTIevJNToxQz9GI4YomfKCD3SjBdQLRJUH4uyka/1V"
fetch echarts@5.5.1 dist/echarts.min.js echarts-5.5.1.min.js "sha384-Mx5lkUEQPM1pOJCwFtUICyX45KNojXbkWdYhkKUKsbv391mavbfoAmONbzkgYPzR"
