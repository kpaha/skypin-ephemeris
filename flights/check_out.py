#!/usr/bin/env python3
"""Release gate for a build.py output folder: exit 0 only if it is safe to publish.

    python3 -I check_out.py OUT/v1 [--prev PREV/v1] [--min-ratio 0.9] [--max-changed 0.1]
                            [--max-age-days 10] [--max-file 1500000] [--max-all 60000000]

Checks (every failure is listed, exit 1 if any):
  - every line of every file is valid by FORMAT.md (no comments but at the top, nothing a reader would
    skip), sorted, without repeated number + route + times; airlines.tsv lists exactly the files;
  - every airport is in airports.csv and has a time zone; durations fit the distance;
  - sizes; the newest observation is not older than --max-age-days;
  - known airlines and flights (KNOWN) are there;
  - with --prev: airlines, numbers and observed lines >= --min-ratio of the previous edition, the
    first route of at most --max-changed of the common numbers is another one. Without: FLOORS.
Python 3 standard library only.
"""
import argparse
import collections
import datetime
import os
import re
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import common  # noqa: E402
import read_flights as R  # noqa: E402

FLOORS = {"airlines": 1200, "numbers": 500_000, "observed": 30_000}
AIRLINES = {"BAW": "BA", "DLH": "LH", "AFR": "AF", "KLM": "KL", "RYR": "FR", "EZY": "U2", "THY": "TK", "UAE": "EK",
            "QTR": "QR", "UAL": "UA", "AAL": "AA", "DAL": "DL", "SIA": "SQ", "AIC": "AI", "ANA": "NH", "QFA": "QF"}
KNOWN = [("BAW", "117", "EGLL", "KJFK"), ("DLH", "400", "EDDF", "KJFK"), ("KLM", "641", "EHAM", "KJFK"),
         ("THY", "1", "LTFM", "KJFK"), ("UAE", "203", "OMDB", "KJFK"), ("AIC", "101", "VIDP", "KJFK"),
         ("SIA", "26", "WSSS", "EDDF"), ("QTR", "701", "OTHH", "KJFK"), ("AFR", "6", "LFPG", "KJFK")]
MIN_KNOWN = 6                   # airlines do renumber flights: most of them is enough


def load(folder, fail=None, places=None):
    """({ICAO: {number: [Line]}}, airlines); fail(text) gets every fault of the format."""
    fail = fail or (lambda text: None)
    airlines = R.read_airlines(folder)
    skipped = len(R.lines(os.path.join(folder, "airlines.tsv"))) - len(airlines)
    if skipped:
        fail(f"airlines.tsv: {skipped} bad lines")
    files = {}
    names = sorted(os.listdir(folder))
    for n in names:
        if not re.fullmatch(r"[A-Z]{3}\.tsv|airlines\.tsv", n):
            fail(f"{n}: does not belong here")
    for n in names:
        if not re.fullmatch(r"[A-Z]{3}\.tsv", n):
            continue
        with open(os.path.join(folder, n), encoding="utf-8", newline="") as f:
            text = f.read()
        if not text.endswith("\n") or "\r" in text:
            fail(f"{n}: line ends")
        got, last, seen, bad = collections.defaultdict(list), None, set(), 0
        for x in text.split("\n")[:-1]:
            if x.startswith("#"):
                bad += last is not None
                continue
            line = R.parse_line(x)
            if not line or x.count("\t") != 2 or line.number != R.normal(line.number):
                bad += 1
                continue
            key = common.number_key(line.number)
            if last is not None and key < last or x in seen or any(a == b for a, b in zip(line.route, line.route[1:])):
                bad += 1
            last = key
            seen.add(x)
            got[line.number].append(line)
            if places is not None and not fits(line, places):
                bad += 1
        if bad:
            fail(f"{n}: {bad} bad lines")
        if not got:
            fail(f"{n}: empty")
        files[n[:3]] = dict(got)
    return files, airlines


def fits(line, places):
    for a, b, leg in zip(line.route, line.route[1:], line.legs):
        if a not in places or b not in places:
            return False
        if leg:
            d = common.km(places[a].lat, places[a].lon, places[b].lat, places[b].lon)
            if not d / 20 - 5 <= leg.duration <= 1200:      # 1200 km/h over the ground is the fastest jet stream
                return False
            datetime.datetime.strptime(leg.last, "%Y%m%d")
    return True


def totals(files):
    lines = [x for v in files.values() for w in v.values() for x in w]
    return {"airlines": len(files), "numbers": sum(map(len, files.values())), "lines": len(lines),
            "observed": sum(1 for x in lines if any(x.legs))}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--prev")
    ap.add_argument("--airports", default=common.default_airports())
    ap.add_argument("--zones", default=common.default_zones())
    ap.add_argument("--min-ratio", type=float, default=0.9)
    ap.add_argument("--max-changed", type=float, default=0.1)
    ap.add_argument("--max-age-days", type=int, default=10)
    ap.add_argument("--today", type=datetime.date.fromisoformat, default=datetime.datetime.now(datetime.timezone.utc).date())
    ap.add_argument("--max-file", type=int, default=1_500_000)
    ap.add_argument("--max-all", type=int, default=60_000_000)
    a = ap.parse_args()
    errors = []

    def fail(text):
        errors.append(text)
        print("FAIL", text, flush=True)

    airports, idents = common.read_airports(a.airports)
    zones = common.read_zones(a.zones, idents)
    try:
        files, airlines = load(a.out, fail, {c: x for c, x in airports.items() if c in zones})
    except (OSError, ValueError) as e:
        fail(f"unreadable: {type(e).__name__}: {e}")
        return report(errors)
    now = totals(files)
    print("     " + ", ".join(f"{v} {k}" for k, v in now.items()))

    # ---- airlines.tsv, sizes, age -----------------------------------------------------------------
    listed = [x[1] for x in airlines]
    twice = [c for c in common.SOLD_AS if c in files]       # also under the code of their tickets
    if sorted(listed) != sorted(list(files) + twice):
        fail(f"airlines.tsv and the files differ: {sorted(set(listed) ^ set(files))[:20]}")
    order = [(i, -len(files.get(c, ())), c) for i, c, _ in airlines]
    if order != sorted(order) or not all(n for _, _, n in airlines):
        fail("airlines.tsv: order or names")
    if any((common.SOLD_AS[c], c) not in {(i, x) for i, x, _ in airlines} for c in twice):
        fail("airlines.tsv: an airline is missing under its tickets' code")
    code = {c: i for i, c, _ in reversed(airlines) if common.SOLD_AS.get(c) != i}
    for c, i in AIRLINES.items():
        if code.get(c) != i:
            fail(f"airlines.tsv: {c} has {code.get(c)}, expected {i}")
    sizes = sorted((os.path.getsize(os.path.join(a.out, n)), n) for n in os.listdir(a.out))
    if sizes and (sizes[-1][0] > a.max_file or sum(s for s, _ in sizes) > a.max_all):
        fail(f"sizes: largest {sizes[-1]}, all {sum(s for s, _ in sizes)}")
    newest = max((leg.last for v in files.values() for w in v.values() for x in w for leg in x.legs if leg), default="")
    if not newest:
        fail("no observations at all")
    else:
        age = (a.today - datetime.datetime.strptime(newest, "%Y%m%d").date()).days
        if not -2 <= age <= a.max_age_days:
            fail(f"the newest observation is of {newest}")
    known = [k for k in KNOWN if any(k[2:] in zip(x.route, x.route[1:]) for x in files.get(k[0], {}).get(k[1], ()))]
    if len(known) < MIN_KNOWN:
        fail(f"only {len(known)} of {len(KNOWN)} known flights: {known}")

    # ---- the previous edition ---------------------------------------------------------------------
    if a.prev:
        try:
            before, _ = load(a.prev)
        except (OSError, ValueError) as e:
            fail(f"the previous edition cannot be read: {e}")
            return report(errors)
        old = totals(before)
        print("     before: " + ", ".join(f"{v} {k}" for k, v in old.items()))
        for k in FLOORS:
            if now[k] < a.min_ratio * old[k]:
                fail(f"{k}: {now[k]}, was {old[k]}")
        common_numbers = [(v[n][0].route, before[c][n][0].route) for c, v in files.items() if c in before for n in v if n in before[c]]
        changed = sum(1 for x, y in common_numbers if x != y)
        print(f"     {changed} of {len(common_numbers)} numbers have another first route")
        if changed > a.max_changed * max(len(common_numbers), 1):
            fail(f"{changed} of {len(common_numbers)} numbers have another first route")
    else:
        for k, v in FLOORS.items():
            if now[k] < v:
                fail(f"{k}: {now[k]}, at least {v} expected")
    return report(errors)


def report(errors):
    print(f"{len(errors)} failures" if errors else "ok   all gates passed")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
