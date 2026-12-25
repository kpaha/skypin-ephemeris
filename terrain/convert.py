#!/usr/bin/env python3
"""ETOPO 2022 -> SkyPin terrain files (FORMAT.md): terrain-base.bin.gz, the tiles
<N|S><lat><E|W><lon>.bin.gz and manifest.json, all in one folder (default raw/out/).

    python3 -I convert.py [--out DIR] [--date YYYYMMDD] [--land5 mean|max]

Needs the files of fetch.py. The decoded 1′ grids are kept in raw/cache/ (1.6 GB); delete that
folder after changing grids.py or the sources. Python 3 standard library only, all CPU cores.
"""
import argparse
import array
import datetime
import gzip
import hashlib
import json
import multiprocessing as mp
import os
import sys
import time

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from grids import COLS, NODATA, ROWS, Grid, prepare  # noqa: E402
from read_terrain import (DEPTH, FLAG_MASK, GEOID, HEADER, KIND_BASE, KIND_TILE, LAND, MAGIC,  # noqa: E402
                          SECTION, VERSION, median_predict, tile_name)

HERE = os.path.dirname(os.path.abspath(__file__))
RAW = os.environ.get("TERRAIN_RAW") or os.path.join(HERE, "raw")
SOURCE = "NOAA NCEI ETOPO 2022 v1 60″ (surface, EGM2008 geoid); Natural Earth 5.1.2 (land, lakes)"


def log(*args):
    print(time.strftime("%H:%M:%S"), *args, file=sys.stderr, flush=True)


# ---- encoding ---------------------------------------------------------------------------------
def varint(n):
    out = bytearray()
    while n > 127:
        out.append(n & 127 | 128)
        n >>= 7
    out.append(n)
    return bytes(out)


def encode_grid(rows, masked):
    """Rows (southernmost first) -> payload: run lengths if masked, then the low and the high
    bytes of the zigzag residuals of the median predictor."""
    runs, low, high = bytearray(), bytearray(), bytearray()
    up = [0] * len(rows[0])
    for row in rows:
        cur = [0 if v == NODATA else v for v in row]
        if masked:
            valid, length = False, 0
            for v in row:
                if (v != NODATA) != valid:
                    runs += varint(length)
                    valid, length = not valid, 0
                length += 1
            runs += varint(length)
        elif NODATA in row:
            raise ValueError("NODATA in a section without a mask")
        left = up_left = 0
        for c, v in enumerate(cur):
            if row[c] != NODATA:
                d = v - median_predict(left, up[c], up_left)
                z = d << 1 if d >= 0 else -2 * d - 1
                low.append(z & 255)
                high.append(z >> 8)
            left, up_left = v, up[c]
        up = cur
    return bytes(runs + low + high)


def section(kind, rows, south, west, step, unit, masked):
    payload = encode_grid(rows, masked)
    head = SECTION.pack(kind, FLAG_MASK if masked else 0, len(rows), len(rows[0]),
                        south, west, step, unit, len(payload), 0)
    return head, payload


def build_file(kind, created, lat, lon, sections):
    size = HEADER.size + sum(len(h) + len(p) for h, p in sections)
    return b"".join([HEADER.pack(MAGIC, VERSION, kind, created, len(sections), lat, lon, size)]
                    + [h for h, _ in sections] + [p for _, p in sections])


def compress(data):
    return gzip.compress(data, 9, mtime=0)


# ---- grids of the base file ---------------------------------------------------------------------
def land5_rows(land, rows):
    """5′ rows (index from the north) of the 1′ land grid: [(mean row, max row)]. Ocean cells
    count as 0; a cell without any land is NODATA."""
    out = []
    for r5 in rows:
        src = [land.row(r5 * 5 + k).tolist() for k in range(5)]
        mean, top = array.array("h"), array.array("h")
        for c in range(0, COLS, 5):
            v = [x for s in src for x in s[c:c + 5]]
            sea = v.count(NODATA)
            if sea == 25:
                mean.append(NODATA)
                top.append(NODATA)
            else:
                mean.append(round((sum(v) - sea * NODATA) / 25))
                m = max(v)
                top.append(max(m, 0) if sea else m)
        out.append((mean, top))
    return out


def depth10_rows(surface, land, rows):
    """10′ rows of the ocean depth in 100 m units: mean over the ocean cells; NODATA without."""
    out = []
    for r in rows:
        src = [surface.row(r * 10 + k).tolist() for k in range(10)]
        cls = [land.row(r * 10 + k).tolist() for k in range(10)]
        row = array.array("h")
        for c in range(0, COLS, 10):
            v = [h for s, k in zip(src, cls)
                 for h, m in zip(s[c:c + 10], k[c:c + 10]) if m == NODATA]
            row.append(max(0, round(-sum(v) / len(v) / 100)) if v else NODATA)
        out.append(row)
    return out


def geoid_nodes(geoid, step_deg=1):
    """Geoid at whole degrees from the south pole, 0.1 m units. A node lies between four cells:
    their mean; at a pole the mean of the nearest row."""
    n = step_deg * 60
    out = []
    for r in range(ROWS, -1, -n):
        if r in (0, ROWS):
            row = geoid.row(0 if r == 0 else ROWS - 1)
            out.append([round(sum(row) / COLS / 10)] * (COLS // n))
        else:
            a, b = geoid.row(r - 1), geoid.row(r)
            out.append([round((a[c - 1] + a[c] + b[c - 1] + b[c]) / 40)
                        for c in range(0, COLS, n)])
    return out


def _base_part(args):
    cache, r0, r1 = args
    land = Grid(os.path.join(cache, "land.i16"))
    surface = Grid(os.path.join(cache, "surface.i16"))
    return land5_rows(land, range(r0 * 2, r1 * 2)), depth10_rows(surface, land, range(r0, r1))


def base_grids(cache):
    """(mean 5′ rows, max 5′ rows, depth rows), north to south."""
    n = ROWS // 10
    with mp.Pool() as pool:
        parts = pool.map(_base_part, [(cache, r, min(r + 20, n)) for r in range(0, n, 20)], 1)
    land5 = [row for p in parts for row in p[0]]
    return [m for m, _ in land5], [t for _, t in land5], [row for p in parts for row in p[1]]


def base_sections(land5, depth10, geoid):
    return [
        section(LAND, land5[::-1], -90 * 3600 + 150, -180 * 3600 + 150, 300, 100, True),
        section(DEPTH, depth10[::-1], -90 * 3600 + 300, -180 * 3600 + 300, 600, 10000, True),
        section(GEOID, geoid, -90 * 3600, -180 * 3600, 3600, 10, False),
    ]


# ---- tiles --------------------------------------------------------------------------------------
TILES_FROM_LAT = -60      # no tiles further south: the base file is enough over the ice sheet


def tile_rows(land, lat, lon):
    """602 × 602 cells: the 10° tile and one cell around it, southernmost row first."""
    rows = []
    c0 = (lon + 180) * 60 - 1
    for k in range(602):
        r = (90 - lat) * 60 - k             # k = 0: the row south of the tile
        shift = 0
        if r < 0:
            r, shift = -1 - r, COLS // 2
        elif r >= ROWS:
            r, shift = 2 * ROWS - 1 - r, COLS // 2
        src = land.row(r)
        a = (c0 + shift) % COLS
        row = src[a:a + 602].tolist()
        if len(row) < 602:
            row += src[:602 - len(row)].tolist()
        rows.append(row)
    return rows


def _tile(args):
    cache, out, created, lat, lon = args
    rows = tile_rows(Grid(os.path.join(cache, "land.i16")), lat, lon)
    inner = [v for row in rows[1:-1] for v in row[1:-1] if v != NODATA]
    if not inner:
        return None
    sec = section(LAND, rows, lat * 3600 - 30, lon * 3600 - 30, 60, 100, True)
    raw = build_file(KIND_TILE, created, lat, lon, [sec])
    data = compress(raw)
    name = tile_name(lat, lon)
    with open(os.path.join(out, name), "wb") as f:
        f.write(data)
    return {"name": name, "lat": lat, "lon": lon, "land": round(len(inner) / 360000, 4),
            "min": min(inner), "max": max(inner), "rawBytes": len(raw), "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest()}


def write_json(path, value):
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(value, f, indent=1, ensure_ascii=False)
        f.write("\n")
    os.replace(path + ".tmp", path)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=os.path.join(RAW, "out"))
    ap.add_argument("--date", type=int, default=int(datetime.date.today().strftime("%Y%m%d")))
    ap.add_argument("--land5", choices=("mean", "max"), default="mean")
    a = ap.parse_args()
    t0 = time.time()
    cache = os.path.join(RAW, "cache")
    prepare(RAW, cache, log)
    log(f"1′ grids ready, {time.time() - t0:.0f}s")

    os.makedirs(a.out, exist_ok=True)
    for n in os.listdir(a.out):
        if n.endswith(".bin.gz") or n == "manifest.json":
            os.remove(os.path.join(a.out, n))

    mean, top, depth = base_grids(cache)
    geoid = geoid_nodes(Grid(os.path.join(cache, "geoid.i16")))
    sections = base_sections(mean if a.land5 == "mean" else top, depth, geoid)
    raw = build_file(KIND_BASE, a.date, -90, -180, sections)
    data = compress(raw)
    with open(os.path.join(a.out, "terrain-base.bin.gz"), "wb") as f:
        f.write(data)
    parts = {n: {"rawBytes": len(p), "gzipBytes": len(compress(p))}
             for n, (_, p) in zip(("land", "depth", "geoid"), sections)}
    log(f"base: {len(data)} bytes ({len(raw)} raw), {parts}, {time.time() - t0:.0f}s")

    jobs = [(cache, a.out, a.date, lat, lon)
            for lat in range(TILES_FROM_LAT, 90, 10) for lon in range(-180, 180, 10)]
    with mp.Pool() as pool:
        tiles = [t for t in pool.imap(_tile, jobs, 4) if t]
    sizes = sorted(t["bytes"] for t in tiles)
    log(f"tiles: {len(tiles)}, min {sizes[0]}, median {sizes[len(sizes) // 2]}, max {sizes[-1]}, "
        f"total {sum(sizes)}")
    d = str(a.date)
    write_json(os.path.join(a.out, "manifest.json"), {
        "format": VERSION, "generated": f"{d[:4]}-{d[4:6]}-{d[6:]}",
        "licence": "public domain", "attribution": "Relief: NOAA ETOPO 2022", "source": SOURCE,
        "tileDegrees": 10,
        "base": {"name": "terrain-base.bin.gz", "land5": a.land5, "rawBytes": len(raw),
                 "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                 "sections": parts},
        "tileCount": len(tiles), "tileBytes": sum(sizes), "tiles": tiles})
    log(f"done in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
