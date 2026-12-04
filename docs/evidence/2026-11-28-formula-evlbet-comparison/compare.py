"""Compare fresh Formula.ba / EVLBet captures against the same-minute scan, by Betradar id."""
import collections
import glob
import itertools
import json
import statistics
import sys
from typing import Any

S, SCAN = sys.argv[1], sys.argv[2]
OU = {1364: "Under 2.5", 1415: "Over 2.5"}
rows: dict[str, dict[str, Any]] = collections.defaultdict(dict)  # br -> book -> {kickoff, home, away, mk: {market: {label: odd}}}

# --- scan books
for m in json.load(open(SCAN))["matches"]:
    if m["sport"] != "football" or not m.get("betradar_id"):
        continue
    mk = {}
    for x in m["markets"]:
        if x["market_type"] in ("1x2", "double_chance", "over_under_2_5", "btts"):
            mk[x["market_type"]] = {o["label"]: o["value"] for o in x["odds"]}
    rows[m["betradar_id"]][m["bookmaker"]] = {"ko": m["kickoff"][:16], "h": m["home_team"], "a": m["away_team"], "mk": mk}

# --- formula
ev = json.load(open(f"{S}/formula_events_football.json"))["data"]["events"]
for e in ev:
    mk = {}
    for x in e["o"].values():
        if x["b"] == 6:
            mk["1x2"] = {o["e"]: o["g"] for o in x["h"]}
        elif x["b"] == 368:
            mk["double_chance"] = {o["e"]: o["g"] for o in x["h"]}
        elif x["b"] == 443:
            ou = {OU[o["b"]]: o["g"] for o in x["h"] if o["b"] in OU}
            if len(ou) == 2:
                mk["over_under_2_5"] = ou
    cs = sorted(e["p"].values(), key=lambda c: c["c"])
    rows[e["q"]]["formula"] = {"ko": e["n"][:16], "h": cs[0]["d"], "a": cs[1]["d"], "mk": mk}
n_formula = len(ev)

# --- evlbet
ev2: dict[Any, dict[str, Any]] = {}
for f in sorted(glob.glob(f"{S}/evlbet_*_o*.json")):
    j = json.load(open(f))
    if not isinstance(j, dict):
        continue
    for s in j["Response"]:
        for c in s["Categories"]:
            for lg_ in c["Leagues"]:
                for m in lg_["Matches"]:
                    r = ev2.setdefault(m["BetxId"], {"m": m, "mk": {}})
                    b = m.get("BasicOffer")
                    if b and len(b["Odds"]) == 3:
                        r["mk"]["1x2"] = {o["Name"]: o["Odd"] for o in b["Odds"]}
                    for o in m.get("Offers") or []:
                        k = o["BetTypeKey"]
                        if k == "12008":
                            r["mk"]["double_chance"] = {x["Name"]: x["Odd"] for x in o["Odds"]}
                        elif k == "12151" and o.get("Sbv") == "2.5":
                            r["mk"]["over_under_2_5"] = {("Under 2.5" if "Under" in x["UofKey"] else "Over 2.5"): x["Odd"] for x in o["Odds"]}
                        elif k == "12016":
                            r["mk"]["btts"] = {x["Name"]: x["Odd"] for x in o["Odds"]}
with_tracker = 0
for r in ev2.values():
    m = r["m"]
    if m.get("TrackerId"):
        with_tracker += 1
        rows[m["TrackerId"]]["evlbet"] = {"ko": m["MatchStartTime"][:16], "h": m["TeamHome"], "a": m["TeamAway"], "mk": r["mk"]}
mk_counts = collections.Counter(k for r in ev2.values() for k in r["mk"])

out = {"formula_events": n_formula, "evlbet_events": len(ev2), "evlbet_with_tracker": with_tracker,
       "evlbet_market_counts": dict(mk_counts),
       "formula_market_counts": dict(collections.Counter(k for br in rows.values() if "formula" in br for k in br["formula"]["mk"]))}

books = sorted({b for br in rows.values() for b in br})
pair = {}
for new in ("formula", "evlbet"):
    for other in books:
        if other == new:
            continue
        n = ko_eq = 0
        same: collections.Counter[str] = collections.Counter()
        tot: collections.Counter[str] = collections.Counter()
        diffs: list[float] = []
        ko_bad: list[Any] = []
        for br, bk in rows.items():
            if new not in bk or other not in bk:
                continue
            n += 1
            a, b = bk[new], bk[other]
            if a["ko"] == b["ko"]:
                ko_eq += 1
            else:
                ko_bad.append((br, a["h"], a["a"], a["ko"], b["ko"]))
            for mt in ("1x2", "double_chance", "over_under_2_5", "btts"):
                pa, pb = a["mk"].get(mt), b["mk"].get(mt)
                if pa and pb and set(pa) == set(pb):
                    tot[mt] += 1
                    if pa == pb:
                        same[mt] += 1
                    diffs += [abs(pa[k] - pb[k]) for k in pa]
        pair[f"{new}~{other}"] = {"overlap": n, "kickoff_equal": ko_eq,
                                  "identical": {k: f"{same[k]}/{tot[k]}" for k in tot},
                                  "median_abs_diff": round(statistics.median(diffs), 3) if diffs else None,
                                  "kickoff_mismatch_examples": ko_bad[:6]}
out["pairs"] = pair

# baseline: identical-1x2 rate between existing scan books
base = {}
for x, y in itertools.combinations([b for b in books if b not in ("formula", "evlbet")], 2):
    t = s = 0
    for bk in rows.values():
        if x in bk and y in bk:
            pa, pb = bk[x]["mk"].get("1x2"), bk[y]["mk"].get("1x2")
            if pa and pb and set(pa) == set(pb):
                t += 1
                s += pa == pb
    if t:
        base[f"{x}~{y}"] = f"{s}/{t}"
out["baseline_identical_1x2"] = base

# best price share + indicative 2-book-or-more arbs (NOT gate-verified; identity by Betradar id only)
def arbs(include):
    found = []
    best_by = collections.Counter()
    for br, bk in rows.items():
        for mt in ("1x2", "double_chance_skip", "over_under_2_5", "btts"):
            if mt.startswith("double"):
                continue
            legs = {}
            for book, r in bk.items():
                if book not in include:
                    continue
                p = r["mk"].get(mt)
                if not p:
                    continue
                for lab, v in p.items():
                    if lab not in legs or v > legs[lab][0]:
                        legs[lab] = (v, book)
            need = {"1x2": 3, "over_under_2_5": 2, "btts": 2}[mt]
            if len(legs) != need:
                continue
            for _v, b in legs.values():
                best_by[(mt, b)] += 1
            s = sum(1 / v for v, _ in legs.values())
            if s < 1 and len({b for _, b in legs.values()}) > 1:
                found.append((round((1 / s - 1) * 100, 2), br, mt, {k: v for k, v in legs.items()},
                              next(iter(bk.values()))["h"], next(iter(bk.values()))["a"]))
    return sorted(found, reverse=True), best_by
old = [b for b in books if b not in ("formula", "evlbet")]
a_old, _ = arbs(set(old))
a_new, best = arbs(set(books))
out["indicative_arbs_existing_books"] = len(a_old)
out["indicative_arbs_with_new_books"] = len(a_new)
out["new_arbs_involving_new_books"] = [x for x in a_new if any(b in ("formula", "evlbet") for _, b in x[3].values())][:40]
out["best_price_legs"] = {f"{mt}:{b}": n for (mt, b), n in sorted(best.items())}
print(json.dumps(out, ensure_ascii=False, indent=1, default=str))

# EVLBet vs Betole detail
diff_counts: collections.Counter[float] = collections.Counter()
by_league: dict[Any, list[int]] = collections.defaultdict(lambda: [0, 0])
ratio: list[float] = []
lg = {r["m"].get("TrackerId"): r["m"]["CategoryName"] for r in ev2.values()}
for br, bk in rows.items():
    if "evlbet" in bk and "betole" in bk:
        pa, pb = bk["evlbet"]["mk"].get("1x2"), bk["betole"]["mk"].get("1x2")
        if pa and pb and set(pa) == set(pb):
            by_league[lg.get(br)][1] += 1
            if pa == pb:
                by_league[lg.get(br)][0] += 1
            else:
                for k in pa:
                    diff_counts[round(pa[k] - pb[k], 2)] += 1
            ratio.append(sum(1 / v for v in pa.values()) - sum(1 / v for v in pb.values()))
print("EVL-Betole 1x2 diff values", diff_counts.most_common(12), file=sys.stderr)
print("margin diff median", round(statistics.median(ratio), 4), file=sys.stderr)
print("by category (same/total)", sorted(by_league.items(), key=lambda x: -x[1][1])[:15], file=sys.stderr)
