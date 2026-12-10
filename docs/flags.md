# Flags

Lot-level competition indicators, computed in SQL by `tenderlens.flags_sql` (thresholds: `config/flags.json`, defaults in `tenderlens.config`).
**A flag is a reason to look closer, never proof.** Every flag below has an ordinary explanation in many cases; the caveat says which.

Definitions (also in `docs/data-model.md`): an *implausible* bid has a last price including VAT of at least `implausible_bid.ratio` times the
estimate; a *real* bid is neither implausible nor a test entry; a *valid* bid is real and not rejected; the *winner* is the valid bid at place 1;
the *price drop* is `(estimate - winning price) / estimate` in percent (both including VAT). The headline population is the lots of tenders in
the status group `awarded` that have at least one valid bid.

| flag | formula | threshold keys | caveat |
|---|---|---|---|
| single bid | exactly one real bid, and it is valid | none | niche goods, small lots, small buyers and short deadlines give single bids |
| all but one eliminated | two or more real bids, exactly one valid | none | rejection is normal for missing documents or a price above the estimate |
| implausible bid (information) | a bid at or above `ratio` times the estimate | `implausible_bid.ratio` | a typing error looks the same; such bids are not counted as participants |
| cheaper bid rejected | a rejected real bid cheaper than the best valid bid (excl. VAT) and not above the estimate (incl. VAT) | none | formal reasons are common; the data do not carry the reason |
| one real bidder, no price drop | single bid and the drop is below `max_drop_pct` | `single_bid_no_drop.max_drop_pct` | an estimate set at the market price makes this common |
| small price drop with several bidders | the drop is below `max_drop_pct` with at least `min_valid_bids` valid bids | `low_price_drop.*` | a good estimate makes honest bids close to it |
| short bidding window | fewer than `min_days` days between publication and the bid deadline | `short_submission.*` | minimum windows differ between systems and over time; compare within one period |
| repeat winner | one company wins at least `min_share` of a buyer's won lots | `repeat_winner.*` | a specialised buyer may have one capable supplier |
| co-bidding pair | two companies meet in tenders far more often than independence predicts | `co_bidding.*` | consortia and related companies bid together openly |

Public output: `reports/flags_summary.json` and `.md`, aggregates only (no buyer names, no supplier ids). Masked bidders (private persons, sole
traders) are counted in every total and never listed.
