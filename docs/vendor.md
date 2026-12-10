# Third-party files of the site (`site/vendor/`)

The site loads nothing from another domain: every script, the WebAssembly engine and the worker come from the site itself, and the
Content-Security-Policy of every page allows only `'self'` (tested by `tests/test_vendor.py` and `tests/test_site_security.py`).

| file | what | in git | SHA-384 |
|---|---|---|---|
| `duckdb-wasm-1.28.0.mjs` | DuckDB-WASM 1.28.0, JavaScript module (explorer) | yes | in `tests/test_vendor.py` |
| `duckdb-eh.wasm` | DuckDB-WASM 1.28.0 engine (about 18 MB) | no, fetched | `sha384-X+z3uPDAPgNRg46jE81hoYcFpqIldlaUZDbfXldV3vYqL/cNDokT3bLYHRyJKnb+` |
| `duckdb-browser-eh.worker.js` | DuckDB-WASM 1.28.0 worker | no, fetched | `sha384-C3TwR86mkPkyV/7hsKtVRUaTIevJNToxQz9GI4YomfKCD3SjBdQLRJUH4uyka/1V` |
| `echarts-5.5.1.min.js` | Apache ECharts 5.5.1 (summary charts) | no, fetched | `sha384-Mx5lkUEQPM1pOJCwFtUICyX45KNojXbkWdYhkKUKsbv391mavbfoAmONbzkgYPzR` |

`scripts/fetch_vendor.sh` takes the fetched files from the npm packages (`npm pack`) and refuses a file whose hash differs. The pages
workflow runs it before the build; locally, run it once before serving `site/`. The browser checks the same hashes again (`integrity` of
`fetch` in `explore.js` and of the script element in `app.js`).

The module was built from the npm packages:

    npm pack @duckdb/duckdb-wasm@1.28.0        # MIT
    npm install apache-arrow@13.0.0            # Apache-2.0, the one dependency of duckdb-wasm 1.28.0
    echo 'export * from "@duckdb/duckdb-wasm/dist/duckdb-browser.mjs";' > entry.mjs
    esbuild@0.24.0 entry.mjs --bundle --format=esm --minify --platform=browser --target=es2020 --legal-comments=none --outfile=duckdb-wasm-1.28.0.mjs

Licences: DuckDB-WASM MIT, Apache Arrow Apache-2.0, Apache ECharts Apache-2.0. To update a file: change the version and the hash in
`scripts/fetch_vendor.sh`, in the page that loads it (`explore.js`, `app.js`) and in `tests/test_vendor.py`.
