# Data model

tenderlens reads five Parquet tables from one folder. Any procurement system with e-auctions can be converted to them; the synthetic generator
(`tenderlens.synth.generate`) writes them directly. Everything downstream (flags, patterns, explorer, site) reads only these columns.

Conventions:

* **Required** means the column must exist and must not be empty, except where the text says when it may be empty.
* Money is a `DECIMAL(18,2)` in the currency of the `currency` column. Sums are made only in the main currency of the data (the most common
  currency of the lots); lots in another currency are counted but not summed.
* Times are `TIMESTAMP` without a time zone, in the local time of the procurement system.
* Ids are the ids of the source. The site never shows a supplier id: it shows a short hash (`org_key`, see `tenderlens.privacy`).

## buyers

One row per buyer (procuring organisation).

| column | type | required | meaning |
|---|---|---|---|
| `buyer_id` | VARCHAR | yes | Id of the buyer. Key; `tenders.buyer_id` points to it. |
| `name` | VARCHAR | yes | Name of the buyer. |
| `buyer_type` | VARCHAR | yes | One of `ministry`, `agency`, `municipality`, `hospital`, `school`, `university`, `utility`, `other`. Buyers of one type form the peer group the buyer pages compare with. Use `other` when unknown. |

## tenders

One row per tender (one e-auction procedure).

| column | type | required | meaning |
|---|---|---|---|
| `tid` | BIGINT | yes | Tender number. Key; `lots.tid`, `bids.tid` and `bids_live.tid` point to it. Increases with the publication order. |
| `code` | VARCHAR | yes | Procedure code. A failed tender that is relaunched keeps its code (pattern P11 relies on this). |
| `title` | VARCHAR | yes | Title of the tender. |
| `buyer_id` | VARCHAR | yes | The buyer. |
| `buyer_name` | VARCHAR | no | The buyer's name as written in this tender; may differ from `buyers.name` (spelling variants are common). The tools use `buyers.name`. |
| `procurement_type` | VARCHAR | yes | Type of purchase, e.g. `goods`, `services`, `works`. |
| `status` | VARCHAR | yes | Status as the source gives it (free text). |
| `status_group` | VARCHAR | yes | One of `awarded` (finished with a result), `failed` (no valid bid, or failed for another reason), `canceled`, `evaluation` (not final yet). The headline shares use `awarded` only. |
| `publish_time` | TIMESTAMP | yes | Publication of the tender. |
| `bid_end_time` | TIMESTAMP | no | Deadline for bids. Empty: the bidding window is unknown. |
| `auction_time` | TIMESTAMP | no | Time of the live auction. |

## lots

One row per lot. A lot is identified by `tid` and `lot_no` together.

| column | type | required | meaning |
|---|---|---|---|
| `tid` | BIGINT | yes | The tender. |
| `lot_no` | BIGINT | yes | Number of the lot in the tender, from 1. |
| `title` | VARCHAR | yes | What is bought. |
| `cpv` | VARCHAR | no | CPV code (the EU procurement classifier), e.g. `33140000`. The first two digits are the division. Empty when unknown. |
| `estimated_price` | DECIMAL(18,2) | no | The buyer's estimate, **including VAT**. Empty or 0: prices of the lot are not compared with it. |
| `currency` | VARCHAR | yes | Currency of the estimate and of every bid of the lot. |

## bids

One row per participant per lot (their last bid).

| column | type | required | meaning |
|---|---|---|---|
| `tid`, `lot_no` | BIGINT | yes | The lot. |
| `row_no` | BIGINT | yes | Order of the row in the source; breaks ties. |
| `place` | BIGINT | no | Place of the bid in the lot, 1 = best, ranked by the value **excluding VAT**. Valid bids come first; a rejected bid may hold place 1 when the source ranks it there. |
| `supplier_id` | BIGINT | see masking | Id of the participant. **Empty for a masked participant and for a test participant.** |
| `supplier_name` | VARCHAR | yes | Name of the participant; the mask text for a masked participant (below). |
| `is_masked` | BOOLEAN | yes | True for a private person, a sole trader, or a participant whose name shows no legal form ("in doubt, mask"). |
| `is_test_participant` | BOOLEAN | yes | True for a test entry of the system. Never counted as a participant. |
| `estimated_price` | DECIMAL(18,2) | no | The lot's estimate (repeated here for convenience). |
| `first_value`, `first_vat_pct`, `first_price` | DECIMAL | no | The submitted bid: value excluding VAT, VAT rate in percent, price including VAT. |
| `last_value`, `last_vat_pct`, `last_price` | DECIMAL | yes | The final bid after the live auction, in the same three forms. |
| `currency` | VARCHAR | yes | Currency of the bid (the lot's currency). |
| `rejected` | BOOLEAN | yes | True if the bid was rejected after the auction. |
| `participant_status` | VARCHAR | no | Status text of the participant as the source gives it. |

### Masking

A masked row has `is_masked = true`, `supplier_id` empty and `supplier_name` = `Private person or sole trader (name not published)`
(`tenderlens.privacy.MASK_TEXT`). Converters decide the masking; `python -m tenderlens.privacy --check <dir>` checks it before anything is published:
a masked row with an id or another name, a published name with a person marker, or a published name without a legal form (strict rule) is an error.
The words are configuration (`config/privacy.json`), so the rule can be set for any language.

## bids_live (optional)

One row per step of the live auction. Without this table the pattern P5 (passive participant) is skipped.

| column | type | required | meaning |
|---|---|---|---|
| `tid`, `lot_no` | BIGINT | yes | The lot. |
| `step_no` | BIGINT | yes | Number of the step, from 1. |
| `supplier_id` | BIGINT | no | Who placed the step; empty when unknown (e.g. a masked participant). Sources attribute a small share of steps to the wrong participant; the synthetic data do the same. |
| `time` | TIMESTAMP | yes | Time of the step. |
| `value` | DECIMAL(18,2) | yes | Value of the step, excluding VAT. |
| `currency` | VARCHAR | yes | Currency. |

## Derived definitions

Used everywhere (`tenderlens.flags_sql`):

* **implausible bid**: last price including VAT at least `implausible_bid.ratio` (default 10) times the estimate. Not counted as a participant.
* **real bid**: not a test participant and not implausible.
* **valid bid**: real and not rejected.
* **winner**: the valid bid at place 1.
* **price drop**: `(estimate - winner's last price) / estimate`, in percent (both including VAT).

## Synthetic data

`python -m tenderlens.synth.generate --out data/synthetic --seed 7` writes the five tables, plus `synth_truth.json` (the planted case of every pattern, by id)
and `_build_report.json` (seed and row counts). The shapes come from `config/synthetic.toml`: rounded, shifted parameters, not the figures of
any real source. Every name, code, date and amount is invented.
