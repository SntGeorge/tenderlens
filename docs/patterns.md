# Patterns

Recurring constellations of facts across many lots, computed by `tenderlens.patterns` (thresholds: `config/flags.json`, key `patterns`).
A pattern is a reason to look closer, never a finding. Legal entities only: a masked bidder has no supplier id and is never part of a hit.

Outputs: `patterns_summary.json` / `.md` (public: counts, the distributions the thresholds were read from, observed against chance where there is a
null model, breakdowns by year, type and buyer group) and, git-ignored, `pattern_hits_<P>.parquet` (who, with whom, which lots) and
`pattern_entities.parquet` (one row per organisation or buyer with every pattern it is part of; no composite score).

| id | pattern | formula (in short) | null model | ordinary explanations |
|---|---|---|---|---|
| P1 | dominant pair | two organisations meet in at least `min_joint_lots` lots in `min_joint_tenders` tenders, and one is ahead in at least `min_share` of the lots where one of them is ahead | outcomes dealt at random within each joint lot | a stronger and a weaker firm in one niche |
| P2 | rotation at a buyer | at one buyer and CPV division, `min_companies` or more organisations win in turns, take part in each other's wins, and change more often than random orders of the same wins (`max_p`) | winners shuffled within buyer and year | a buyer that spreads its orders on purpose |
| P3 | permanent runner-up | an organisation is the valid second behind the same winner in `min_second_places` lots and almost never ahead of it | none | a regular competitor that is simply more expensive |
| P4 | cheaper bid rejected, same beneficiary | the same organisation holds the best valid bid in lots where a cheaper bid within the estimate was rejected, across tenders and buyers | none | the cheaper bids missed documents |
| P5 | passive participant | an organisation bids but places no step in the live auction, again and again in lots won by the same organisation, while it does bid live elsewhere | none | a firm that bids only when it expects to win |
| P6 | estimate hugging | an organisation wins competitive lots at less than `max_below_pct` % below the estimate, again and again | none | estimates taken from that firm's price list |
| P7 | newcomer, big win | an organisation first seen after the first `warmup_days` of the data wins a large amount within `window_days` | none | a new company of an established group |
| P8 | buyer concentration | a buyer's won lots go mostly to one organisation (top-1 share) or to very few (HHI) | none | one capable supplier for a specialised buyer |
| P9 | fixed price ratio | the submitted bids of two organisations keep the same ratio from lot to lot while the prices move | the other company's prices shuffled within the pair | a common supplier price list |
| P10 | implausible companion | an organisation that places implausible bids keeps appearing in tenders won by the same organisation | none | typing errors of one firm in one market |
| P11 | relaunch won by an earlier loser | a failed tender is relaunched with the same code and an organisation rejected in (or absent from) the failed one wins | none | the failure was the buyer's, not the bidders' |
| P12 | short window habit | a buyer gives the minimum bidding time again and again, judged within one era (`era_split_year`) | none | a buyer that buys the same thing on a fixed schedule |

Thresholds should be read from the distributions in the summary, on the data at hand: the defaults are a starting point, not a standard.
The synthetic data plant one case of every pattern (`synth_truth.json`); `python -m tenderlens.synth.truth <data> <out>` checks that the engine finds them.
