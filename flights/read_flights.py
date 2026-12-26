#!/usr/bin/env python3
"""Reference reader of the files in FORMAT.md; the checks and the measurements use it.

    python3 -I read_flights.py DIR IATA NUMBER      e.g. out/v1 BA 117
"""
import collections
import os
import re
import sys

IATA = re.compile(r"([A-Z0-9]{2})?")          # may be empty
AIRLINE = re.compile(r"[A-Z]{3}")
NUMBER = re.compile(r"\d{1,4}|\d{1,3}[A-Z]|\d{1,2}[A-Z]{2}")
ROUTE = re.compile(r"[A-Z][A-Z0-9]{3}(-[A-Z][A-Z0-9]{3})+")
LEG = re.compile(r"([01]\d|2[0-3])([0-5]\d),([1-9]\d{0,3}),(1?2?3?4?5?6?7?),([1-9]\d*),(20\d\d[01]\d[0-3]\d)")

Leg = collections.namedtuple("Leg", "minute duration days count last")      # minute: since local midnight
Line = collections.namedtuple("Line", "number route legs")


def lines(path):
    with open(path, encoding="utf-8", newline="") as f:
        return [x for x in f.read().split("\n") if x and not x.startswith("#")]


def parse_line(text):
    """Line, or None for a line that cannot be read."""
    f = text.split("\t")
    if len(f) < 3 or not NUMBER.fullmatch(f[0]) or not ROUTE.fullmatch(f[1]):
        return None
    legs, route = [], tuple(f[1].split("-"))
    for x in f[2].split(";"):
        m = LEG.fullmatch(x)
        if x != "-" and not (m and m[4]):
            return None
        legs.append(None if x == "-" else Leg(int(m[1]) * 60 + int(m[2]), int(m[3]), m[4], int(m[5]), m[6]))
    return Line(f[0], route, tuple(legs)) if len(legs) == len(route) - 1 else None


def read_airlines(folder):
    out = []
    for x in lines(os.path.join(folder, "airlines.tsv")):
        f = x.split("\t")
        if len(f) >= 3 and IATA.fullmatch(f[0]) and AIRLINE.fullmatch(f[1]):
            out.append(tuple(f[:3]))
    return out


def read_airline(folder, icao):
    """{number: [Line, ...]}, most likely first."""
    out = collections.defaultdict(list)
    for x in lines(os.path.join(folder, icao + ".tsv")):
        line = parse_line(x)
        if line:
            out[line.number].append(line)
    return dict(out)


def normal(number):
    """Without leading zeros, but with a digit at the start: 007 -> 7, 000 -> 0, 00AB -> 0AB."""
    n = number.lstrip("0")
    return n if n[:1].isdigit() else "0" + n


def find(folder, iata, number):
    """[(ICAO, Line)] for what is printed on a ticket."""
    n = normal(number)
    return [(icao, x) for code, icao, _ in read_airlines(folder) if code == iata for x in read_airline(folder, icao).get(n, [])]


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    for found in find(*sys.argv[1:]):
        print(*found)
