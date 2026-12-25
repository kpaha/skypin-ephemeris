#!/usr/bin/env python3
"""Golden test data for the Kotlin (and later Swift) terrain core, from the Python reference.

    python3 -I backend/terrain-mirror/make_golden.py [OUT_DIR]

A small synthetic world on the real grids: a mountain island at (46, 8), land below sea level
around (32, 35), a cone across the antimeridian at 60° N, ice on both poles, ocean of varying
depth, a smooth geoid. Written with convert.py's writer: base file, four tiles, manifest.json; a
fifth square (N30E030) has land but no tile, as if it was not made. golden.json holds what
read_terrain.py answers for a fixed set of points, with and without the tiles.

Default OUT_DIR: android/core/terrain/src/test/resources/golden. Deterministic (gzip mtime 0).
Python 3 standard library only.
"""
import hashlib
import json
import math
import os
import random
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import convert  # noqa: E402
import read_terrain as rt  # noqa: E402

DEFAULT_OUT = os.path.join(HERE, "..", "..", "android", "core", "terrain", "src", "test",
                           "resources", "golden")
CREATED = 20261225
N = rt.NODATA
TILES = [(40, 0), (50, 170), (50, -180), (80, 0)]


def noise(lat, lon):
    """Deterministic roughness, 0..1, one value per 1′ cell."""
    k = (round(lat * 60 - 0.5) * 7919 + round(lon * 60 - 0.5) * 104729) & 0xFFFFFFFF
    k = (k ^ k >> 13) * 1274126177 & 0xFFFFFFFF
    return (k >> 16 & 255) / 255


def height(lat, lon):
    """Land height in metres at a point, NODATA over the ocean."""
    if lat > 88.5 or lat < -89:
        return 40 if lat > 0 else 2800
    d = math.hypot(lat - 46, (lon - 8) * 0.7)
    if d < 0.9:
        return round(4000 * (1 - d / 0.9) ** 2 + 300 * noise(lat, lon) * (1 - d / 0.9)) - 5
    if abs(lat - 32) < 1 and abs(lon - 35) < 1:
        return -430 + round(300 * max(abs(lat - 32), abs(lon - 35)))
    d = math.hypot(lat - 59.5, (abs(lon) - 180) * 0.5)
    if d < 0.6:
        return round(1500 * (1 - d / 0.6))
    return N


def busy(lat):
    """Latitudes with land."""
    return lat > 88 or lat < -88.5 or 45 < lat < 47 or 30.9 < lat < 33.1 or 58.8 < lat < 60.2


def grid(rows, cols, south, west, step, f):
    out = []
    for r in range(rows):
        lat = (south + r * step) / 3600
        out.append([f(lat, (west + c * step) / 3600) for c in range(cols)] if busy(lat)
                   else [N] * cols)
    return out


def base_sections():
    land = grid(2160, 4320, -90 * 3600 + 150, -180 * 3600 + 150, 300, height)
    depth = []
    for r in range(1080):
        lat = -90 + (r + 0.5) / 6
        d = [5 + (r // 60 + c // 90) % 40 for c in range(2160)]
        if busy(lat):
            # A 10′ cell without any ocean 5′ cell has no depth.
            a, b = land[2 * r], land[2 * r + 1]
            for c in range(2160):
                if N not in (a[2 * c], a[2 * c + 1], b[2 * c], b[2 * c + 1]):
                    d[c] = N
        depth.append(d)
    geoid = [[round(300 * math.cos(math.radians(lat)) * math.sin(math.radians(2 * (lon // 6 * 6)))
                    + 2 * lat) for lon in range(-180, 180)] for lat in range(-90, 91)]
    return convert.base_sections(land[::-1], depth[::-1], geoid)


def write_file(out, name, kind, lat, lon, sections):
    raw = convert.build_file(kind, CREATED, lat, lon, sections)
    data = convert.compress(raw)
    path = os.path.join(out, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return {"name": name, "rawBytes": len(raw), "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest()}


def world(out):
    base = write_file(out, "terrain-base.bin.gz", rt.KIND_BASE, -90, -180, base_sections())
    base["land5"] = "mean"
    tiles = []
    for lat, lon in TILES:
        def f(y, x):
            if y > 90:                                 # the row beyond the pole
                y, x = 180 - y, x + 180
            return height(y, (x + 180) % 360 - 180)
        rows = grid(602, 602, lat * 3600 - 30, lon * 3600 - 30, 60, f)
        inner = [v for row in rows[1:-1] for v in row[1:-1] if v != N]
        e = write_file(out, "tiles/" + rt.tile_name(lat, lon), rt.KIND_TILE, lat, lon,
                       [convert.section(rt.LAND, rows, lat * 3600 - 30, lon * 3600 - 30, 60, 100,
                                        True)])
        e.update(lat=lat, lon=lon, land=round(len(inner) / 360000, 4), min=min(inner),
                 max=max(inner))
        tiles.append(e)
    convert.write_json(os.path.join(out, "manifest.json"), {
        "format": rt.VERSION, "generated": "2026-12-25", "licence": "public domain",
        "attribution": "synthetic", "source": "make_golden.py", "tileDegrees": 10, "base": base,
        "tileCount": len(tiles), "tileBytes": sum(t["bytes"] for t in tiles), "tiles": tiles})


def points():
    rnd = random.Random(20261225)
    out = [(90.0, 0.0), (90.0, 123.4), (-90.0, 0.0), (-90.0, -77.0), (89.99, 179.99),
           (-89.97, -179.99), (0.0, 0.0), (46.0, 8.0), (45.999, 8.001), (32.0, 35.0),
           (59.5, 180.0), (59.5, -180.0), (59.5, 179.9999), (59.5, -179.9999), (60.0, 180.0),
           (59.99999, 179.5), (50.0, 170.0), (40.0, 0.0), (49.99999, 9.99999), (0.0, 180.0),
           (12.5, 359.0), (12.5, -190.0)]
    for lat, lon, r in ((46, 8, 1.4), (32, 35, 1.3), (59.5, 180, 1.4), (89, 5, 1), (-89.3, 5, 0.6)):
        for _ in range(24):
            y, x = lat + rnd.uniform(-r, r), lon + rnd.uniform(-r, r) * 1.6
            out.append((round(min(y, 90), 5), round((x + 180) % 360 - 180, 5)))
    for _ in range(20):
        out.append((round(rnd.uniform(-90, 90), 5), round(rnd.uniform(-180, 180), 5)))
    return out


def answers(t, lat, lon, h):
    return {"elevation": t.elevation(lat, lon), "ocean": t.is_ocean(lat, lon),
            "depth": t.depth(lat, lon), "above_sea": t.height_above_sea(lat, lon, h),
            "above_ground": t.height_above_ground(lat, lon, h)}


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_OUT
    os.makedirs(out, exist_ok=True)
    world(out)
    detailed, base = rt.Terrain(out), rt.Terrain(out, detailed=False)
    rows = []
    for i, (lat, lon) in enumerate(points()):
        h = (11000.0, 250.5, -12.25)[i % 3]
        rows.append({"lat": lat, "lon": lon, "h": h, "geoid": base.geoid(lat, lon),
                     "tiles": answers(detailed, lat, lon, h), "base": answers(base, lat, lon, h)})
    with open(os.path.join(out, "golden.json"), "w", encoding="utf-8") as f:
        f.write('{"created": %d, "points": [\n' % CREATED)
        f.write(",\n".join(json.dumps(r) for r in rows))
        f.write("\n]}\n")


if __name__ == "__main__":
    main()
