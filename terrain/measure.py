#!/usr/bin/env python3
"""Quality report of the converted files -> stdout. Run after convert.py.

    python3 -I measure.py [--out DIR]

- file sizes; - error of the 5′ land grid (mean and max of the 1′ cells) interpolated to every
1′ land cell; - geoid 1° (and finer) against the full 1′ grid; - spot checks, base and tiles.
Errors are weighted by cell area. Relief class of a cell: max - min of the 1′ land cells in its
10′ × 10′ block. Everything is against ETOPO's own 1′ cell averages, not the true ground.
"""
import argparse
import json
import math
import multiprocessing as mp
import os
import sys
import time

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from convert import RAW, base_grids, geoid_nodes, log  # noqa: E402
from grids import COLS, NODATA, ROWS, Grid, cell_lat  # noqa: E402
from read_terrain import Terrain  # noqa: E402

CLASSES = [("plain, < 100 m", 100), ("hills, 100-500 m", 500), ("mountains, 500-1500 m", 1500),
           ("high mountains, > 1500 m", 1e9)]
CACHE = os.path.join(RAW, "cache")
SPOTS = [
    ("Dead Sea (surface -430)", 31.50, 35.48), ("Everest summit", 27.988, 86.925),
    ("Mont Blanc", 45.833, 6.865), ("Greenland ice top", 72.58, -38.46),
    ("South Pole ice", -90.0, 0.0), ("Vostok ice", -78.46, 106.84),
    ("Challenger Deep", 11.37, 142.59), ("Mid Atlantic", 30.0, -50.0), ("North Sea", 56.0, 3.0),
    ("Netherlands, Zuidplaspolder", 52.00, 4.62), ("Flevoland", 52.45, 5.45),
    ("EHAM (-3)", 52.309, 4.764), ("KDEN (1655)", 39.862, -104.673),
    ("SLLP (4061)", -16.513, -68.192), ("EGLL (25)", 51.4706, -0.4619),
    ("LSGG (430)", 46.238, 6.109), ("Death Valley, Badwater (-86)", 36.242, -116.825),
    ("Caspian Sea (-29)", 41.5, 51.0), ("Lake Baikal (456)", 53.5, 107.9),
    ("Lake Superior (183)", 47.5, -87.5), ("Lake Michigan (176)", 43.5, -87.0),
    ("Lake Huron (176)", 44.8, -82.4), ("Lake Erie (174)", 42.2, -81.0),
    ("Lake Ontario (75)", 43.6, -77.5), ("Lake Ladoga (5)", 61.0, 31.0),
    ("Great Slave Lake (156)", 61.5, -114.5), ("Lake Tanganyika (773)", -6.5, 29.8),
    ("Lake Victoria (1134)", -1.0, 33.0), ("Issyk-Kul (1607)", 42.4, 77.2),
]


class Stats:
    def __init__(self):
        self.w = self.sum = self.square = self.top = 0.0
        self.hist = {}

    def add_row(self, errors, weight):
        for e in errors:
            k = int(abs(e))
            self.hist[k] = self.hist.get(k, 0) + weight
        self.w += weight * len(errors)
        self.sum += weight * sum(errors)
        self.square += weight * sum([e * e for e in errors])
        self.top = max(self.top, max(errors), -min(errors))

    def merge(self, o):
        for k in ("w", "sum", "square"):
            setattr(self, k, getattr(self, k) + getattr(o, k))
        self.top = max(self.top, o.top)
        for k, v in o.hist.items():
            self.hist[k] = self.hist.get(k, 0) + v

    def quantile(self, q):
        left = self.w * q
        for k in sorted(self.hist):
            left -= self.hist[k]
            if left <= 0:
                return k + 1
        return self.top

    def __str__(self):
        return (f"bias {self.sum / self.w:+7.1f}  RMS {math.sqrt(self.square / self.w):6.1f}  "
                f"p50 {self.quantile(.5):5.0f}  p95 {self.quantile(.95):5.0f}  "
                f"p99 {self.quantile(.99):5.0f}  max {self.top:5.0f}")


def merge_all(parts):
    out = parts[0]
    for p in parts[1:]:
        for k, v in p.items():
            out[k].merge(v)
    return out


GRIDS5 = {}


def _land_part(args):
    r0, r1 = args                                   # 10′ rows
    land = Grid(os.path.join(CACHE, "land.i16"))
    res = {(g, k): Stats() for g in GRIDS5 for k in range(4)}
    n5 = COLS // 5
    for r10 in range(r0, r1):
        src = [land.row(r10 * 10 + k).tolist() for k in range(10)]
        kinds = []
        for c in range(0, COLS, 10):
            v = [x for s in src for x in s[c:c + 10] if x != NODATA]
            relief = max(v) - min(v) if v else 0
            kinds.append(next(i for i, (_, m) in enumerate(CLASSES) if relief < m))
        for k, row in enumerate(src):
            r = r10 * 10 + k
            w = math.cos(math.radians(cell_lat(r)))
            y = (r + 0.5) / 5 - 0.5
            a = math.floor(y)
            fy = y - a
            for g, rows in GRIDS5.items():
                pa, pb = rows[max(a, 0)], rows[min(a + 1, len(rows) - 1)]
                b = [(0 if u == NODATA else u) * (1 - fy) + (0 if v == NODATA else v) * fy
                     for u, v in zip(pa, pb)]
                errors = [[], [], [], []]
                for c, h in enumerate(row):
                    if h != NODATA:
                        q, m = divmod(c - 2, 5)
                        errors[kinds[c // 10]].append(
                            b[q] * (1 - m / 5) + b[(q + 1) % n5] * m / 5 - h)
                for i, e in enumerate(errors):
                    if e:
                        res[g, i].add_row(e, w)
    return res


NODES = {}


def _geoid_part(args):
    r0, r1 = args
    geoid = Grid(os.path.join(CACHE, "geoid.i16"))
    res = {g: Stats() for g in NODES}
    for r in range(r0, r1):
        row = geoid.row(r)
        w = math.cos(math.radians(cell_lat(r)))
        for g, rows in NODES.items():
            n = COLS // len(rows[0])
            y = (cell_lat(r) + 90) * 60 / n
            a = min(int(y), len(rows) - 2)
            b = [(u * (1 - y + a) + v * (y - a)) * 10 for u, v in zip(rows[a], rows[a + 1])]
            b.append(b[0])
            e = []
            for c, h in enumerate(row):
                x = (c + 0.5) / n
                i = int(x)
                e.append(b[i] * (1 - x + i) + b[i + 1] * (x - i) - h)     # centimetres
            res[g].add_row(e, w)
    return res


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=os.path.join(RAW, "out"))
    a = ap.parse_args()
    t0 = time.time()
    with open(os.path.join(a.out, "manifest.json"), encoding="utf-8") as f:
        m = json.load(f)
    print(f"base: {m['base']}")
    sizes = sorted(t["bytes"] for t in m["tiles"])
    print(f"tiles: {len(sizes)}, bytes min {sizes[0]}, median {sizes[len(sizes) // 2]}, "
          f"p90 {sizes[len(sizes) * 9 // 10]}, max {sizes[-1]}, total {sum(sizes)}")
    print("largest:", ", ".join(f"{t['name'][:7]} {t['bytes']}" for t in
                                sorted(m["tiles"], key=lambda t: -t["bytes"])[:5]))

    GRIDS5["mean"], GRIDS5["max"], _ = base_grids(CACHE)
    ctx = mp.get_context("fork")                    # workers inherit the grids
    with ctx.Pool() as pool:
        res = merge_all(pool.map(_land_part, [(r, r + 10) for r in range(0, ROWS // 10, 10)], 1))
    total = sum(res["mean", k].w for k in range(4))
    print("\n5′ land grid, interpolated, minus 1′ land cells, metres")
    for g in GRIDS5:
        whole = Stats()
        for k, (name, _) in enumerate(CLASSES):
            print(f"  {g:4} {name:25} {res[g, k].w / total:5.1%}  {res[g, k]}")
            whole.merge(res[g, k])
        print(f"  {g:4} {'all land':25} {1:5.0%}  {whole}")

    geoid = Grid(os.path.join(CACHE, "geoid.i16"))
    NODES["1°"] = geoid_nodes(geoid)
    n30 = []                                        # 30′ nodes, same rule as geoid_nodes
    for r in range(ROWS, -1, -30):
        p, q = geoid.row(min(r, ROWS - 1)), geoid.row(max(r - 1, 0))
        n30.append([round((p[c - 1] + p[c] + q[c - 1] + q[c]) / 40) for c in range(0, COLS, 30)])
    NODES["30′"] = n30
    with ctx.Pool() as pool:
        res = merge_all(pool.map(_geoid_part, [(r, r + 100) for r in range(0, ROWS, 100)], 1))
    print("\ngeoid grid, interpolated, minus the full 1′ grid, centimetres")
    for g, s in res.items():
        print(f"  {g:4} {s}")

    base, fine = Terrain(a.out, detailed=False), Terrain(a.out)
    print(f"\n{'spot':30} {'base':>7} {'tile':>7} {'geoid':>7} {'depth':>7}")
    for name, lat, lon in SPOTS:
        d = fine.depth(lat, lon)
        print(f"{name:30} {base.elevation(lat, lon):7.0f} {fine.elevation(lat, lon):7.0f} "
              f"{fine.geoid(lat, lon):7.1f} {'land' if d is None else f'{d:.0f}':>7}")
    log(f"done in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
