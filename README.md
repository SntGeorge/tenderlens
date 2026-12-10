# tenderlens

Competition indicators, recurring patterns and a browser-based explorer for public e-auction data, with a demo that runs entirely on
**synthetic data**.

* **Flags**: lot-level indicators in SQL (single bid, all but one eliminated, cheaper bid rejected, no price drop, short bidding window,
  repeat winner, co-bidding), from `docs/flags.md`.
* **Patterns P1–P12**: recurring constellations across many lots (dominant pair, rotation, permanent runner-up, passive participant,
  estimate hugging, fixed price ratio, ...), with permutation null models where chance could explain them, from `docs/patterns.md`.
* **Explorer**: a static site that queries Parquet files in the browser (DuckDB-WASM over HTTP range requests). It has tender cards,
  company and buyer profiles (with a who-bids-with-whom graph built from the public bids), lot lists and a read-only SQL box. No server, and no third-party domain: every script, the WebAssembly
  engine and the chart library are served from the site itself under a strict Content Security Policy.
* **Home page**: a gallery of seven chart forms on the same synthetic data (a line with a direct label, a heat map, a beeswarm, concentration
  curves, a co-bidding network, small multiples, counts from tenders to winners), plain SVG with a CSV file and a table for every chart.
* **Privacy gate**: private persons and sole traders are never published by name or id. The rule is "in doubt, mask", and the marker words
  are configuration (English and Russian examples ship in `config/privacy.json`), so the rule works in any language.
* **Synthetic generator**: invented buyers, companies, tenders, bids and live auction steps, shaped by rounded, shifted parameters, with one
  planted case of every pattern as a known answer.
* **Two languages**: the site is in English and Russian (`site/i18n/en.json`, `ru.json`).

A flag or a pattern is a reason to look closer, never proof. All names and figures in the demo are invented.

Demo: https://sntgeorge.github.io/tenderlens/

## How it fits together

```
config/synthetic.toml ──► tenderlens.synth.generate ──► data/synthetic/*.parquet  (or your own data in the same five tables)
                                                              │
                     tenderlens.privacy --check  ◄────────────┤  the gate: nothing is built when it reports a problem
                                                              │
            tenderlens.flags_sql ─► tenderlens.patterns ─► reports/  (named hits: private, never published)
                                                              │
                 tenderlens.site_data ─► site/data/*.json (aggregates) + site/data/explore/*.parquet (masked)
                                                              │
                              site/  (static pages, DuckDB-WASM in the browser, GitHub Pages)
```

## Run it

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
export PYTHONPATH=src
bash scripts/fetch_vendor.sh                                       # DuckDB-WASM into site/vendor/ (npm, SHA-384 checked)     

python -m tenderlens.synth.generate --out data/synthetic --seed 7  # five Parquet tables + synth_truth.json
python -m tenderlens.privacy --check data/synthetic               # the privacy gate
python -m tenderlens.flags_sql data/synthetic reports/flags        # reports/flags_summary.*
python -m tenderlens.patterns data/synthetic --out reports --site site/data
python -m tenderlens.synth.truth data/synthetic reports --site site/data   # every planted case found?
python -m tenderlens.site_data data/synthetic site/data            # site data and explorer files
python -m tenderlens.range_server site                             # http://localhost:8765/
python -m pytest -q                                                # Python tests (+ the JavaScript tests when node is installed)
```

## Does the engine find what was planted?

Each synthetic dataset contains one planted case of each of the 12 patterns (`synth_truth.json`). With the default thresholds:

| seed | planted cases found | other hits | of them on planted companies | background |
|-----:|--------------------:|-----------:|-----------------------------:|-----------:|
| 7 (the demo) | 12 of 12 | 49 | 6 | 43 |
| 1 | 12 of 12 | 46 | 6 | 40 |
| 2 | 12 of 12 | 65 | 8 | 57 |
| 3 | 12 of 12 | 62 | 6 | 56 |

Recall on the planted cases is 100% on all four seeds. Precision against the planted answers alone would be low (12 of 61 on seed 7), and
that is expected rather than a defect. The other hits come from two places:

* **Planted cases seen by a second pattern.** The companies and buyers of one planted case often fit a neighbouring pattern as well (a
  planted pair bids together, so it can also look like a runner-up and its winner). These hits are true in the data, just not the pattern
  that was planted.
* **Background coincidences.** The generator draws thousands of ordinary bids from skewed distributions: a few big buyers, a few busy
  suppliers, round estimates, small price drops. At the configured thresholds some ordinary companies cross a line by chance; such hits fall on
  the patterns about one busy supplier or one pair (P1, P3, P4, P5, P7), where a busy supplier in a small market looks the same as a planted one.
  Most of them are P1 (dominant pair): every buyer type has a few favourite suppliers (that is what makes its concentration curve), and two
  favourites of the same type meet in many lots, as they would in a real market with a few big suppliers.
  Real data has the same effect, which is why a hit is a reason to look closer and the null models matter.

The demo's numbers are in `site/data/findability.json` and on the patterns page; the other seeds come from the commands above with `--seed`.

## Your own data

Convert your source to the five tables of `docs/data-model.md` (buyers, tenders, lots, bids, optional bids_live). Set the person markers and
legal forms of your language in `config/privacy.json`, and check the thresholds in `config/flags.json` against the distributions that
`patterns_summary.json` prints. Before you publish anything about real organisations, read the privacy section of `docs/data-model.md`.
Named hits (`pattern_hits_*.parquet`) are for review, not for a public page. The site shows counts only.

## Limitations

* The synthetic data are invented: their shapes are made to look plausible, but they describe no real market,
  organisation or person, and no figure on the site is a finding about the real world.
* Thresholds are defaults, not calibrated for your data. A pattern without a null model (see `docs/patterns.md`) can fire on
  structure alone, for example in a market with two suppliers.
* The explorer downloads the DuckDB-WASM engine (about 18 MB) on first use; the home page and the other pages do not.
* Masking relies on marker words and legal forms. Check the masked share on your data before publishing.

## Layout

```
src/tenderlens/
              config.py (thresholds), flags_sql.py (lot tables, flags), patterns.py (P1-P12, composite view),
              privacy.py (gate, public keys), entities.py + explore_parquet.py (explorer files), site_data.py + site_static.py (site),
              published.py (nothing private in a published folder), range_server.py (local server with range requests),
              synth/ generator (generate.py) and known-answer check (truth.py)
config/       flags.json (thresholds), privacy.json (markers), synthetic.toml (generator parameters)
site/         the static demo (en, ru): gallery.js (home charts), explore*.js, netlayout.js; site/data/*.json are the committed aggregates
              of seed 7; site/vendor/ local engine files
scripts/      fetch_vendor.sh
docs/         data-model.md, flags.md, patterns.md, vendor.md
tests/        Python tests; site/tests/ JavaScript tests (node --test)
```

## Licences

Code: MIT. Synthetic data: CC0. The vendored and fetched DuckDB-WASM files keep their own licences (`docs/vendor.md`).
