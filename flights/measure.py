#!/usr/bin/env python3
"""How good is it? One observed day against the route table, and the sizes of the files.

    python3 -I observe.py ... --all all.tsv          every flight of the day, also those without a known end
    python3 -I build.py --standing vrs.tgz --out table          the files without any observation
    python3 -I measure.py --standing vrs.tgz --all all.tsv --files table/v1 [--sizes out/v1]

"Found" = the traveller types IATA code + number and the files (made without this day) have the number.
Only callsigns with digits alone can be a ticket's number; letters mean that the airline flies under
another callsign than the ticket says, and nothing here tells which. That a callsign of digits equals
the ticket's number is the airlines' habit, not checked.
"""
import argparse
import collections
import os
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import common  # noqa: E402
import read_flights as R  # noqa: E402

BIG = "BAW DLH AFR KLM RYR EZY EJU THY UAE QTR UAL AAL DAL SIA AIC IGO ANA AFL CSN".split()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--standing", required=True)
    ap.add_argument("--all", required=True)
    ap.add_argument("--files", required=True)
    ap.add_argument("--sizes")
    a = ap.parse_args()
    airlines, _ = common.read_airlines(a.standing)
    files = {c: R.read_airline(a.files, c) for _, c, _ in R.read_airlines(a.files)}
    per = collections.defaultdict(collections.Counter)
    with open(a.all, encoding="ascii") as f:
        for line in f:
            cs, dep, arr = line.rstrip("\n").split("\t")[:3]
            code, number = cs[:3], cs[3:]
            airline = airlines[code]
            if not airline.iata or airline.positioning[1] or airline.charter[1] or common.is_positioning(airline, number):
                continue
            entry = files.get(code, {}).get(number)
            for c in (per[code], per["all"]):
                c["flights"] += 1
                c["digits"] += number.isdigit()
                c["found"] += number.isdigit() and entry is not None
                if dep and arr:
                    c["both"] += 1
                    c["both in table"] += entry is not None
                    right = entry is not None and any((dep, arr) in zip(x.route, x.route[1:]) for x in entry)
                    c["both right"] += right
                    if number.isdigit():
                        c["digits both"] += 1
                        c["digits both right"] += right
    share = lambda x, y: f"{x / y:6.1%}" if y else "     -"      # noqa: E731
    print("airline  flights  digits  found  | both ends: flights  in table  route right | digits: right of all")
    for k in ["all"] + BIG:
        c = per[k]
        print(f"{k:7} {c['flights']:8} {share(c['digits'], c['flights'])} {share(c['found'], c['flights'])}  | {c['both']:19}  "
              f"{share(c['both in table'], c['both'])}  {share(c['both right'], c['both in table'])}      | {share(c['digits both right'], c['both'])}")
    if a.sizes:
        s = sorted((os.path.getsize(os.path.join(a.sizes, n)), n) for n in os.listdir(a.sizes) if n != "airlines.tsv")
        print(f"{len(s)} airline files: median {s[len(s) // 2][0]}, p95 {s[int(len(s) * 0.95)][0]}, largest {s[-1]}, "
              f"all {sum(x for x, _ in s)}; airlines.tsv {os.path.getsize(os.path.join(a.sizes, 'airlines.tsv'))}")


if __name__ == "__main__":
    main()
