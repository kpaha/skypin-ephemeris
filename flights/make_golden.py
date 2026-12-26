#!/usr/bin/env python3
"""Small files for the tests of the app's readers, into ./golden/. Airlines and flights are invented.

    python3 -I make_golden.py

airlines.tsv, ZZA.tsv, ZZB.tsv: files as published, with everything a reader must cope with.
expected.tsv: what the reference reader finds: IATA, number as typed, ICAO, route, then per leg
minute of the day / minutes / days / count / last date, or "-". Lines of one query are in order.
Deterministic. The app's tests keep copies.
"""
import os
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import read_flights as R  # noqa: E402

FILES = {
    "airlines.tsv": [
        "# Invented data for tests",
        "# ZZC and ZZD have no file, against FORMAT.md: a reader must cope with that (as with a failed download)",
        "\tZZC\tNo Code Air",
        "8Z\tZZD\tDigit First Airways",
        "broken line",
        "zq\tZZE\tBad Code Air",                 # broken: the IATA code
        "ZQ\tZZA\tExample Airways",              # one code, two airlines, the bigger one first
        "ZQ\tZZB\tÉxample Régional\tfuture column",
    ],
    "ZZA.tsv": [
        "# Invented data for tests",
        "0\tEHAM-EGLL\t-",
        "7\tEGLL-KJFK\t0830,425,1234567,28,20261224",
        "26\tWSSS-EDDF-KJFK\t2355,760,1234567,27,20261223;0835,505,1234567,28,20261224",
        "26A\tWSSS-EDDF\t0010,765,57,2,20261219",
        "100\tEDDF-LEMD\t0905,135,135,12,20261223",         # the same route at another time on other days
        "100\tEDDF-LEMD\t1810,140,27,8,20261222",
        "100\tEDDF-LPPT\t0915,170,6,2,20261205",
        "118\tLSZH\t0700,60,1,1,20261201",                  # broken: one airport
        "119\tLSZH-LFPG\t2560,60,1,1,20261201",             # broken: no such time
        "120\tLSZH-LFPG-EGLL\t0700,60,1,1,20261201",        # broken: a leg without its entry
        "121\tLSZH-LFPG\t0700,65,1,1,20261201\tfuture column",
        "200\tUUEE-OMDB-VTBS\t-;1125,360,46,5,20261224",    # the first leg was never observed
        "8QA\tEGLL-LFPG\t1640,50,12345,15,20261224",        # out of order: sorting is not a reader's concern
        "9999\tYSSY-NZAA-SCEL\t-;-",
    ],
    "ZZB.tsv": [
        "7\tLFPG-LFML\t-",
        "815\tLFBO-LFPG\t0600,60,12345,20,20261224",
    ],
}
QUERIES = [("ZQ", n) for n in ("7", "007", "0", "000", "26", "26A", "100", "118", "119", "120", "121", "200", "8QA", "9999", "815", "555")] + [("XX", "7")]


def main():
    out = os.path.join(HERE, "golden")
    os.makedirs(out, exist_ok=True)
    for name, lines in FILES.items():
        with open(os.path.join(out, name), "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines) + "\n")
    listed = [x for x in R.read_airlines(out) if os.path.exists(os.path.join(out, x[1] + ".tsv"))]
    with open(os.path.join(out, "expected.tsv"), "w", encoding="utf-8", newline="\n") as f:
        for iata, typed in QUERIES:
            number = R.normal(typed)
            for code, icao, _ in listed:
                for x in R.read_airline(out, icao).get(number, []) if code == iata else ():
                    legs = ["/".join(map(str, leg)) if leg else "-" for leg in x.legs]
                    f.write("\t".join([iata, typed, icao, "-".join(x.route)] + legs) + "\n")
    with open(os.path.join(out, "expected.tsv"), encoding="utf-8") as f:
        print(f.read(), end="")


if __name__ == "__main__":
    main()
