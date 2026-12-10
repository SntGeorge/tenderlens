"""Synthetic procurement data: tenders, lots, bids and live auction steps in the canonical schema (``docs/data-model.md``), with planted patterns.

    python -m tenderlens.synth.generate [--out data/synthetic] [--seed 7] [--params config/synthetic.toml] [--tenders N]

Everything here is invented: buyers ("Municipality 23", "Hospital 7"), companies (made of invented syllables), codes, dates and amounts in the
currency unit ``CU``. The shapes (how many lots a tender has, how many bids a lot gets, how far below the estimate the winner usually is for a given
number of valid bids, the seasons of the year, ...) come from ``config/synthetic.toml``: rounded, shifted parameters, not the figures of any real
source. The structure (who bids where, which lots make a tender) is drawn here, never copied.

The data carry the usual faults of real procurement data on purpose, so that the tools meet them: round estimates, VAT confusion (places by the
value without VAT, the order by the price with VAT can differ), implausible bids hundreds or thousands of times the estimate, test participants,
failed tenders relaunched with the same lots, lots without a winner, spelling variants of a buyer's name, live auction steps attributed to the wrong
participant, empty fields. About one supplier in ten is a private person or sole trader and is masked from the start.

On top of this background the generator plants one known case of every pattern P1-P12 (``PLANTS`` below). The planted entities are written to
``synth_truth.json`` next to the tables, so that a test can check that the engine finds what was planted (the "known answers"). A planted case is a
constellation of facts made up to exercise a formula; it says nothing about any real company or buyer.

Outputs in the out dir (Parquet, zstd): ``buyers``, ``tenders``, ``lots``, ``bids``, ``bids_live``, plus ``synth_truth.json`` and ``_build_report.json``.
The same seed and parameters give the same files.
"""
from __future__ import annotations

import argparse
import bisect
import csv
import json
import math
import random
import tempfile
import tomllib
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import duckdb

PARAMS = Path(__file__).resolve().parents[3] / "config" / "synthetic.toml"
QS = (0.5, 0.75, 0.9, 0.99)
MASK_TEXT = "Private person or sole trader (name not published)"
TEST_NAME = "Test participant"

# ---- invented names ---------------------------------------------------------------------------------------------------------------------------

SYLLABLES = ("ka", "lo", "mer", "vin", "tas", "ru", "pel", "dor", "en", "fi", "sar", "no", "bel", "tu", "rik", "ma", "zon", "ve", "qui", "lan",
             "or", "ste", "bra", "mi", "kel", "dra", "sol", "un", "pra", "ny")
TRADES = ("Trading", "Supply", "Systems", "Engineering", "Logistics", "Medical", "Foods", "Construction", "Office", "Technologies", "Services",
          "Equipment", "Pharma", "Energy", "Print")
FORMS = ("LLC", "Ltd", "Co.", "JSC")
TYPES = ("ministry", "agency", "municipality", "hospital", "school", "university", "utility", "other")
BUYER_NAMES = {
    "ministry": "Ministry of Example Affairs {n}", "agency": "Agency of Example Affairs {n}", "municipality": "Municipality {n}",
    "hospital": "Hospital {n}", "school": "School {n}", "university": "University {n}", "utility": "Utility Company {n}", "other": "Public Body {n}",
}
DEFAULT_TYPE_SHARE = 0.03       # a buyer type whose share the parameter file leaves out (too few objects in the source) gets this share of buyers
MIN_TYPE_TENDER_SHARE = 0.05    # and every buyer type gets at least this share of the tenders, so each one has enough lots in most years
# CPV divisions (an EU classification) and a few invented item names for each
DIVISIONS = {
    "03": ("Seeds and seedlings", "Fresh vegetables"), "09": ("Diesel fuel", "Petrol", "Heating oil"), "15": ("Dairy products", "Bread", "Canned food"),
    "18": ("Work clothing", "Uniforms"), "22": ("Printed forms", "School textbooks"), "30": ("Office paper", "Printers", "Toner cartridges"),
    "31": ("Light bulbs", "Electric cable"), "33": ("Medical gloves", "Syringes", "Reagents", "Bandages", "X-ray film"), "34": ("Car spare parts", "Tyres"),
    "39": ("Office furniture", "Classroom desks"), "42": ("Pumps", "Air conditioners"), "44": ("Cement", "Paint", "Pipes"), "45": ("Road repair", "Roof repair", "Building renovation"),
    "48": ("Accounting software", "Licences"), "50": ("Vehicle maintenance", "Lift maintenance"), "55": ("Catering services", "Hotel services"),
    "60": ("Passenger transport", "Freight transport"), "71": ("Design services", "Technical supervision"), "72": ("IT support", "Website development"),
    "79": ("Audit services", "Translation services", "Security services"), "90": ("Cleaning services", "Waste collection"),
}
STATUS_TEXT = {"awarded": "Awarded", "failed": "Failed", "canceled": "Canceled", "evaluation": "Under evaluation"}
# faults put in on purpose (shares of the objects concerned); not fitted, chosen small
HOUSE_BACKGROUND = 0.03   # what the house suppliers of a type win besides their seat (measured on seed 7)
FAULTS = {"buyer_name_variant": 0.05, "no_bid_end_time": 0.01, "no_auction_time": 0.03, "no_first_value": 0.02, "test_lots": 0.002}


# ---- sampling helpers -------------------------------------------------------------------------------------------------------------------------

def sampler(q: list[float], lo: float, hi_mult: float = 1.25, qs: tuple = QS, log: bool = True):
    """Sample from a distribution given by quantiles ``q`` at ``qs``: piecewise between (0, lo), the quantiles and (1, last * hi_mult), log-linear
    (``log``) or linear."""
    knots = [(0.0, lo)] + list(zip(qs, q)) + [(1.0, q[-1] * hi_mult)]
    us = [k[0] for k in knots]

    def draw(rng: random.Random) -> float:
        u = rng.random()
        i = max(1, bisect.bisect_left(us, u))
        (u0, v0), (u1, v1) = knots[i - 1], knots[i]
        f = (u - u0) / (u1 - u0) if u1 > u0 else 0.0
        if not log:
            return v0 + f * (v1 - v0)
        a, b = math.log(max(v0, 1e-9)), math.log(max(v1, 1e-9))
        return math.exp(a + f * (b - a))
    return draw


def odd(v: float) -> float:
    """An amount with two decimals that is never a multiple of 0.25 (final prices: they must not land on round numbers by chance)."""
    v = round(v, 2)
    return round(v + 0.01, 2) if round(v * 100) % 25 == 0 else v


def round2(v: float) -> float:
    """Two significant digits: the round estimates of the faults."""
    return round(v, 1 - int(math.floor(math.log10(abs(v))))) if v else v


def pick_share(rng: random.Random, shares: dict[str, float]) -> str:
    u, acc = rng.random() * sum(shares.values()), 0.0
    for k, v in shares.items():
        acc += v
        if u <= acc:
            return k
    return k


# ---- specs --------------------------------------------------------------------------------------------------------------------------------------

@dataclass
class Bid:
    sid: int | None                 # None: test participant; a masked supplier keeps its id here and loses it in the output
    value: float = 0.0              # last value excluding VAT; set by the lot when 0
    rejected: bool = False
    first_value: float | None = None
    implausible: bool = False
    test: bool = False
    live: str | None = None         # "active", "passive" or None (decided by the lot)


@dataclass
class Lot:
    cpv: str | None
    title: str
    est: float
    bids: list[Bid] = field(default_factory=list)
    rank_all: bool = False          # places over all bids by value (a rejected bid can hold place 1)
    log: bool | None = None         # live log: None = random
    favourite: int | None = None    # a house supplier of the buyer type: the lead bid when it is valid


@dataclass
class Tender:
    buyer: str
    when: datetime
    ptype: str
    group: str
    lots: list[Lot] = field(default_factory=list)
    code: str | None = None
    window_days: float | None = None
    tid: int = 0


class Generator:
    def __init__(self, params: dict, seed: int, n_tenders: int | None = None):
        self.p, self.rng = params, random.Random(seed)
        s = params["size"]
        self.n_tenders = n_tenders or int(s["tenders"])
        self.start = datetime(int(s["start_year"]), 1, 1)
        self.years = int(s["years"])
        self.vat = float(s["vat_pct"])
        self.cur = s["currency"]
        self.rule_year = int(s["window_rule_year"])
        t, b = params["tenders"], params["bids"]
        self.lots_n = sampler(t["lots_per_tender_q"], 1)
        self.lots_by_group = {g: sampler(t[f"lots_per_tender_q_{g}"], 1) for g in ("awarded", "failed") if f"lots_per_tender_q_{g}" in t}
        self.bids_n = sampler(b["bids_per_lot_q"], 1)
        # real bids per lot as shares of 1..5 and 6+ (awarded and other tenders), when the parameter file has them
        self.real_n = {fam: b.get(f"real_per_lot_share_{fam}") for fam in ("awarded", "other")}
        self.big_n = sampler(b["real_per_lot_6plus_q"], 6, 1.5, QS[:3]) if "real_per_lot_6plus_q" in b else None
        # implausible bids: a share of the lots with bids gets some (``lots_with_implausible_share``), how many from ``implausible_per_lot_share``
        # (1, 2, 3, 4+); an older parameter file with only ``implausible_share`` (of all bids) gets one or two per lot at a matching rate
        self.imp_lots = b.get("lots_with_implausible_share")
        self.imp_n = b.get("implausible_per_lot_share")
        self.p_implausible = min(0.9, 2.0 * float(b.get("implausible_share", 0.1)))
        self.window = sampler(t["window_days_q"], 7.5, 1.3, QS[:3])
        self.drops = {int(k.split("_")[1]): sampler(v, -2.0, 1.1, (0.25, 0.5, 0.75, 0.9), log=False) for k, v in params["winner_drop_pct_q"].items()}
        self.first_ratio = sampler([min(x, 1.6) for x in b["first_ratio_q"]], 0.7, 1.0, QS[:3])
        self.implausible_ratio = sampler(b["implausible_ratio_q"], 10.5, 1.5, QS[:3])
        self.steps_n = sampler(params["live"]["steps_per_lot_q"], 1, 1.5, QS[:3])
        months = t["month_share"]
        self.month_w = [float(months.get(f"m{m:02d}", 1 / 12)) for m in range(1, 13)]
        self.names_used: set[str] = set()
        self.tenders: list[Tender] = []
        self.truth: dict[str, list[dict]] = {}
        self._make_buyers()
        self._make_suppliers()
        self.code_no = 0

    # -- entities
    def name(self) -> str:
        for _ in range(100000):
            stem = "".join(self.rng.choice(SYLLABLES) for _ in range(self.rng.choice((2, 2, 3)))).capitalize()
            n = f"{stem} {self.rng.choice(TRADES)} {self.rng.choice(FORMS)}"
            if n not in self.names_used:
                self.names_used.add(n)
                return n
        raise RuntimeError("out of names")

    def _type_shares(self) -> dict[str, float]:
        got = self.p["buyers"].get("type_share", {})
        return {ty: float(got.get(ty, DEFAULT_TYPE_SHARE)) for ty in TYPES}

    def _make_buyers(self) -> None:
        n = int(self.p["size"]["buyers"])
        self.buyers: dict[str, dict] = {}
        counter = {ty: 0 for ty in TYPES}
        shares = self._type_shares()
        for i in range(n):
            ty = pick_share(self.rng, shares)
            counter[ty] += 1
            self.buyers[f"B{i + 1:04d}"] = {"name": BUYER_NAMES[ty].format(n=counter[ty]), "type": ty}
        self.counter = counter
        ids = list(self.buyers)
        self.rng.shuffle(ids)
        # tender volumes of the buyers follow a Zipf law; the fitted exponent describes a much larger market, the demo uses half of it
        a = float(self.p["buyers"]["zipf_exponent"]) / 2
        self.buyer_w = [1 / (i + 5) ** a for i in range(len(ids))]
        self.buyer_ids = ids
        # a small type (few buyers, a type left out of the parameter file) could end up with a handful of tenders a year: its buyers' weights
        # are raised so that the type gets at least MIN_TYPE_TENDER_SHARE of all tenders; the order of the buyers within a type stays
        tot = sum(self.buyer_w)
        for ty in TYPES:
            idx = [i for i, b in enumerate(ids) if self.buyers[b]["type"] == ty]
            got = sum(self.buyer_w[i] for i in idx) / tot
            if idx and got < MIN_TYPE_TENDER_SHARE:
                f = MIN_TYPE_TENDER_SHARE * (1 - got) / (got * (1 - MIN_TYPE_TENDER_SHARE))
                for i in idx:
                    self.buyer_w[i] *= f
                tot = sum(self.buyer_w)

    def new_buyer(self, ty: str) -> str:
        bid = f"B{len(self.buyers) + 1:04d}"
        self.counter[ty] += 1
        self.buyers[bid] = {"name": BUYER_NAMES[ty].format(n=self.counter[ty]), "type": ty}
        return bid

    def _make_suppliers(self) -> None:
        s = self.p["size"]
        n = int(s["suppliers"])
        self.suppliers: dict[int, dict] = {}
        divs = list(DIVISIONS)
        span = 365 * self.years
        for i in range(n):
            sid = 7000001 + i
            self.suppliers[sid] = {"name": self.name(), "divs": self.rng.sample(divs, self.rng.randint(1, 3)),
                                   "joined": self.start + timedelta(days=int(span * self.rng.random() ** 2.5)), "passive": self._passivity(),
                                   "masked": self.rng.random() < float(s["masked_supplier_share"])}
        self.by_div: dict[str, list[int]] = {d: [] for d in divs}
        for sid, sp in self.suppliers.items():
            for d in sp["divs"]:
                self.by_div[d].append(sid)
        rank = list(self.suppliers)
        self.rng.shuffle(rank)
        # supplier sizes follow a power law; within one division of goods the demo uses half of the fitted rank-size exponent
        a = float(self.p["suppliers"]["power_exponent"]) / 2
        self.weight = {sid: 1 / (i + 10) ** a for i, sid in enumerate(rank)}
        target = self.p["bids"].get("masked_share")   # the masked suppliers' weights are scaled so that they place about this share of the bids
        wm = sum(w for x, w in self.weight.items() if self.suppliers[x]["masked"])
        wo = sum(w for x, w in self.weight.items() if not self.suppliers[x]["masked"])
        if target and wm and wo:
            m = float(target) * wo / ((1 - float(target)) * wm)
            self.weight = {x: w * (m if self.suppliers[x]["masked"] else 1.0) for x, w in self.weight.items()}
        organisations = [x for x in self.suppliers if not self.suppliers[x]["masked"]]
        self.implausible_pool = self.rng.sample(organisations, max(4, n // 60))
        # concentration by buyer type: every type has ten "house" suppliers (the first ones it favours most); in a share of the type's lots one of
        # them bids and is the one to beat. The ten then take the top places of the type's winners, and their share of its won lots is about
        # that share of lots plus a little from the background: the share is ``suppliers.top10_share_by_type`` less HOUSE_BACKGROUND.
        target = self.p["suppliers"].get("top10_share_by_type", {})
        self.house = {ty: self.rng.sample(organisations, 10) for ty in sorted(target)}
        self.house_q = {ty: max(0.0, float(target[ty]) - HOUSE_BACKGROUND) for ty in sorted(target)}

    def _passivity(self) -> float:
        """How often a company places no step in a live auction: a quarter are offline bidders (almost never live), the rest bid live mostly.
        The mean matches ``live.passive_share``."""
        share = float(self.p["live"]["passive_share"])
        return 0.9 if self.rng.random() < 0.25 else max(0.0, (share - 0.25 * 0.9) / 0.75)

    def new_supplier(self, joined: datetime | None = None) -> int:
        sid = max(self.suppliers) + 1
        self.suppliers[sid] = {"name": self.name(), "divs": [], "joined": joined or self.start, "passive": 0.1, "masked": False}
        return sid

    # -- background
    def item(self, div: str | None = None) -> tuple[str | None, str]:
        d = div or self.rng.choice(list(DIVISIONS))
        title = self.rng.choice(DIVISIONS[d])
        if self.rng.random() < float(self.p["lots"]["without_cpv_share"]) and div is None:
            return None, title
        return f"{d}{self.rng.randint(10, 99)}0000", title

    def est(self, btype: str | None = None) -> float:
        e = self.p["estimates"]
        mu, sd = e["log_mean"].get(btype or "all", e["log_mean"]["all"]), e["log_sd"].get(btype or "all", e["log_sd"]["all"])
        v = math.exp(self.rng.gauss(float(mu), float(sd))) + 1
        return round2(v) if self.rng.random() < float(e["round_share"]) else odd(v)   # many estimates are round numbers, as in real budgets

    def n_real(self, group: str) -> int:
        """How many real bids a lot gets: from the shares of 1..5 and 6+ when the parameter file has them, else from ``bids_per_lot_q``."""
        shares = self.real_n["awarded" if group == "awarded" else "other"] or self.real_n["awarded"]
        if not shares or self.big_n is None:
            return max(1, round(self.bids_n(self.rng)))
        k = pick_share(self.rng, shares)
        return max(6, round(self.big_n(self.rng))) if k.endswith("_plus") else int(k[1:])

    def p_rejected(self, n: int) -> float:
        """The chance that a real bid is rejected, by the number of real bids in its lot (awarded tenders)."""
        b = self.p["bids"]
        by_n = b.get("rejected_by_n")
        if not by_n:
            return float(b["rejected_share"]) * 0.55
        return float(by_n.get(f"n{n}", by_n.get("n5_plus", 0.2)) if n < 5 else by_n.get("n5_plus", 0.2))

    def implausible_bidders(self) -> list[int]:
        """The companies that place implausible bids in one lot (none in most lots), each at most once."""
        if self.imp_lots is None or not self.imp_n:
            k = sum(1 for _ in range(2 if self.rng.random() < 0.3 else 1) if self.rng.random() < self.p_implausible)
        elif self.rng.random() >= float(self.imp_lots):
            return []
        else:
            n = pick_share(self.rng, self.imp_n)
            k = self.rng.randint(4, 6) if n.endswith("_plus") else int(n[1:])
        return self.rng.sample(self.implausible_pool, min(k, len(self.implausible_pool)))

    def when(self) -> datetime:
        """A publication time: every year of the period equally likely (the synthetic data have no gaps of collection), the months follow
        ``tenders.month_share`` (the end-of-year peak)."""
        year = self.start.year + self.rng.randrange(self.years)
        month = self.rng.choices(range(1, 13), self.month_w)[0]
        day = self.rng.randint(1, 28)
        return datetime(year, month, day, self.rng.randint(9, 17), self.rng.randint(0, 59), self.rng.randint(0, 59))

    def bidders(self, div: str | None, when: datetime, k: int) -> list[int]:
        pool = [s for s in (self.by_div.get(div) or list(self.suppliers)) if self.suppliers[s]["joined"] <= when and s in self.weight]
        if len(pool) < k:
            pool = [s for s in self.weight if self.suppliers[s]["joined"] <= when] or list(self.weight)
        out: list[int] = []
        w = [self.weight[s] for s in pool]
        while len(out) < min(k, len(pool)):
            s = self.rng.choices(pool, w)[0]
            if s not in out:
                out.append(s)
        return out

    def background(self) -> None:
        b = self.p["bids"]
        for _ in range(self.n_tenders):
            when = self.when()
            buyer = self.rng.choices(self.buyer_ids, self.buyer_w)[0]
            t = Tender(buyer=buyer, when=when, ptype=pick_share(self.rng, self.p["tenders"]["type_share"]).capitalize(),
                       group=pick_share(self.rng, self.p["tenders"]["status_share"]))
            div = self.rng.choice(list(DIVISIONS))
            draw = self.lots_by_group.get(t.group, self.lots_n)
            n_lots = min(int(self.p["size"]["max_lots_per_tender"]), max(1, round(draw(self.rng))))
            for _ in range(n_lots):
                cpv, title = self.item(div if self.rng.random() < 0.8 else None)
                lot = Lot(cpv, title, self.est(self.buyers[buyer]["type"]))
                if t.group != "canceled" or self.rng.random() < 0.3:
                    k = self.n_real(t.group)
                    who = self.bidders(cpv[:2] if cpv else div, when, k)
                    ty = self.buyers[buyer]["type"]
                    fav = None
                    if ty in self.house and self.rng.random() < self.house_q[ty]:   # a house supplier of the buyer type takes a seat and is the one to beat
                        fav = self.rng.choices(self.house[ty], [1 / (i + 1) for i in range(10)])[0]
                        if fav not in who:   # it takes the seat of a named company, so the masked share of bids stays as set
                            named = [i for i, x in enumerate(who) if not self.suppliers[x]["masked"]]
                            who[named[-1] if named else -1] = fav
                    for sid in who:
                        lot.bids.append(Bid(sid, rejected=sid != fav and self.rng.random() < self.p_rejected(len(who))))
                    lot.favourite = fav
                    # implausible bids come from a small pool of companies (``lots_with_implausible_share`` of the lots get some)
                    for sid in self.implausible_bidders():
                        lot.bids.append(Bid(sid, implausible=True, rejected=self.rng.random() < 0.95))
                    if self.rng.random() < FAULTS["test_lots"]:
                        lot.bids.append(Bid(None, test=True))
                t.lots.append(lot)
            self.tenders.append(t)
        # failed tenders: most bids rejected (``rejected_failed``; all of them when the file has no such value); some are relaunched with the
        # same code and the same lots
        keep = 1.0 - float(b.get("rejected_failed", 1.0))
        relaunch = float(self.p["tenders"]["relaunch_share_of_codes"]) / max(0.05, float(self.p["tenders"]["status_share"]["failed"]))
        for t in list(self.tenders):
            if t.group == "failed":
                for lot in t.lots:
                    for x in lot.bids:
                        x.rejected = x.rejected or x.implausible or self.rng.random() >= keep
                if self.rng.random() < relaunch:
                    self.relaunch(t)

    def relaunch(self, f: Tender, winner: int | None = None, loser_was_rejected: bool = True) -> Tender:
        f.code = f.code or self.code(f.when)
        last = datetime(self.start.year + self.years - 1, 12, 31, 17)   # a relaunch stays inside the generator's years
        when = f.when + timedelta(days=self.rng.randint(20, 60))
        when = when if when <= last else max(f.when + timedelta(hours=1), min(when, last))
        r = Tender(buyer=f.buyer, when=when, ptype=f.ptype, group="awarded", code=f.code)
        for lot in f.lots:
            nl = Lot(lot.cpv, lot.title, lot.est)
            pool = [s for s in (self.by_div.get(lot.cpv[:2]) if lot.cpv else None) or list(self.weight) if self.suppliers[s]["joined"] <= r.when]
            others = self.rng.sample(pool, min(2, len(pool)))
            if winner is not None:
                nl.bids.append(Bid(winner, value=self.price(nl.est, 3.0)))
                nl.bids += [Bid(s, value=self.price(nl.est, 1.0)) for s in others if s != winner]
            else:
                nl.bids += [Bid(s) for s in others]
            r.lots.append(nl)
        self.tenders.append(r)
        return r

    def code(self, when: datetime) -> str:
        self.code_no += 1
        return f"SYN-{when.year}-{self.code_no:05d}"

    def price(self, est: float, drop_pct: float) -> float:
        """Value excluding VAT whose price including VAT is ``drop_pct`` percent below the estimate."""
        return round(est * (1 - drop_pct / 100) / (1 + self.vat / 100), 2)

    def plant(self) -> None:
        for name, fn in PLANTS.items():
            self.truth[name] = fn(self)

    # -- finishing: places, prices, live log, ids, rows
    def buyer_name(self, buyer: str) -> str:
        """The buyer's name as written in one tender: mostly the canonical name, sometimes a variant spelling (a fault of real data)."""
        n = self.buyers[buyer]["name"]
        if self.rng.random() >= FAULTS["buyer_name_variant"]:
            return n
        return self.rng.choice((n.upper(), n.replace(" ", "  ", 1), n + ".", n.replace(" ", " No. ", 1) if n.split()[-1].isdigit() else n.lower()))

    def finish(self) -> dict[str, list[tuple]]:
        rows: dict[str, list[tuple]] = {k: [] for k in ("tenders", "lots", "bids", "bids_live")}
        self.tenders.sort(key=lambda t: t.when)
        b = self.p["bids"]
        for i, t in enumerate(self.tenders):
            t.tid = 900001 + i   # far from the small numbers of a real system: a synthetic number is never read as a real one
        for t in self.tenders:
            code = t.code or self.code(t.when)
            wd = t.window_days if t.window_days is not None else self._window(t.when)
            end = (t.when + timedelta(days=wd)).replace(microsecond=0)
            end_out = None if self.rng.random() < FAULTS["no_bid_end_time"] else end
            auction = None if self.rng.random() < FAULTS["no_auction_time"] else end + timedelta(days=1, hours=2)
            rows["tenders"].append((t.tid, code, f"{t.lots[0].title} and other items" if len(t.lots) > 1 else t.lots[0].title, t.buyer,
                                    self.buyer_name(t.buyer), t.ptype, STATUS_TEXT[t.group], t.group, t.when, end_out, auction))
            for lot_no, lot in enumerate(t.lots, 1):
                rows["lots"].append((t.tid, lot_no, lot.title, lot.cpv, round(lot.est, 2), self.cur))
                self._finish_lot(t, lot_no, lot, end, rows, b)
        return rows

    def _window(self, when: datetime) -> float:
        """Days to the bid deadline. Before ``window_rule_year`` a share of the windows is short; from it on the minimum is respected."""
        t = self.p["tenders"]
        if "short_window_share_all" in t:   # the early-era rate that gives the overall share (the years are equally likely)
            rate = min(0.9, float(t["short_window_share_all"]) * self.years / max(1, self.rule_year - self.start.year))
        else:
            rate = float(t["short_window_share_early"])
        if when.year < self.rule_year and self.rng.random() < rate:
            return round(self.rng.uniform(3, 7.3), 3)
        return round(max(7.6, self.window(self.rng)), 3)

    def _finish_lot(self, t: Tender, lot_no: int, lot: Lot, end: datetime, rows: dict, b: dict) -> None:
        est = lot.est
        real = [x for x in lot.bids if not x.implausible and not x.test]
        if not lot.bids:
            return
        # values of real bids: the cheapest valid one sits at the winner's drop for this number of valid bids, the others a few percent above it
        todo = [x for x in real if x.value == 0]
        if todo:
            free = [x for x in todo if not x.rejected]
            nv = min(5, max(1, len([x for x in real if not x.rejected])))
            best = self.price(est, min(95.0, self.drops[nv](self.rng)))
            fav = [x for x in free if x.sid == lot.favourite] if lot.favourite is not None else []
            lead = fav[0] if fav else self.rng.choice(free or todo)
            for x in todo:
                x.value = best if x is lead else round(best * (1 + self.rng.uniform(0.005, 0.18)), 2)
            rej = [x for x in todo if x.rejected and x is not lead]
            if rej and free and self.rng.random() < 0.025:   # now and then the cheapest bid is the rejected one (places then follow the value)
                rej[0].value = round(best * self.rng.uniform(0.9, 0.99), 2)
                lot.rank_all = True
        for x in lot.bids:
            if x.implausible:
                x.value = round(est * self.implausible_ratio(self.rng), 2)
            if x.test:
                x.value = round(est * 0.5, 2)
            if x.first_value is None:
                at_est = round(est / (1 + self.vat / 100), 2)
                if x.implausible or x.test:
                    x.first_value = x.value
                elif self.rng.random() < float(b["first_at_estimate_share"]):
                    x.first_value = max(at_est, x.value)
                else:
                    x.first_value = max(x.value, round(at_est * self.first_ratio(self.rng), 2))
        # places: valid real bids by value, then the rest (rejected, implausible) by value; ``rank_all`` ranks every real bid by value
        if lot.rank_all:
            order = sorted([x for x in lot.bids if not x.test], key=lambda x: x.value)
        else:
            order = (sorted([x for x in lot.bids if not x.test and not x.rejected and not x.implausible], key=lambda x: x.value)
                     + sorted([x for x in lot.bids if not x.test and (x.rejected or x.implausible)], key=lambda x: x.value))
        place = {id(x): i + 1 for i, x in enumerate(order)}
        vat_on = self.rng.random() < float(b["vat_share"])
        if not vat_on:   # values were set as prices excluding VAT: without VAT the value is the whole price
            for x in lot.bids:
                x.value, x.first_value = round(x.value * (1 + self.vat / 100), 2), round(x.first_value * (1 + self.vat / 100), 2)
        for x in lot.bids:   # final prices off the round numbers
            while round(x.value * (1 + (self.vat if vat_on else 0.0) / 100) * 100) % 25 == 0:
                x.value = round(x.value + 0.01, 2)
        for row_no, x in enumerate(lot.bids, 1):
            vat = self.vat if vat_on else 0.0
            masked = x.sid is not None and self.suppliers[x.sid]["masked"]
            sid = None if (masked or x.test) else x.sid
            name = TEST_NAME if x.test else (MASK_TEXT if masked else self.suppliers[x.sid]["name"])
            fv = None if self.rng.random() < FAULTS["no_first_value"] and not x.implausible else x.first_value
            rows["bids"].append((t.tid, lot_no, row_no, place.get(id(x)), sid, name, masked, x.test, round(est, 2), fv, None if fv is None else vat,
                                 None if fv is None else round(fv * (1 + vat / 100), 2), x.value, vat, round(x.value * (1 + vat / 100), 2), self.cur,
                                 x.rejected, "Rejected" if x.rejected else "Participant"))
        # live log: a share of the awarded lots with a valid bid; passive bidders place no step
        valid = [x for x in real if not x.rejected]
        if not valid or t.group != "awarded":
            return
        # lots with a live log are a share of all lots with bids; only awarded lots get one here, so the share among them is higher
        share = min(0.95, float(self.p["live"]["lots_with_log_share"]) / float(self.p["tenders"]["status_share"]["awarded"]))
        has_log = lot.log if lot.log is not None else self.rng.random() < share
        if not has_log:
            return
        win = min(valid, key=lambda x: x.value)
        act = []
        for x in valid:
            p = self.suppliers[x.sid]["passive"] if x.sid is not None else float(self.p["live"]["passive_share"])
            mode = x.live or ("active" if x is win or self.rng.random() >= p else "passive")
            if mode == "active":
                act.append(x)
        if len(act) < 1:
            return
        n = max(len(act), round(self.steps_n(self.rng)))
        top = max(x.first_value for x in act)
        when = end + timedelta(days=1, hours=2)
        steps = []
        for k in range(n):
            x = act[k % len(act)]
            frac = (k + 1) / n
            v = round(top - (top - x.value) * frac, 2) if k < n - len(act) else x.value
            steps.append((x, max(v, x.value)))
        steps.sort(key=lambda s: -s[1])
        wrong = float(self.p["live"].get("attributed_by_value_share", 0.0))
        planted = lot.log is not None   # the steps of planted lots stay right: their pattern is about who bid live
        for k, (x, v) in enumerate(steps, 1):
            sid = None if self.suppliers.get(x.sid, {}).get("masked") else x.sid
            if not planted and len(act) > 1 and self.rng.random() < wrong:   # a fault of the source: the step is attributed to another participant
                other = self.rng.choice([y for y in act if y is not x])
                sid = None if self.suppliers.get(other.sid, {}).get("masked") else other.sid
            rows["bids_live"].append((t.tid, lot_no, k, sid, when + timedelta(seconds=20 * k + self.rng.randint(0, 15)), v, self.cur))


# ---- planted cases ----------------------------------------------------------------------------------------------------------------------------
# Each function adds tenders to the generator and returns the entities a correct engine must find (ids only; names are in the tables).

def _date(g: Generator, year_offset: float, spread_days: int = 300) -> datetime:
    return g.start + timedelta(days=int(365 * year_offset) + g.rng.randint(0, spread_days), hours=g.rng.randint(9, 17))


def _lot(g: Generator, div: str, est_mult: float = 1.0) -> Lot:
    cpv, title = g.item(div)
    return Lot(cpv, title, odd(g.est() * est_mult + 50))


def _fillers(g: Generator, lot: Lot, when: datetime, k: int, exclude: set[int], drop: float = 1.0) -> None:
    for s in g.bidders(lot.cpv[:2], when, k + len(exclude)):
        if s not in exclude and k > 0:
            lot.bids.append(Bid(s, value=g.price(lot.est, drop * g.rng.uniform(0.2, 0.9))))
            k -= 1


def plant_p1(g: Generator) -> list[dict]:
    a, b = g.new_supplier(), g.new_supplier()
    for i in range(5):
        when = _date(g, 1 + i * 0.6, 150)
        t = Tender(g.rng.choice(g.buyer_ids[:20]), when, "Goods", "awarded")
        for _ in range(3):
            lot = _lot(g, "30")
            lot.bids.append(Bid(a, value=g.price(lot.est, 12)))
            lot.bids.append(Bid(b, value=g.price(lot.est, 8), rejected=g.rng.random() < 0.5))
            _fillers(g, lot, when, 1, {a, b}, drop=6)
            t.lots.append(lot)
        g.tenders.append(t)
    return [{"supplier_id": a, "other_supplier_id": b}]


def plant_p2(g: Generator) -> list[dict]:
    buyer = g.new_buyer("hospital")
    cs = [g.new_supplier() for _ in range(3)]
    for i in range(18):
        w = cs[i % 3]
        when = g.start + timedelta(days=60 + i * 70 + g.rng.randint(0, 20), hours=11)
        t = Tender(buyer, when, "Goods", "awarded")
        lot = _lot(g, "33")
        for c in cs:
            lot.bids.append(Bid(c, value=g.price(lot.est, 9 if c == w else g.rng.uniform(2, 6))))
        t.lots.append(lot)
        g.tenders.append(t)
    return [{"buyer_id": buyer, "cpv_division": "33", "supplier_ids": cs}]


def plant_p3(g: Generator) -> list[dict]:
    w, x = g.new_supplier(), g.new_supplier()
    for i in range(5):
        when = _date(g, 0.8 + i * 0.7, 150)
        t = Tender(g.rng.choice(g.buyer_ids[:30]), when, "Goods", "awarded")
        for _ in range(3):
            lot = _lot(g, "44")
            lot.bids.append(Bid(w, value=g.price(lot.est, 10)))
            lot.bids.append(Bid(x, value=g.price(lot.est, 9.2)))
            _fillers(g, lot, when, 1, {w, x}, drop=7)
            t.lots.append(lot)
        g.tenders.append(t)
    return [{"supplier_id": x, "winner_id": w}]


def plant_p4(g: Generator) -> list[dict]:
    w = g.new_supplier()
    buyers = g.rng.sample(g.buyer_ids[:25], 3)
    for i in range(5):
        when = _date(g, 1 + i * 0.8, 120)
        t = Tender(buyers[i % 3], when, "Goods", "awarded")
        lot = _lot(g, "15")
        lot.rank_all = True
        lot.bids.append(Bid(w, value=g.price(lot.est, 4)))
        cheap = g.bidders("15", when, 2)
        lot.bids.append(Bid(cheap[0], value=g.price(lot.est, 15), rejected=True))
        if len(cheap) > 1:
            lot.bids.append(Bid(cheap[1], value=g.price(lot.est, 2)))
        t.lots.append(lot)
        g.tenders.append(t)
    return [{"supplier_id": w}]


def plant_p5(g: Generator) -> list[dict]:
    w, x = g.new_supplier(), g.new_supplier()
    for i in range(4):
        when = _date(g, 1.5 + i * 0.8, 100)
        t = Tender(g.rng.choice(g.buyer_ids[:30]), when, "Goods", "awarded")
        for _ in range(2):
            lot = _lot(g, "09")
            lot.log = True
            lot.bids.append(Bid(w, value=g.price(lot.est, 6), live="active"))
            lot.bids.append(Bid(x, value=g.price(lot.est, 1.5), live="passive"))
            t.lots.append(lot)
        g.tenders.append(t)
    for i in range(14):   # elsewhere x bids live like anybody else
        when = _date(g, 1 + i * 0.3, 60)
        t = Tender(g.rng.choice(g.buyer_ids), when, "Goods", "awarded")
        lot = _lot(g, "09")
        lot.log = True
        lot.bids.append(Bid(x, value=g.price(lot.est, g.rng.uniform(2, 9)), live="active"))
        _fillers(g, lot, when, 2, {x, w}, drop=8)
        for y in lot.bids[1:]:
            y.live = "active"
        t.lots.append(lot)
        g.tenders.append(t)
    return [{"supplier_id": x, "winner_id": w}]


def plant_p6(g: Generator) -> list[dict]:
    w = g.new_supplier()
    for i in range(6):
        when = _date(g, 0.5 + i * 0.8, 120)
        t = Tender(g.rng.choice(g.buyer_ids[:40]), when, "Works", "awarded")
        for _ in range(3):
            lot = _lot(g, "45")
            lot.bids.append(Bid(w, value=g.price(lot.est, g.rng.uniform(0.1, 0.9))))
            for s in g.bidders("45", when, 3):
                if s != w:
                    lot.bids.append(Bid(s, value=g.price(lot.est, g.rng.uniform(-6, -1))))
                    break
            t.lots.append(lot)
        g.tenders.append(t)
    return [{"supplier_id": w}]


def plant_p7(g: Generator) -> list[dict]:
    first = g.start + timedelta(days=365 * 3 + 40, hours=10)
    n = g.new_supplier(joined=first)
    for i in range(3):
        when = first + timedelta(days=i * 25)
        t = Tender(g.rng.choice(g.buyer_ids[:10]), when, "Works", "awarded")
        lot = _lot(g, "45", est_mult=400)
        lot.bids.append(Bid(n, value=g.price(lot.est, 2)))
        _fillers(g, lot, when, 1, {n}, drop=1)
        t.lots.append(lot)
        g.tenders.append(t)
    return [{"supplier_id": n}]


def plant_p8(g: Generator) -> list[dict]:
    buyer = g.new_buyer("municipality")
    top = g.new_supplier()
    for i in range(26):
        when = _date(g, 0.3 + i * 0.2, 60)
        t = Tender(buyer, when, "Goods", "awarded")
        lot = _lot(g, "90")
        if i % 4 != 3:
            lot.bids.append(Bid(top, value=g.price(lot.est, 7)))
        _fillers(g, lot, when, 2, {top}, drop=4)
        t.lots.append(lot)
        g.tenders.append(t)
    return [{"buyer_id": buyer, "supplier_id": top}]


def plant_p9(g: Generator) -> list[dict]:
    a, b = g.new_supplier(), g.new_supplier()
    for i in range(4):
        when = _date(g, 1.2 + i * 0.9, 120)
        t = Tender(g.rng.choice(g.buyer_ids[:30]), when, "Goods", "awarded")
        for _ in range(2):
            lot = _lot(g, "33")
            fa = round(lot.est / 1.2 * g.rng.uniform(0.7, 0.97), 2)
            lot.bids.append(Bid(a, value=round(fa * 0.95, 2), first_value=fa))
            lot.bids.append(Bid(b, value=round(fa * 1.04 * 0.97, 2), first_value=round(fa * 1.04, 2)))
            _fillers(g, lot, when, 1, {a, b}, drop=1)
            t.lots.append(lot)
        g.tenders.append(t)
    return [{"supplier_id": a, "other_supplier_id": b}]


def plant_p10(g: Generator) -> list[dict]:
    j, w = g.new_supplier(), g.new_supplier()
    for i in range(6):
        when = _date(g, 0.6 + i * 0.8, 120)
        t = Tender(g.rng.choice(g.buyer_ids[:30]), when, "Goods", "awarded")
        lot = _lot(g, "34")
        lot.bids.append(Bid(w, value=g.price(lot.est, 5)))
        lot.bids.append(Bid(j, implausible=True))
        _fillers(g, lot, when, 1, {j, w}, drop=2)
        t.lots.append(lot)
        g.tenders.append(t)
    return [{"supplier_id": j, "winner_id": w}]


def plant_p11(g: Generator) -> list[dict]:
    w = g.new_supplier()
    buyers = g.rng.sample(g.buyer_ids[:30], 2)
    for i in range(4):
        when = _date(g, 1 + i * 1.1, 100)
        f = Tender(buyers[i % 2], when, "Goods", "failed")
        lot = _lot(g, "39")
        lot.bids.append(Bid(w, value=g.price(lot.est, 5), rejected=True))
        _fillers(g, lot, when, 1, {w}, drop=3)
        for x in lot.bids:
            x.rejected = True
        f.lots.append(lot)
        g.tenders.append(f)
        g.relaunch(f, winner=w)
    return [{"supplier_id": w}]


def plant_p12(g: Generator) -> list[dict]:
    buyer = g.new_buyer("school")
    for i in range(14):
        when = g.start + timedelta(days=30 + i * 60, hours=10)
        t = Tender(buyer, when, "Goods", "awarded", window_days=round(g.rng.uniform(3, 6.5), 3) if i % 5 else 15.0)
        lot = _lot(g, "22")
        _fillers(g, lot, when, 2, set(), drop=6)
        t.lots.append(lot)
        g.tenders.append(t)
    return [{"buyer_id": buyer, "era": "early"}]


PLANTS = {"P1": plant_p1, "P2": plant_p2, "P3": plant_p3, "P4": plant_p4, "P5": plant_p5, "P6": plant_p6, "P7": plant_p7, "P8": plant_p8,
          "P9": plant_p9, "P10": plant_p10, "P11": plant_p11, "P12": plant_p12}


# ---- writing --------------------------------------------------------------------------------------------------------------------------------

SCHEMA = {
    "buyers": "buyer_id VARCHAR, name VARCHAR, buyer_type VARCHAR",
    "tenders": ("tid BIGINT, code VARCHAR, title VARCHAR, buyer_id VARCHAR, buyer_name VARCHAR, procurement_type VARCHAR, status VARCHAR, status_group VARCHAR, "
                "publish_time TIMESTAMP, bid_end_time TIMESTAMP, auction_time TIMESTAMP"),
    "lots": "tid BIGINT, lot_no BIGINT, title VARCHAR, cpv VARCHAR, estimated_price DECIMAL(18,2), currency VARCHAR",
    "bids": ("tid BIGINT, lot_no BIGINT, row_no BIGINT, place BIGINT, supplier_id BIGINT, supplier_name VARCHAR, is_masked BOOLEAN, is_test_participant BOOLEAN, "
             "estimated_price DECIMAL(18,2), first_value DECIMAL(18,2), first_vat_pct DECIMAL(9,4), first_price DECIMAL(18,2), last_value DECIMAL(18,2), "
             "last_vat_pct DECIMAL(9,4), last_price DECIMAL(18,2), currency VARCHAR, rejected BOOLEAN, participant_status VARCHAR"),
    "bids_live": "tid BIGINT, lot_no BIGINT, step_no BIGINT, supplier_id BIGINT, time TIMESTAMP, value DECIMAL(18,2), currency VARCHAR",
}
ORDER = {"buyers": "buyer_id", "tenders": "tid", "lots": "tid, lot_no", "bids": "tid, lot_no, row_no", "bids_live": "tid, lot_no, step_no"}


def write(rows: dict[str, list[tuple]], out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    with tempfile.TemporaryDirectory() as tmp:
        for name, cols in SCHEMA.items():
            path = Path(tmp) / f"{name}.csv"
            with path.open("w", newline="", encoding="utf-8") as fh:
                csv.writer(fh).writerows([["" if v is None else (v.isoformat(sep=" ") if isinstance(v, datetime) else v) for v in r] for r in rows[name]])
            types = {c.split(" ")[0]: " ".join(c.split(" ")[1:]) for c in cols.split(", ")}
            src = (f"read_csv('{path}', header = false, columns = {json.dumps(types)}, nullstr = '', quote = '\"')" if rows[name]
                   else "(SELECT " + ", ".join(f"CAST(NULL AS {t}) AS {c}" for c, t in types.items()) + " LIMIT 0)")
            con.execute(f"COPY (SELECT * FROM {src} ORDER BY {ORDER[name]}) TO '{out / (name + '.parquet')}' (FORMAT PARQUET, COMPRESSION ZSTD)")


def generate(out: str | Path = "data/synthetic", seed: int = 7, params: str | Path = PARAMS, n_tenders: int | None = None) -> dict:
    p = tomllib.loads(Path(params).read_text(encoding="utf-8"))
    g = Generator(p, seed, n_tenders)
    g.background()
    g.plant()
    rows = g.finish()
    rows["buyers"] = [(k, v["name"], v["type"]) for k, v in g.buyers.items()]
    out = Path(out)
    write(rows, out)
    (out / "synth_truth.json").write_text(json.dumps({"seed": seed, "note": "planted cases (made up); ids refer to the synthetic tables",
                                                      "patterns": g.truth}, indent=1) + "\n", encoding="utf-8")
    report = {"built_at": f"synthetic, seed {seed}", "synthetic": True, "seed": seed, **{k: len(v) for k, v in rows.items()}}
    (out / "_build_report.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default="data/synthetic")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--params", default=str(PARAMS))
    ap.add_argument("--tenders", type=int, default=None)
    a = ap.parse_args(argv)
    print(json.dumps(generate(a.out, a.seed, a.params, a.tenders)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
