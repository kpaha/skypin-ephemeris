#!/usr/bin/env python3
"""Route table + day lists of the last 28 days -> the files of FORMAT.md.

    python3 -I build.py --standing vrs.tgz --days days/ [--until YYYY-MM-DD] --out out

Writes out/v1/airlines.tsv and out/v1/<ICAO>.tsv. The same input gives the same bytes. Steps:

 1. The two halves of a flight over 00:00 UTC (or lost for a while around it) are joined by callsign.
 2. A flight with one end unknown gets it from the route table, if the place where the aircraft was
    first or last seen lies on the way; else it is dropped.
 3. Flights of one callsign that follow each other are one route: A-B, B-C -> A-B-C.
 4. Per number: routes, and times of day within a route, by count and recency; then the table's route if
    nothing was seen or too little to contradict it.
Python 3 standard library only.
"""
import argparse
import collections
import datetime
import gzip
import os
import re
import shutil
import sys
import zoneinfo

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import common  # noqa: E402

FORMAT = "v1"
WINDOW = 28                     # days of observations
HALF_LIFE = 10.0                # days after which an observation counts half
CRUISE = 13.0                   # km/min
MAX_FILL_KM = 3000              # a longer unseen way to the first position makes the take-off time useless
STOP = (15, 360)                # minutes on the ground between two flights of one route
MAX_AIRPORTS = 6
CLUSTER_GAP = 150               # minutes between two "clearly other" times of day
ENOUGH = 3                      # so many observations of other routes, and the table's is dropped
MAX_LINES = 6
NOTE = "# Observed flights: adsb.lol, ODbL 1.0. Routes: Virtual Radar Server standing data, CC0. This file: ODbL 1.0."

# Times in minutes since 1970-01-01 00:00 UTC. est: "f"/"t" = take-off / landing time is an estimate.
Flight = collections.namedtuple("Flight", "code number dep arr off on est")
DAY_LINE = re.compile(r"([A-Z]{3})(\d[A-Z0-9]{0,3})\t([A-Z][A-Z0-9]{3})?\t([A-Z][A-Z0-9]{3})?\t(-?\d{1,4})\t(-?\d{1,4})\t(f?t?)"
                      r"\t(?:(-?\d{1,2}\.\d),(-?\d{1,3}\.\d))?")


def read_day(path):
    """(date, [(code, number, dep, arr, off, on, est, spot)]); a line that cannot be read is an error."""
    with gzip.open(path, "rt", encoding="ascii") as f:
        head = f.readline().split()
        if head[:2] != ["#", "day"]:
            raise ValueError(f"{path}: not a day list")
        day = datetime.date.fromisoformat(head[2])
        zero = (day - datetime.date(1970, 1, 1)).days * 1440
        out = []
        for line in f:
            m = DAY_LINE.fullmatch(line.rstrip("\n"))
            if not m or bool(m[3] and m[4]) == bool(m[8]):
                raise ValueError(f"{path}: bad line {line!r}")
            out.append((m[1], m[2], m[3], m[4], zero + int(m[5]), zero + int(m[6]), m[7],
                        (float(m[8]), float(m[9])) if m[8] else None))
    return day, out


def join_halves(rows, count):
    """Flights with both ends, and the halves that found no partner."""
    done, heads, tails = [], collections.defaultdict(list), []
    for r in rows:
        if r[2] and r[3]:
            done.append(Flight(*r[:7]))
        elif r[2]:
            tails.append(r)
        else:
            heads[r[0], r[1]].append(r)
    alone = []
    for t in sorted(tails, key=lambda r: (r[4], r[:4])):
        best = None
        for h in heads.get((t[0], t[1]), ()):
            gap = h[4] - t[5]
            if h[4] // 1440 != t[5] // 1440 + 1 or not 0 <= gap <= 14 * 60 or h[3] == t[2]:
                continue
            d = common.km(*t[7], *h[7])
            if d <= 18 * gap + 100 and (gap <= 20 or d >= 6 * gap) and (best is None or gap < best[0]):
                best = (gap, h)
        if best:
            h = best[1]
            heads[t[0], t[1]].remove(h)
            done.append(Flight(t[0], t[1], t[2], h[3], t[4], h[5], t[6] + h[6]))
            count["halves joined"] += 1
        else:
            alone.append(t)
    return done, alone + [h for v in heads.values() for h in v]


def fill(half, route, airports, count):
    """A flight from a half and the table's route of its callsign, or None."""
    code, number, dep, arr, off, on, est, spot = half
    best = None
    for a, b in zip(route, route[1:]):
        if a != dep and b != arr:
            continue
        p, q = airports[a], airports[b]
        whole = common.km(p.lat, p.lon, q.lat, q.lon)
        x, y = common.km(p.lat, p.lon, *spot), common.km(*spot, q.lat, q.lon)
        rest = y if dep else x
        if x + y > 1.15 * whole + 150 or not dep and rest > MAX_FILL_KM:
            continue
        t = round(rest / CRUISE + (8 if dep else 5))
        f = Flight(code, number, a, b, off, on + t, est + "t") if dep else Flight(code, number, a, b, off - t, on, "f" + est)
        if best is None or x + y - whole < best[0]:
            best = (x + y - whole, f)
    count["filled from the table" if best else "not on the table's route" if route else "not in the table"] += 1
    return best and best[1]


# ---- routes of several legs ------------------------------------------------------------------------

def chains(flights):
    """[[Flight, ...]]: flights of one number in order, joined where one starts where the last one ended."""
    out = []
    for f in sorted(flights, key=lambda f: (f.off, f)):
        for c in reversed(out):
            if c[-1].arr == f.dep and STOP[0] <= f.off - c[-1].on <= STOP[1] and len(c) < MAX_AIRPORTS - 1 and \
                    all((g.dep, g.arr) != (f.dep, f.arr) for g in c):
                c.append(f)
                break
        else:
            out.append([f])
    return out


def path(chain):
    return (chain[0].dep,) + tuple(f.arr for f in chain)


def position(short, long):
    """Where the shorter route lies in the longer one, or None."""
    for i in range(len(long) - len(short) + 1):
        if long[i:i + len(short)] == short:
            return i
    return None


def assign(trips, table, busy):
    """{route: [(index of the first leg seen, chain)]}: a part of a longer route belongs to that route,

    unless it is flown alone: often enough, while the rest is rarely (never) seen between airports
    where flights are seen all the time (busy).
    """
    seen = collections.Counter(path(c) for c in trips)
    routes = sorted(set(seen) | ({table} if table else set()), key=lambda r: (-len(r), r))
    home = {}
    for r in seen:
        home[r] = (r, 0)
        for long in routes:
            i = position(r, long) if len(long) > len(r) else None
            if i is None:
                continue
            rest = long[:i + 1] + long[i + len(r) - 1:]
            if seen[r] > 4 * seen[long] and seen[r] > ENOUGH and all(a in busy for a in rest):
                continue
            home[r] = (long, i)
            break
    out = collections.defaultdict(list)
    for c in trips:
        r, i = home[path(c)]
        out[r].append((i, c))
    return dict(out)


# ---- times of day ----------------------------------------------------------------------------------

def median_clock(minutes):
    """The median around the clock: of the values unrolled from their largest gap."""
    v = sorted(m % 1440 for m in minutes)
    gaps = [(v[i] - v[i - 1] if i else v[0] + 1440 - v[-1]) for i in range(len(v))]
    i = gaps.index(max(gaps))
    v = v[i:] + [m + 1440 for m in v[:i]]
    return v[(len(v) - 1) // 2] % 1440


def median(v):
    return sorted(v)[(len(v) - 1) // 2]


def clusters(items, gap=CLUSTER_GAP):
    """items (minute of the day, anything) split where the clock shows nothing for longer than gap."""
    v = sorted(items, key=lambda x: x[0])
    cuts = [i for i in range(len(v)) if (v[i][0] - v[i - 1][0] if i else v[0][0] + 1440 - v[-1][0]) > gap]
    if len(cuts) < 2:
        return [v]
    return [v[a:b] for a, b in zip(cuts, cuts[1:])] + [v[cuts[-1]:] + v[:cuts[0]]]


class Local:
    """Local wall clock at an airport."""

    def __init__(self, zones):
        self.zones, self.cache = zones, {}

    def at(self, airport, minute):
        """(date, minute of the day)"""
        z = self.zones[airport]
        hour = minute // 60
        if (z, hour) not in self.cache:         # offsets change on the hour UTC, or the half hour once in a while
            t = datetime.datetime.fromtimestamp(hour * 3600, zoneinfo.ZoneInfo(z))
            self.cache[z, hour] = round(t.utcoffset().total_seconds() / 60)
        m = minute + self.cache[z, hour]
        return datetime.date(1970, 1, 1) + datetime.timedelta(days=m // 1440), m % 1440


def rough_start(route, i, minute, airports):
    """Minute at which the route began if its leg i took off at the given one."""
    for a, b in zip(route[:i], route[1:i + 1]):
        p, q = airports[a], airports[b]
        minute -= round(common.km(p.lat, p.lon, q.lat, q.lon) / CRUISE) + 80
    return minute


def keep(cluster, best):
    """Is this time of day another schedule and not the best one's delays?"""
    if cluster is best:
        return True
    if len(cluster) < 2 <= len(best):
        return False
    a, b = {x[1] for x in cluster}, {x[1] for x in best}
    days, best_days = {d.isoweekday() for d in a}, {d.isoweekday() for d in b}
    return max(a) < min(b) or max(b) < min(a) or 3 * len(days & best_days) <= len(days) or len(a) >= 0.4 * len(b)


def leg_text(flights, local):
    """HHMM,minutes,days,count,last of one leg."""
    if not flights:
        return "-"
    when = [local.at(f.dep, f.off) for f in flights]
    sharp = [w[1] for w, f in zip(when, flights) if "f" not in f.est] or [w[1] for w in when]
    long = [f.on - f.off for f in flights if not f.est] or [f.on - f.off for f in flights]
    t = median_clock(sharp)
    days = "".join(map(str, sorted({d.isoweekday() for d, _ in when})))
    return f"{t // 60:02d}{t % 60:02d},{median(long)},{days},{len(flights)},{max(d for d, _ in when):%Y%m%d}"


def number_lines(flights, table, busy, local, airports, until):
    """[(route, times)] of one number, most likely first."""
    found = []
    for route, trips in assign(chains(flights), table, busy).items():
        items = []
        for i, c in trips:
            start = rough_start(route, i, c[0].off, airports)
            date, minute = local.at(route[0], start)
            items.append((minute, date, i, c, 0.5 ** (max(0, (until - date).days) / HALF_LIFE)))
        groups = clusters(sorted(items, key=lambda x: (x[0], x[1], x[2], x[3])))
        score = lambda g: round(sum(x[4] for x in g), 6)        # noqa: E731
        best = max(groups, key=lambda g: (score(g), -g[0][0]))
        for g in groups:
            if keep(g, best):
                legs = [[] for _ in route[1:]]
                for _, _, i, c, _ in g:
                    for k, f in enumerate(c):
                        legs[i + k].append(f)
                found.append((score(g), len(g), route, ";".join(leg_text(v, local) for v in legs)))
    found.sort(key=lambda x: (-x[0], x[2] != table, x[2], x[3]))
    if found and found[0][1] >= 5:              # a diversion, an aircraft change
        found = [x for x in found if x[1] > 1 or x[2] == table]
    out = [(r, t) for _, _, r, t in found[:MAX_LINES]]
    if table and all(r != table for r, _ in out) and sum(x[1] for x in found) < ENOUGH:
        out.append((table, ";".join("-" * (len(table) - 1))))
    return out


# ---- the whole -------------------------------------------------------------------------------------

def build(days, airlines, routes, airports, zones, until, count):
    """{ICAO: [(number, route, times)]} from [(date, rows)]."""
    rows = [r for d, v in sorted(days) if until - datetime.timedelta(days=WINDOW) < d <= until for r in v]
    whole, halves = join_halves(rows, count)
    flights = collections.defaultdict(list)
    for f in whole + [x for x in (fill(h, routes.get(h[0], {}).get(h[1], ()), airports, count) for h in halves) if x]:
        a = airlines.get(f.code)
        if not a or f.dep not in zones or f.arr not in zones or f.dep == f.arr:
            count["dropped: airline or airport unknown"] += 1
        elif f.number not in routes.get(f.code, ()) and (a.positioning[1] or a.charter[1] or not (a.iata or f.code in routes)):
            count["dropped: not an airline for passengers"] += 1    # air forces, business jets, schools
        elif common.is_positioning(a, f.number):
            count["dropped: positioning flight"] += 1
        elif f.on - f.off < 4 or not common.plausible(airports[f.dep], airports[f.arr], f.on - f.off):
            count["dropped: impossible duration"] += 1
        else:
            flights[f.code, f.number].append(f)
            count["flights used"] += 1
    touched = collections.Counter(a for v in flights.values() for f in v for a in (f.dep, f.arr))
    n = len({d for d, _ in days})
    busy = {a for a, k in touched.items() if k >= 3 * n}
    local = Local(zones)
    out = collections.defaultdict(list)
    for code, number in sorted(set(flights) | {(c, x) for c, v in routes.items() for x in v}):
        table = routes.get(code, {}).get(number)
        for route, times in number_lines(flights.get((code, number), []), table, busy, local, airports, until):
            out[code].append((number, route, times))
    return dict(out)


def write(out, airlines, files, until):
    folder = os.path.join(out, FORMAT)
    shutil.rmtree(folder, ignore_errors=True)
    os.makedirs(folder)
    numbers = {}
    for icao, entries in files.items():
        entries = sorted(entries, key=lambda e: common.number_key(e[0]))        # stable: likelihood stays
        numbers[icao] = len({e[0] for e in entries})
        save(os.path.join(folder, icao + ".tsv"), [NOTE] + ["\t".join((n, "-".join(r), t)) for n, r, t in entries])
    listed = [(airlines[c].iata, c) for c in files] + [
        (i, c) for c, codes in common.SOLD_AS.items() if c in files for i in codes if airlines[c].iata != i]
    listed.sort(key=lambda x: (x[0], -numbers[x[1]], x[1]))
    save(os.path.join(folder, "airlines.tsv"),
         [NOTE, f"# Observed until {until}"] + ["\t".join((i, c, airlines[c].name)) for i, c in listed])


def save(path, lines):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--standing", required=True, help="VRS standing data: folder or .tar.gz")
    ap.add_argument("--days", help="folder with the day lists; none: the table alone")
    ap.add_argument("--until", type=datetime.date.fromisoformat, help="last day of the window (default: the newest list)")
    ap.add_argument("--airports", default=common.default_airports())
    ap.add_argument("--zones", default=common.default_zones())
    ap.add_argument("--out", default="out")
    a = ap.parse_args()
    airports, idents = common.read_airports(a.airports)
    zones = common.read_zones(a.zones, idents)
    airports = {c: x for c, x in airports.items() if c in zones}
    airlines, _ = common.read_airlines(a.standing)
    count = collections.Counter()
    routes = common.read_routes(a.standing, airlines, airports, count)
    names = sorted(n for n in os.listdir(a.days) if re.fullmatch(r"\d{4}-\d\d-\d\d\.tsv\.gz", n)) if a.days else []
    until = a.until or (datetime.date.fromisoformat(names[-1][:10]) if names else datetime.date(1970, 1, 1))
    first = until - datetime.timedelta(days=WINDOW - 1)
    days = [read_day(os.path.join(a.days, n)) for n in names if str(first) <= n[:10] <= str(until)]
    for (d, _), n in zip(days, [n for n in names if str(first) <= n[:10] <= str(until)]):
        if str(d) != n[:10]:
            sys.exit(f"{n}: holds {d}")
    files = build(days, airlines, routes, airports, zones, until, count)
    write(a.out, airlines, files, until)
    count["days"] = len(days)
    count["airlines"] = len(files)
    count["numbers"] = sum(len({e[0] for e in v}) for v in files.values())
    count["lines"] = sum(map(len, files.values()))
    for k in sorted(count):
        print(f"{count[k]:8d} {k}")


if __name__ == "__main__":
    main()
