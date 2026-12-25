#!/usr/bin/env python3
"""airports.csv + time zone polygons -> airport-zones.tsv, zone-map.skyz, manifest.json (FORMAT.md).

    python3 -I convert.py --zones raw/2026f/timezones.geojson.zip --release 2026f
                          [--airports airports.csv] [--out raw/out] [--generated 2026-12-25T12:00Z]
                          [--cells 50]

Python 3 standard library only, one process, about 10 s and 1 GB of memory.
"""
import argparse
import csv
import datetime
import gzip
import hashlib
import json
import math
import os
import re
import struct
import sys
import time
from array import array

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fallback  # noqa: E402
import zones as Z  # noqa: E402

FORMAT = 1
AIRPORT_FILE = "airport-zones.tsv"
MAP_FILE = "zone-map.skyz"
MAGIC = b"SKYZ"
CELLS = 50                          # cells per degree: 0.02 degrees, 2.2 km (README "Precision")
NEAREST_LIMIT_KM = 50.0             # an airport outside every zone takes the nearest one this close
# Airports that keep the time of the other side of a border next to them, whatever the polygons say.
OVERRIDES = {
    "YBCG": "Australia/Brisbane",   # Gold Coast: on the state line, Queensland time all year
}
LICENCE = "ODbL 1.0"
ATTRIBUTION = "© OpenStreetMap contributors"
SOURCE = "timezone-boundary-builder"
IDENT = re.compile(r"^[A-Za-z0-9-]+$")
APP_CSV = os.path.join(HERE, "../../android/core/data/src/main/assets/airports/airports.csv")


def log(*args):
    print(time.strftime("%H:%M:%S"), *args, flush=True)


def default_airports():
    here = os.path.join(HERE, "airports.csv")       # the mirror repository has its own copy
    return here if os.path.exists(here) else os.path.normpath(APP_CSV)


def read_airports(path):
    """[(ident, lon, lat, row)] with coordinates in units."""
    with open(path, encoding="utf-8", newline="") as f:
        out = [(r["ident"], round(float(r["longitude_deg"]) * Z.U), round(float(r["latitude_deg"]) * Z.U), r)
               for r in csv.DictReader(f)]
    ids = [a[0] for a in out]
    if len(set(ids)) != len(ids) or not all(IDENT.match(i) for i in ids):
        raise ValueError(f"{path}: repeated or bad idents")
    return out


def assign_airports(zones, rank, airports):
    """{ident: zone index}, and the lines for the log about overlaps and airports outside every zone."""
    out, notes = {}, []
    for (ident, lon, lat, row), found in zip(airports, Z.locate(zones, [(a[1], a[2]) for a in airports])):
        where = f"{ident} {row.get('name', '')} ({lat / Z.U:.4f}, {lon / Z.U:.4f})"
        if found:
            out[ident] = max(found, key=lambda i: rank[i])
            if len(found) > 1:
                others = ", ".join(zones[i].tzid for i in found if i != out[ident])
                notes.append(f"overlap: {where}: {zones[out[ident]].tzid}, also in {others}")
            continue
        near = Z.nearest(zones, lon, lat, NEAREST_LIMIT_KM)
        if near is None:
            notes.append(f"NO ZONE within {NEAREST_LIMIT_KM:.0f} km: {where}")
        else:
            out[ident] = near[0]
            notes.append(f"nearest: {where}: {zones[near[0]].tzid}, {near[1]:.1f} km")
    ids = [z.tzid for z in zones]
    for ident in sorted(OVERRIDES.keys() & out.keys()):
        notes.append(f"override: {ident}: {OVERRIDES[ident]} instead of {ids[out[ident]]}")
        out[ident] = ids.index(OVERRIDES[ident])
    return out, notes


def raster(zones, rank, n):
    """Rows from the south, each a list of [value, end column]: value 0 = no zone, else zone index + 1.

    A cell has the zone of its centre. A zone that no centre meets (Vatican) keeps the cell of an
    interior point, unless a larger zone covers it there.
    """
    step = Z.U // n
    if Z.U % n or step % 2:
        raise ValueError(f"{n} cells per degree do not divide a degree")
    width = 360 * n
    lats = [-90 * Z.U + step // 2 + k * step for k in range(180 * n)]
    spans = [[] for _ in lats]
    seen = set()

    def column(x):                  # the first cell whose centre is not west of x
        return min(max(math.ceil((x + 180 * Z.U - step // 2) / step), 0), width)

    for i in sorted(range(len(zones)), key=lambda i: rank[i]):      # the larger zone is painted last
        for r, xs in Z.crossings(zones[i], lats).items():
            for a, b in zip(xs[::2], xs[1::2]):
                a, b = column(a), column(b)
                if b > a:
                    spans[r].append((i + 1, a, b))
    rows = [_paint(s, width) for s in spans]
    for row in rows:
        seen.update(v for v, _ in row)
    for i, z in enumerate(zones):
        if i + 1 in seen:
            continue
        lon, lat = Z.interior_point(z)
        if max(Z.locate(zones, [(lon, lat)])[0], key=lambda k: rank[k]) != i:
            continue                # wholly inside a larger one
        r, c = (lat + 90 * Z.U) // step, (lon + 180 * Z.U) // step
        spans[r].append((i + 1, c, c + 1))
        rows[r] = _paint(spans[r], width)
    return rows


def _paint(spans, width):
    line = array("H", bytes(2 * width))
    cuts = {0, width}
    for v, a, b in spans:
        line[a:b] = array("H", [v]) * (b - a)
        cuts.update((a, b))
    cuts = sorted(cuts)
    row = []
    for a, b in zip(cuts, cuts[1:]):
        if row and row[-1][0] == line[a]:
            row[-1][1] = b
        else:
            row.append([line[a], b])
    return row


def predict(row, i, start, prev, j):
    """Where the run [i] of [row], which begins at [start], should end, judging by the row below it.

    That is the first border there, east of [start], between the same two zones; without one, [start].
    [j] is where the search in [prev] begins: the first run there that ends east of [start].
    """
    while j < len(prev) - 1:
        if prev[j][0] == row[i][0] and prev[j + 1][0] == row[i + 1][0]:
            return prev[j][1]
        j += 1
    return start


def encode_map(ids, substitutes, rows, n):
    """zone-map.skyz before gzip."""
    used = sorted({v for row in rows for v, _ in row} - {0})
    number = {0: 0, **{v: k + 1 for k, v in enumerate(used)}}
    rows = [[(number[v], e) for v, e in row] for row in rows]
    head = bytearray(MAGIC + struct.pack("<BBHI", FORMAT, n, len(used), sum(map(len, rows))))
    for v in used:
        for s in (ids[v - 1], substitutes[ids[v - 1]]):
            head += bytes([len(s)]) + s.encode("ascii")
    high, low = bytearray(), bytearray()
    prev = []
    for row in rows:
        start = j = 0
        for i in range(len(row) - 1):               # the last run ends at the antimeridian
            while j < len(prev) and prev[j][1] <= start:
                j += 1
            d = row[i][1] - predict(row, i, start, prev, j)
            d = 2 * d if d >= 0 else -2 * d - 1
            high.append(d >> 8)
            low.append(d & 255)
            start = row[i][1]
        prev = row
    return bytes(head) + struct.pack(f"<{len(rows)}H", *map(len, rows)) + \
        b"".join(struct.pack("<H", v) for row in rows for v, _ in row) + bytes(high) + bytes(low)


def encode_airports(ids, substitutes, assigned):
    """airport-zones.tsv: zone, substitute, idents."""
    by_zone = {}
    for ident, i in assigned.items():
        by_zone.setdefault(ids[i], []).append(ident)
    return "".join(f"{z}\t{substitutes[z]}\t{' '.join(sorted(a))}\n" for z, a in sorted(by_zone.items())).encode("ascii")


def write_manifest(out, generated, release, source_sha, counts, files):
    entries = []
    for name, kind, data, raw in files:
        with open(os.path.join(out, name), "wb") as f:
            f.write(data)
        entries.append({"name": name, "kind": kind, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                        "rawBytes": len(raw), "rawSha256": hashlib.sha256(raw).hexdigest()})
    manifest = {"format": FORMAT, "generated": generated,
                "source": {"name": SOURCE, "release": release, "sha256": source_sha},
                "licence": LICENCE, "attribution": ATTRIBUTION, **counts, "files": entries}
    with open(os.path.join(out, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
        f.write("\n")
    return manifest


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def build(zones, airports, out, release, source_sha, generated, cells=CELLS):
    os.makedirs(out, exist_ok=True)
    ids = [z.tzid for z in zones]
    Z.set_areas(zones)
    rank = Z.precedence(zones)
    log(f"{len(zones)} zones, {sum(len(x) for z in zones for x, _ in z.rings)} points")
    assigned, notes = assign_airports(zones, rank, airports)
    for line in notes:
        log(line)
    points = {}
    for z in zones:
        lon, lat = Z.interior_point(z)
        points[z.tzid] = (lon / Z.U, lat / Z.U)
    subst = fallback.substitutes(points, int(generated[:4]))
    log("substitutes for older phones:", ", ".join(f"{a} -> {b or 'NONE'}" for a, b in subst.items() if b or a not in fallback.established()))
    rows = raster(zones, rank, cells)
    raw_map = encode_map(ids, subst, rows, cells)
    table = encode_airports(ids, subst, assigned)
    seen = {v for row in rows for v, _ in row} - {0}
    lost = [z for i, z in enumerate(ids) if i + 1 not in seen]
    log(f"map: {len(rows)} rows, {sum(map(len, rows))} runs, {len(seen)} zones; wholly inside a larger one: {', '.join(lost) or 'none'}")
    m = write_manifest(out, generated, release, source_sha,
                       {"airports": len(assigned), "zones": len(set(assigned.values())), "mapZones": len(seen)},
                       [(AIRPORT_FILE, "airports", table, table),
                        (MAP_FILE, "map", gzip.compress(raw_map, 9, mtime=0), raw_map)])
    for e in m["files"]:
        log(f"{e['name']}: {e['bytes']} bytes, {e['rawBytes']} unpacked")
    return m


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--zones", required=True)
    ap.add_argument("--release", required=True)
    ap.add_argument("--airports", default=default_airports())
    ap.add_argument("--out", default=os.path.join(HERE, "raw/out"))
    ap.add_argument("--generated", default=datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%MZ"))
    ap.add_argument("--cells", type=int, default=CELLS)
    a = ap.parse_args()
    if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\dZ", a.generated):
        ap.error("--generated must look like 2026-12-25T12:00Z")
    airports = read_airports(a.airports)
    log(f"{len(airports)} airports in {a.airports}")
    build(Z.load(a.zones), airports, a.out, a.release, sha256_file(a.zones), a.generated, a.cells)


if __name__ == "__main__":
    main()
