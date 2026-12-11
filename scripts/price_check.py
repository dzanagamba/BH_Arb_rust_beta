"""Cross-book price check: flag a wrong market or a swapped label by its price.

A mapping mistake (the registry reads the wrong source id, or a book's outcome
labels are swapped) does not raise an error; it makes one book's odds disagree
with everyone else's for the same real match. This script finds those gaps.

For every group the matcher certifies as ``verified`` it takes each book's
complete outcome set per market, removes the bookmaker margin (normalises the
implied probabilities to the true total), and compares each book with the
median of the others. A gap above ``--threshold`` is an outlier.

    python scripts/price_check.py                       # cache/last_scan.json
    python scripts/price_check.py --live                # cache/last_live_scan.json
    python scripts/price_check.py --threshold 0.08 --status verified,suggested

It reads a scan file, so it works on any stored scan and needs no network.
Exit code is 1 when an outlier is found, so it can gate a check.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config.settings import price_source  # noqa: E402
from engine.market_consensus import devigged, find_outliers  # noqa: E402
from engine.matcher import MatchMatcher  # noqa: E402
from models.schemas import MarketType, Match  # noqa: E402

CACHE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "cache")


# ─── M10-5: explain an outlier ────────────────────────────────────────────────
# A price guard drops an outlier board, but the operator needs to know *why*: a
# stale price, a mis-mapped market, a swapped home/away or a genuinely different
# book. These flags classify; they never excuse a price and never touch the guard.
STALE_SECONDS = 60.0
SWAP_TYPES = {
    MarketType.MATCH_RESULT,
    MarketType.DOUBLE_CHANCE,
}
_TOTAL_PREFIX = ("over_under_", "first_half_over_under_")


def _line_of(market_type: MarketType) -> float | None:
    """``over_under_2_5`` → 2.5. The line lives in the market id, not a table."""
    name = market_type.value
    if not name.startswith(_TOTAL_PREFIX):
        return None
    tail = name.rsplit("_", 2)[-2:]
    try:
        return float(".".join(tail))
    except ValueError:
        return None


def _entry(match: Match, market) -> dict:
    return {
        "source": price_source(match.bookmaker),
        "book": match.bookmaker,
        "home": match.home_team,
        "away": match.away_team,
        "probs": devigged(market) or {},
        "fetched_at": match.fetched_at,
        "source_updated_at": market.source_updated_at,
    }


def _boards(group) -> dict[tuple, list[dict]]:
    boards: dict[tuple, list[dict]] = defaultdict(list)
    for match in group.matches:
        for market in match.markets:
            if devigged(market) is None:
                continue
            boards[(market.market_type, market.settlement, market.period)].append(
                _entry(match, market)
            )
    return boards


def _median_time(values) -> object | None:
    present = sorted(value for value in values if value is not None)
    return present[len(present) // 2] if present else None


def explain_outliers(groups, threshold: float = 0.10) -> list[dict]:
    """Every outlier board with all sources, timestamps and its flags (M10-5)."""
    explained: list[dict] = []
    for group in groups:
        boards = _boards(group)
        for key, entries in boards.items():
            market_type, settlement, period = key
            sources = {entry["source"] for entry in entries}
            if len(sources) < 3:
                continue
            labels = sorted({label for entry in entries for label in entry["probs"]})
            medians = {
                label: sorted(
                    entry["probs"][label] for entry in entries if label in entry["probs"]
                )[len([e for e in entries if label in e["probs"]]) // 2]
                for label in labels
            }
            gapped = [
                (entry, label)
                for entry in entries
                for label in entry["probs"]
                if abs(entry["probs"][label] - medians[label]) > threshold
            ]
            if not gapped:
                continue
            board_time = _median_time([entry["fetched_at"] for entry in entries])
            newest_updated = max(
                (entry["source_updated_at"] for entry in entries if entry["source_updated_at"]),
                default=None,
            )
            own_line = _line_of(market_type)
            adjacent = [
                other
                for other in boards
                if own_line is not None
                and other[1:] == key[1:]
                # The books publish half lines (2.5, 3.5), so the neighbouring
                # priced line is one whole goal away, not half of one.
                and _line_of(other[0]) is not None
                and 0.5 <= abs((_line_of(other[0]) or 0.0) - own_line) <= 1.0
            ]
            for entry, label in gapped:
                flags: list[str] = []
                swap_other = None
                if market_type in SWAP_TYPES:
                    if len(labels) == 2:
                        swap_other = next(name for name in labels if name != label)
                    elif label == "1" and "2" in labels:
                        swap_other = "2"
                    elif label == "2" and "1" in labels:
                        swap_other = "1"
                if swap_other is not None:
                    other = swap_other
                    med_swap = medians[other]
                    if (
                        abs(entry["probs"][label] - med_swap) <= threshold
                        and abs(entry["probs"][other] - medians[label]) <= threshold
                        and abs(entry["probs"][other] - medians[other]) > threshold
                    ):
                        flags.append("swap_suspect")
                board_sources = {item["source"] for item, _ in gapped}
                if board_sources == {entry["source"]}:
                    flags.append("lone_source")
                twins = [
                    item
                    for item in entries
                    if item is not entry
                    and item["source"] == entry["source"]
                    and label in item["probs"]
                    and abs(item["probs"][label] - entry["probs"][label]) < 1e-9
                ]
                if twins:
                    flags.append("twin_agrees")
                if (
                    board_time is not None
                    and entry["fetched_at"] is not None
                    and (board_time - entry["fetched_at"]).total_seconds() > STALE_SECONDS
                ) or (
                    newest_updated is not None
                    and entry["source_updated_at"] is not None
                    and entry["source_updated_at"] < newest_updated
                ):
                    flags.append("stale_suspect")
                # A label names its own line ("Over 2.5"), so the adjacent line is
                # compared on the same side, not on the same label text.
                side = label.split(" ", 1)[0]
                for other_key in adjacent:
                    for other in boards[other_key]:
                        twin_label = next(
                            (
                                name
                                for name in other["probs"]
                                if name.split(" ", 1)[0] == side
                            ),
                            None,
                        )
                        if twin_label is None:
                            continue
                        # The adjacent line's own consensus, on the same side.
                        neighbours = [
                            board["probs"][twin_label]
                            for board in boards[other_key]
                            if twin_label in board["probs"]
                        ]
                        if not neighbours:
                            continue
                        if abs(entry["probs"][label] - statistics.median(neighbours)) <= threshold:
                            flags.append("line_suspect")
                            break
                    if "line_suspect" in flags:
                        break
                explained.append(
                    {
                        "match": f"{group.canonical_home} - {group.canonical_away}",
                        "league": group.league,
                        "market": market_type.value,
                        "settlement": settlement,
                        "period": period,
                        "bookmaker": entry["book"],
                        "source": entry["source"],
                        "label": label,
                        "prob": round(entry["probs"][label], 3),
                        "median_others": round(medians[label], 3),
                        "gap": round(entry["probs"][label] - medians[label], 3),
                        "flags": flags,
                        "listing": {"home": entry["home"], "away": entry["away"]},
                        "fetched_at": str(entry["fetched_at"] or ""),
                        "source_updated_at": str(entry["source_updated_at"] or ""),
                        "sources": [
                            {
                                "book": item["book"],
                                "source": item["source"],
                                "probs": {name: round(value, 3) for name, value in item["probs"].items()},
                            }
                            for item in entries
                        ],
                    }
                )
    return explained


def main() -> int:
    ap = argparse.ArgumentParser(description="Flag odds that disagree with the other books")
    ap.add_argument("--live", action="store_true", help="read the live scan cache")
    ap.add_argument("--file", help="scan file to read (overrides --live)")
    ap.add_argument("--threshold", type=float, default=0.10, help="absolute probability gap")
    ap.add_argument("--status", default="verified", help="comma-separated group statuses")
    ap.add_argument(
        "--explain",
        action="store_true",
        help="print every outlier board with all sources, timestamps and flags",
    )
    ap.add_argument(
        "--evidence",
        help="mapping evidence ledger to use (default: the shipped generated ledger)",
    )
    args = ap.parse_args()

    path = args.file or os.path.join(
        CACHE_DIR, "last_live_scan.json" if args.live else "last_scan.json"
    )
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    matches = [Match(**m) for m in data.get("matches", [])]
    groups = MatchMatcher(evidence_path=args.evidence).group_matches(matches)
    wanted = set(args.status.split(","))
    groups = [g for g in groups if g.status in wanted]
    if args.explain:
        explained = explain_outliers(groups, args.threshold)
        print(json.dumps({"rows": explained, "count": len(explained)}, indent=2, sort_keys=True))
        return 0
    outliers, compared = find_outliers(groups, args.threshold)

    print(f"{path}  scan_time={data.get('scan_time')}  matches={len(matches)}")
    print(f"groups with status {sorted(wanted)}: {len(groups)}; market comparisons: {compared}")
    by_book: dict[str, int] = defaultdict(int)
    for o in outliers:
        by_book[f"{o['bookmaker']}/{o['market']}"] += 1
    for key, n in sorted(by_book.items(), key=lambda kv: -kv[1]):
        print(f"  {key}: {n}")
    for o in sorted(outliers, key=lambda o: -abs(o["gap"]))[:25]:
        print(
            f"  {o['bookmaker']:<18} {o['market']:<15} {o['label']:<9} "
            f"p={o['prob']} vs median {o['median_others']} (gap {o['gap']:+}) "
            f"{o['match']} [{o['league']}]"
        )
    print(f"outliers: {len(outliers)}")
    return 1 if outliers else 0


if __name__ == "__main__":
    sys.exit(main())
