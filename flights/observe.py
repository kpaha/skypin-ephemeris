#!/usr/bin/env python3
"""One day of adsb.lol traces -> the flights of airlines seen that day (a "day list").

    cat DAY.tar.aa DAY.tar.ab | python3 -I observe.py --day 2026-12-24 --standing vrs.tgz --out days/2026-12-24.tsv.gz
    python3 -I observe.py ... --out F PART [PART ...]       the parts of the tar as files instead of stdin

The archive is read as a stream, nothing is unpacked to disk. Output, gzip, sorted, one flight per line:

    callsign  from  to  off  on  approx  lat,lon

  callsign  normalised (common.normalise)
  from, to  ICAO codes; one of the two may be empty: that end was not seen near an airport the app knows
  off, on   take-off and landing in minutes since 00:00 UTC of the day; for an empty end the moment the
            aircraft was first or last seen
  approx    "f" / "t": that end is known, its time only estimated (the aircraft was lost on the way)
  lat,lon   where it was first or last seen, for an empty end only (0.1 degrees)

build.py joins the halves of flights over midnight and fills an empty end from the route table; a flight
with both ends empty is of no use and is only counted. No addresses or registrations are written.
Python 3 standard library only.
"""
import argparse
import collections
import datetime
import gzip
import io
import json
import multiprocessing
import os
import re
import sys
import tarfile
import threading
import time
import zlib

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import common  # noqa: E402

DAY = 86400
MAX_MEMBER = 30_000_000
MAX_JSON = 200_000_000
MIN_TRACES = 20_000             # a real day has about 44,000: fewer is a broken archive
SOURCES = ("adsb", "adsr", "adsc", "mlat")
HAS_CALLSIGN = re.compile(rb'"flight"\s*:\s*"[A-Z0-9]{2,3}\d')
GROUND_KM = 6.0                 # a ground position belongs to the nearest airport within this
LOW_FT = 4000                   # airborne positions this low over an airport count as its take-off or landing
CLIMB, DESCENT = 1800.0, 750.0  # usual ft/min near the ground, for the last bit that was not received
CRUISE = 13.0                   # km/min
MAX_ESTIMATE_KM = 800           # how far from its airport an aircraft may be lost and the time still be estimated


class Index:
    """Airports by one-degree cell."""

    def __init__(self, airports):
        self.cells = collections.defaultdict(list)
        for a in airports.values():
            self.cells[int(a.lat // 1), int(a.lon // 1)].append(a)

    def around(self, lat, lon):
        y, x = int(lat // 1), int(lon // 1)
        w = 1 if abs(lat) < 60 else 2
        for i in (-1, 0, 1):
            for j in range(-w, w + 1):
                yield from self.cells.get((y + i, (x + j + 180) % 360 - 180), ())

    def ground(self, lat, lon):
        best = min(((common.km(lat, lon, a.lat, a.lon) + a.rank, a.code, a) for a in self.around(lat, lon)), default=None)
        return best[2] if best and best[0] - best[2].rank <= GROUND_KM else None

    def low(self, lat, lon, alt, landing, expected=()):
        """The airport an aircraft at this height has just left or is about to reach.

        Near the ground the distance tells the height: about 1.8 km per 1000 ft on approach, less in the
        climb. The airport whose distance fits best wins; one without scheduled flights (an air base next to
        the city's airport) only if there is no other. An airport of the callsign's route in the table
        (expected) gets 12 km of credit: Shenzhen's approach passes Hong Kong. A ground position never does.
        """
        best = None
        for a in self.around(lat, lon):
            h = alt - a.elevation
            if h > LOW_FT or h < -1500:
                continue
            h = max(h, 0) / 1000
            d = common.km(lat, lon, a.lat, a.lon)
            known = a.code in expected
            if d > (10 + 10 * h if known else 4 + 8 * h):
                continue
            k = (abs(d - h * (5.8 if landing else 3.0)) + 3 * (a.rank & 1) + 15 * (a.rank > 1 and not known) - 12 * known, a.code, a)
            if best is None or k < best:
                best = k
        return best[2] if best else None


def positions(trace):
    """(seconds, lat, lon, feet or None on the ground, callsign or None, new-leg mark) of the usable rows."""
    alt = None
    for x in trace:
        if len(x) < 7 or x[1] is None or x[2] is None:
            continue
        if len(x) > 9 and x[9] and not x[9].startswith(SOURCES):
            continue
        d = x[8] if len(x) > 8 else None
        cs = d.get("flight") if isinstance(d, dict) else None
        if x[3] == "ground":
            alt = None
            yield float(x[0]), float(x[1]), float(x[2]), None, cs, x[6] & 2, x[4] or 0
        else:
            alt = float(x[3]) if x[3] is not None else alt
            if alt is not None:
                yield float(x[0]), float(x[1]), float(x[2]), alt, cs, x[6] & 2, x[4] or 0


def stopped(p, q, before, after):
    """True if the aircraft must have been on the ground between two airborne positions with a gap."""
    dt = q[0] - p[0]
    if dt < 300:
        return False
    slow = common.km(p[1], p[2], q[1], q[2]) < 0.075 * dt      # under 270 km/h on average
    if q[5] and slow:
        return True
    if dt > 900 and slow and min(p[3], q[3]) < 6000:
        return True
    if dt > 1200 and before and after and before != after:
        return True
    return dt > 2400 and slow


def flights(trace):
    """[(airborne positions, last ground position before or None, first one after or None)]."""
    pts, high, bad, prev = [], None, 0, None
    for p in positions(trace):
        if prev and p[0] < prev[0]:
            continue
        if prev and bad < 10 and common.km(prev[1], prev[2], p[1], p[2]) > 0.45 * max(p[0] - prev[0], 5) + 3:
            bad += 1                            # a position out of the blue
            continue
        bad = 0
        if p[3] is None and high and p[0] - high[0] < 120 and high[3] > 15000:
            continue                            # "on the ground" in the middle of the cruise
        pts.append(p)
        prev = p
        if p[3] is not None:
            high = p
    # The callsign each airborne position flies under: the last one sent, not carried over a stop.
    runs, cur, ground = [], [], None

    def close(after):
        nonlocal cur
        if cur:
            runs.append((cur, ground, after))
        cur = []

    following = [None] * len(pts)               # the next callsign sent at or after each position
    nxt = None
    for i in range(len(pts) - 1, -1, -1):
        nxt = pts[i][4] or nxt
        following[i] = nxt
    cs = None
    for i, p in enumerate(pts):
        if p[3] is None:
            close(p)
            ground = p
            cs = p[4] or cs
            continue
        if cur and stopped(cur[-1], p, cs, following[i]):
            close(None)
            ground, cs = None, None
        cs = p[4] or cs
        cur.append(p[:4] + (cs or following[i],))
    close(None)
    return runs


def moved(points, end, sign):
    """True if the aircraft was higher shortly after its first (before its last) position: a climb (a descent)."""
    for p in points:
        if p[3] > end[3] + 500:
            return True
        if sign * (p[0] - end[0]) > 600:
            break
    return False


def ends(run, before, after, index, expected=()):
    """(from, off, estimated, to, on, estimated); times in seconds, an airport is None if not known."""
    a, z = run[0], run[-1]
    dep = arr = None
    off, on, off_est, on_est = a[0], z[0], False, False
    g = index.ground(before[1], before[2]) if before else None
    low = index.low(a[1], a[2], a[3], False, expected) if moved(run, a, 1) else None
    if g and a[0] - before[0] < 180:
        dep, off = g, (before[0] + a[0]) / 2
    elif low:
        dep = g if g and common.km(g.lat, g.lon, a[1], a[2]) < 25 else low
        off = a[0] - max(0.0, a[3] - dep.elevation) / CLIMB * 60
        if g is dep:
            off = max(off, before[0])
    elif g:
        d = common.km(g.lat, g.lon, a[1], a[2])
        t = (d / CRUISE + 5) * 60
        if d < MAX_ESTIMATE_KM and t < a[0] - before[0] + 600 and a[0] - before[0] < t + 3 * 3600:
            dep, off, off_est = g, max(a[0] - t, before[0]), True
    g = index.ground(after[1], after[2]) if after else None
    low = index.low(z[1], z[2], z[3], True, expected) if moved(reversed(run), z, -1) else None
    if g and after[0] - z[0] < 180:
        arr, on = g, (z[0] + after[0]) / 2
    elif low:
        arr = g if g and common.km(g.lat, g.lon, z[1], z[2]) < 35 else low
        on = z[0] + max(0.0, z[3] - arr.elevation) / DESCENT * 60
        if g is arr:
            on = min(on, after[0])
    elif g:
        d = common.km(g.lat, g.lon, z[1], z[2])
        t = (d / CRUISE + 8) * 60
        if d < MAX_ESTIMATE_KM and t < after[0] - z[0] + 600 and after[0] - z[0] < t + 3 * 3600:
            arr, on, on_est = g, min(z[0] + t, after[0]), True
    return dep, off, off_est, arr, on, on_est


def observe(doc, index, airlines, by_iata, routes, count):
    """Rows of the day list for one aircraft; count gets what was found and why flights were left out."""
    if (doc.get("dbFlags") or 0) & 1:
        count["aircraft: military"] += 1
        return []
    own = re.sub(r"[^A-Z0-9]", "", str(doc.get("r") or "").upper())
    out = []
    for run, before, after in flights(doc["trace"]):
        weight = collections.Counter()
        for p, q in zip(run, run[1:]):
            if p[4]:
                weight[p[4].strip()] += min(q[0] - p[0], 600)
        if run[-1][0] - run[0][0] < 240 or not weight:
            continue
        callsign = min(weight, key=lambda c: (-weight[c], c))
        name = common.normalise(callsign, airlines, by_iata) if callsign != own else None
        if not name:
            count["flights: not an airline's callsign"] += 1
            continue
        count["flights"] += 1
        dep, off, off_est, arr, on, on_est = ends(run, before, after, index, routes.get(name[0], {}).get(name[1], ()))
        if dep and dep is arr:
            count["flights: back to the same airport"] += 1
            continue
        a, z = run[0], run[-1]
        early, late = a[0] < 900 and not dep, z[0] > DAY - 900 and not arr
        count["flights: in the air at 00:00 UTC"] += early
        count["flights: in the air at 24:00 UTC"] += late
        count["flights: " + ("both ends" if dep and arr else "only departure" if dep else "only arrival" if arr else "no end")] += 1
        spot = "" if dep and arr else "%.1f,%.1f" % ((z[1], z[2]) if dep else (a[1], a[2]))
        out.append(("".join(name), dep.code if dep else "", arr.code if arr else "", round(off / 60), round(on / 60),
                    "f" * off_est + "t" * on_est, spot.replace("-0.0", "0.0")))
    return out


# ---- the archive -----------------------------------------------------------------------------------

class Parts(io.RawIOBase):
    """The parts of the split tar, one after the other."""

    def __init__(self, paths):
        self.paths, self.f = list(paths), None

    def readable(self):
        return True

    def readinto(self, b):
        while True:
            if self.f is None:
                if not self.paths:
                    return 0
                self.f = open(self.paths.pop(0), "rb")
            n = self.f.readinto(b)
            if n:
                return n
            self.f.close()
            self.f = None

    def close(self):
        if self.f:
            self.f.close()
        super().close()


def traces(stream, limit=None):
    """The trace files (bytes) of the tar stream. A cut archive raises tarfile.ReadError."""
    n = 0
    with tarfile.open(fileobj=stream, mode="r|") as tar:
        for m in tar:
            tar.members = []                    # or it would keep a record of every file
            if m.isreg() and "/trace_full_" in m.name and m.size < MAX_MEMBER:
                yield tar.extractfile(m).read()
                n += 1
                if limit and n >= limit:
                    return


STATE = None


def init(airports, airlines, by_iata, routes, start):
    global STATE
    STATE = (Index(airports), airlines, by_iata, routes, start)
    try:
        os.nice(10)
    except OSError:
        pass


def work(blob):
    count = collections.Counter(traces=1)
    index, airlines, by_iata, routes, start = STATE
    try:
        if blob[:2] == b"\x1f\x8b":
            z = zlib.decompressobj(31)
            blob = z.decompress(blob, MAX_JSON)
            if z.unconsumed_tail:
                raise ValueError("too large")
        if not HAS_CALLSIGN.search(blob):
            count["aircraft: no airline-like callsign"] += 1
            return [], count
        doc = json.loads(blob)
        if abs(doc["timestamp"] - start) > 1:
            count["aircraft: another day"] += 1
            return [], count
        return observe(doc, index, airlines, by_iata, routes, count), count
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, zlib.error, RecursionError):
        return [], collections.Counter({"traces": 1, "aircraft: unreadable": 1})


def run(blobs, args, jobs):
    """(rows, counts) of all traces, at most a few hundred of them in memory."""
    out, count = [], collections.Counter()
    room = threading.Semaphore(64 * jobs)

    def feed():
        for b in blobs:
            room.acquire()
            yield b

    with multiprocessing.Pool(jobs, init, args) as pool:
        for got, c in pool.imap_unordered(work, feed(), chunksize=4):
            room.release()
            out += got
            count.update(c)
            if count["traces"] % 10000 == 0:
                print(f"{count['traces']} traces, {len(out)} flights", file=sys.stderr, flush=True)
    return sorted(out), count


def write_day(path, day, rows):
    """Deterministic gzip; only flights with at least one end."""
    text = f"# day {day}\n" + "".join("\t".join(map(str, r)) + "\n" for r in rows if r[1] or r[2])
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path + ".part", "wb") as f, gzip.GzipFile("", "wb", 9, f, mtime=0) as z:
        z.write(text.encode("ascii"))
    os.replace(path + ".part", path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("parts", nargs="*", help="parts of the tar in order; none: stdin")
    ap.add_argument("--day", required=True, type=datetime.date.fromisoformat)
    ap.add_argument("--standing", required=True, help="VRS standing data: folder or .tar.gz")
    ap.add_argument("--airports", default=common.default_airports())
    ap.add_argument("--out", required=True)
    ap.add_argument("--all", help="also write every flight, those without a known end too (measure.py)")
    ap.add_argument("--jobs", type=int, default=min(4, os.cpu_count() or 1))
    ap.add_argument("--limit", type=int, help="only the first traces (a trial run)")
    a = ap.parse_args()
    began = time.time()
    airports, _ = common.read_airports(a.airports)
    airlines, by_iata = common.read_airlines(a.standing)
    routes = common.read_routes(a.standing, airlines, airports)
    if not airports or not routes:
        sys.exit("no airports or no routes")
    start = datetime.datetime(a.day.year, a.day.month, a.day.day, tzinfo=datetime.timezone.utc).timestamp()
    stream = io.BufferedReader(Parts(a.parts), 1 << 20) if a.parts else sys.stdin.buffer
    rows, count = run(traces(stream, a.limit), (airports, airlines, by_iata, routes, start), max(1, a.jobs))
    for k in sorted(count):
        print(f"{count[k]:8d} {k}")
    if not a.limit and count["traces"] < MIN_TRACES:
        sys.exit(f"only {count['traces']} traces: not a whole day")
    if count["aircraft: unreadable"] > 0.02 * count["traces"] or count["aircraft: another day"] > 0.02 * count["traces"]:
        sys.exit("too many unreadable traces or traces of another day")
    write_day(a.out, a.day, rows)
    if a.all:
        with open(a.all, "w", encoding="ascii") as f:
            f.writelines("\t".join(map(str, r)) + "\n" for r in rows)
    print(f"{a.day}: {sum(1 for r in rows if r[1] or r[2])} flights, {os.path.getsize(a.out)} bytes, {time.time() - began:.0f} s")


if __name__ == "__main__":
    main()
