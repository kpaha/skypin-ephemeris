#!/usr/bin/env python3
"""How far zone-map.skyz is from the exact polygons: random points on land, and all airports.

    python3 -I measure.py --zones raw/2026f/timezones.geojson.zip [--points 200000]
                          [--land ../sights-mirror/raw/naturalearth/5.1.2/ne_10m_land.zip] OUT...

Without --land (Natural Earth, see ../sights-mirror) the points are anywhere inside a zone, coastal
waters included. A wrong point's distance is the one to the border of the zone it really is in.
"""
import argparse
import math
import os
import random
import statistics
import sys
import time

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import convert  # noqa: E402
import read_zones  # noqa: E402
import zones as Z  # noqa: E402


def land_zone(path):
    sys.path.insert(0, os.path.join(HERE, "../sights-mirror"))
    import geo
    from array import array
    _, layer = geo.read_layer(path)
    rings = [(array("i", [round(p[0] * Z.U) for p in r]), array("i", [round(p[1] * Z.U) for p in r]))
             for _, (_, parts) in layer for r in parts]
    return Z.Zone("land", rings)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out", nargs="+")
    ap.add_argument("--zones", required=True)
    ap.add_argument("--airports", default=convert.default_airports())
    ap.add_argument("--land")
    ap.add_argument("--points", type=int, default=200_000)
    a = ap.parse_args()
    zones = Z.load(a.zones)
    Z.set_areas(zones)
    rank = Z.precedence(zones)
    rnd = random.Random(1)

    def exact(points):
        return [max(f, key=lambda i: rank[i]) if f else None for f in Z.locate(zones, points)]

    land = land_zone(a.land) if a.land else None
    points, truth = [], []
    while len(points) < a.points:
        # Many points on each of some random parallels: a parallel costs as much as a point.
        some = []
        for _ in range(1000):
            lat = round(math.degrees(math.asin(rnd.uniform(-1, 1))) * Z.U)
            some += [(rnd.randrange(-180 * Z.U, 180 * Z.U), lat) for _ in range(100)]
        if land:
            some = [p for p, f in zip(some, Z.locate([land], some)) if f]
        for p, z in zip(some, exact(some)):
            if z is not None:
                points.append(p)
                truth.append(z)
    airports = [(x, y) for _, x, y, _ in convert.read_airports(a.airports)]
    airport_truth = exact(airports)
    for out in a.out:
        m = read_zones.ZoneMap.open(os.path.join(out, "zone-map.skyz"))
        name = f"{out}: {m.n} cells/degree, {os.path.getsize(os.path.join(out, 'zone-map.skyz'))} bytes"
        t = time.perf_counter()
        wrong = [i for i, (x, y) in enumerate(points) if m.at(y / Z.U, x / Z.U) != zones[truth[i]].tzid]
        us = (time.perf_counter() - t) / len(points) * 1e6
        far = sorted(Z.nearest([zones[truth[i]]], *points[i], 50)[1] for i in wrong[:300])
        bad = sum(m.at(y / Z.U, x / Z.U) != zones[z].tzid for (x, y), z in zip(airports, airport_truth))
        print(f"{name}: wrong {len(wrong)} of {len(points)} = {len(wrong) / len(points):.4%}; "
              f"km from the border: median {statistics.median(far):.2f}, 95% {far[int(len(far) * .95)]:.2f}, max {far[-1]:.2f}; "
              f"airports wrong {bad} of {len(airports)}; {us:.1f} us/lookup", flush=True)


if __name__ == "__main__":
    main()
