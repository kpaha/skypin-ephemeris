#!/usr/bin/env python3
"""Release gate for a convert.py output folder: exit 0 only if it is safe to publish.

    python3 -I check_out.py OUT [--prev PREV_MANIFEST] [--max-base 4500000]
                                [--min-tiles 375] [--max-tiles 387]
                                [--min-total 42000000] [--max-total 46000000]

Checks (every failure is listed, exit 1 if any):
  - manifest.json parses, has the current format version and all fields; tile names match their
    corners, are flat asset names, unique, none south of 60° S; counts and sums are right;
  - every listed file is on disk with the listed size and sha256, is valid gzip of rawBytes; no
    other *.bin.gz in the folder;
  - the reference reader (read_terrain) decodes every file; kind, corner, date, grid geometry and
    each tile's land share, minimum and maximum agree with the manifest;
  - there is a tile exactly for the 10° squares north of 60° S where the base file has land;
  - size budget: base <= --max-base (gzip), tile count and total tile bytes within bounds (the
    source is static, so the bounds are narrow);
  - spot checks (SPOTS): airports, Dead Sea, ice sheet, lake levels, trench, open ocean, geoid;
  - with --prev, the published manifest: different files need a different data date.
Python 3 standard library only.
"""
import argparse
import gzip
import hashlib
import json
import multiprocessing as mp
import os
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import read_terrain as rt  # noqa: E402

BASE = "terrain-base.bin.gz"
MIN_LAT = -60
LAND, SEA = "land", "sea"
# name, lat, lon, kind, expected elevation (land) or depth (sea), tolerance with the tiles,
# tolerance with the base file alone. Metres. Expected values are rounded reference values, not
# our output; the tolerances leave room for 1′ and 5′ cell means.
SPOTS = [
    ("EHAM Amsterdam", 52.309, 4.764, LAND, -3, 3, 5),
    ("KDEN Denver", 39.862, -104.673, LAND, 1655, 35, 60),
    ("SLLP La Paz", -16.513, -68.192, LAND, 4061, 60, 150),
    ("Dead Sea", 31.50, 35.48, LAND, -430, 10, 40),
    ("Greenland ice top", 72.58, -38.46, LAND, 3200, 30, 30),
    ("Lake Superior", 47.5, -87.5, LAND, 183, 1, 1),
    ("Lake Michigan", 43.5, -87.0, LAND, 176, 1, 1),
    ("Lake Huron", 44.8, -82.4, LAND, 176, 1, 1),
    ("Lake St. Clair", 42.45, -82.7, LAND, 175, 1, 1),
    ("Lake Erie", 42.2, -81.0, LAND, 174, 1, 1),
    ("Lake Ontario", 43.6, -77.5, LAND, 75, 1, 1),
    ("Lake Baikal", 53.5, 107.9, LAND, 456, 1, 1),
    ("Caspian Sea", 41.5, 51.0, LAND, -29, 1, 1),
    ("Mariana Trench", 11.37, 142.59, SEA, 10900, 1900, 1900),
    ("Mid Atlantic", 30.0, -50.0, SEA, 5000, 1000, 1000),
    ("South Pacific", -40.0, -130.0, SEA, 4500, 1500, 1500),
    ("Indian Ocean", -30.0, 80.0, SEA, 4000, 1500, 1500),
    ("North Sea", 56.0, 3.0, SEA, 70, 60, 60),
]
# EGM2008 above the WGS 84 ellipsoid: the lowest and the highest region of the geoid, Amsterdam.
# New Guinea at a grid node: the peak itself (85.8 m at 8.4° S 147.4° E) is too narrow for 1°.
GEOID_SPOTS = [("Indian Ocean low", 4.7, 78.8, -106, 2), ("New Guinea high", -8.0, 147.0, 85, 2),
               ("Amsterdam", 52.309, 4.764, 43, 2)]


def read_file(path, entry):
    """(decompressed data or None, [errors])"""
    n = entry.get("name", "?")
    if not os.path.isfile(path):
        return None, [f"{n}: not on disk"]
    with open(path, "rb") as f:
        data = f.read()
    errors = []
    if len(data) != entry.get("bytes"):
        errors.append(f"{n}: {len(data)} bytes on disk, manifest says {entry.get('bytes')}")
    if hashlib.sha256(data).hexdigest() != entry.get("sha256"):
        errors.append(f"{n}: sha256 does not match the manifest")
    try:
        raw = gzip.decompress(data)
    except Exception as e:                  # zlib.error, OSError, EOFError
        return None, errors + [f"{n}: not a valid gzip file ({e})"]
    if len(raw) != entry.get("rawBytes"):
        errors.append(f"{n}: {len(raw)} bytes decompressed, manifest says {entry.get('rawBytes')}")
    return raw, errors


def parse(raw, name, want_head, want_sections):
    """(sections or None, [errors])"""
    try:
        head, sections = rt.parse(raw)
    except Exception as e:                  # FormatError, struct.error, IndexError on broken data
        return None, [f"{name}: the reference reader rejects it: {e!r}"]
    errors = []
    if head != want_head:
        errors.append(f"{name}: header {head}, expected {want_head}")
    grids = {k: (s.rows, s.cols, s.south, s.west, s.step, s.unit, s.masked)
             for k, s in sections.items()}
    if grids != want_sections:
        errors.append(f"{name}: sections {grids}, expected {want_sections}")
    return (None if errors else sections), errors


def check_tile(args):
    out, e, created = args
    n, lat, lon = e["name"], e["lat"], e["lon"]
    raw, errors = read_file(os.path.join(out, n), e)
    if raw is None or errors:
        return errors
    sections, errors = parse(
        raw, n, {"kind": rt.KIND_TILE, "created": created, "lat": lat, "lon": lon},
        {rt.LAND: (602, 602, lat * 3600 - 30, lon * 3600 - 30, 60, 100, True)})
    if sections is None:
        return errors
    v = sections[rt.LAND].values
    inner = [x for r in range(1, 601) for x in v[r * 602 + 1:r * 602 + 601] if x != rt.NODATA]
    got = (round(len(inner) / 360000, 4), min(inner, default=None), max(inner, default=None))
    want = (e.get("land"), e.get("min"), e.get("max"))
    if got != want:
        errors.append(f"{n}: land share, min, max {got}, manifest says {want}")
    return errors


def check_manifest(m):
    errors = []
    if m.get("format") != rt.VERSION:
        errors.append(f"format {m.get('format')!r}, expected {rt.VERSION}")
    for k in ("generated", "licence", "attribution", "source", "base", "tileCount", "tileBytes"):
        if not m.get(k):
            errors.append(f"manifest has no {k!r}")
    if m.get("tileDegrees") != 10:
        errors.append(f"tileDegrees {m.get('tileDegrees')!r}, expected 10")
    base = m.get("base") or {}
    if base.get("name") != BASE:
        errors.append(f"base file is not {BASE}")
    if base.get("land5") != "mean":
        errors.append("base file is not built with the mean 5′ height")
    tiles = m.get("tiles") or []
    seen = set()
    for e in tiles:
        n, lat, lon = e.get("name"), e.get("lat"), e.get("lon")
        if not (isinstance(lat, int) and isinstance(lon, int) and lat % 10 == lon % 10 == 0
                and -90 <= lat <= 80 and -180 <= lon <= 170 and n == rt.tile_name(lat, lon)):
            errors.append(f"tile {n!r}: name does not match the corner {lat!r}, {lon!r}")
            continue
        if lat < MIN_LAT:
            errors.append(f"tile {n}: south of 60° S")
        if n in seen:
            errors.append(f"tile {n}: listed twice")
        seen.add(n)
    if m.get("tileCount") != len(tiles):
        errors.append(f"tileCount {m.get('tileCount')}, the list has {len(tiles)}")
    if m.get("tileBytes") != sum(e.get("bytes") or 0 for e in tiles):
        errors.append("tileBytes is not the sum of the tile sizes")
    return errors


def land_squares(base_land):
    """South-west corners of the 10° squares north of 60° S with a land cell in the base file."""
    found = set()
    for lat in range(MIN_LAT, 90, 10):
        for lon in range(-180, 180, 10):
            r0, c0 = (lat + 90) * 12, (lon + 180) * 12
            if any(v != rt.NODATA for r in range(r0, r0 + 120)
                   for v in base_land.values[r * 4320 + c0:r * 4320 + c0 + 120]):
                found.add((lat, lon))
    return found


def check_spots(out):
    errors = []
    base, fine = rt.Terrain(out, detailed=False), rt.Terrain(out)
    for name, lat, lon, kind, want, tol, base_tol in SPOTS:
        got = []
        for label, t, limit in (("tiles", fine, tol), ("base", base, base_tol)):
            sea = t.is_ocean(lat, lon)
            value = t.depth(lat, lon) if sea else t.elevation(lat, lon)
            got.append(f"{label} {'sea, depth ' if sea else ''}{value:.0f}")
            if sea != (kind == SEA) or abs(value - want) > limit:
                errors.append(f"{name} ({lat}, {lon}): {got[-1]}, expected {kind} {want} ± {limit}")
            if sea and t.elevation(lat, lon) != 0:
                errors.append(f"{name}: elevation {t.elevation(lat, lon)} over the ocean, not 0")
        print(f"     {name:20} {', '.join(got)} (expected {want})")
    for name, lat, lon, want, tol in GEOID_SPOTS:
        g = base.geoid(lat, lon)
        print(f"     geoid, {name:17} {g:.1f} (expected {want})")
        if abs(g - want) > tol:
            errors.append(f"geoid, {name}: {g:.1f}, expected {want} ± {tol}")
    return errors


def check_prev(m, path):
    def files(x):
        return {(e["name"], e["sha256"]) for e in [x["base"]] + x["tiles"]}
    try:
        with open(path, encoding="utf-8") as f:
            prev = json.load(f)
        changed = {n for n, _ in files(prev) ^ files(m)}
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"previous manifest unreadable ({e!r}), not compared")
        return []
    print(f"     {len(changed)} files differ from the published release of {prev.get('generated')}")
    if changed and prev.get("generated") == m.get("generated"):
        return [f"{len(changed)} files differ from the published release but the data date is the "
                f"same ({m['generated']}): raise DATA_DATE in terrain.sh"]
    return []


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out")
    ap.add_argument("--prev", help="manifest.json of the published release")
    ap.add_argument("--max-base", type=int, default=4_500_000)
    ap.add_argument("--min-tiles", type=int, default=375)
    ap.add_argument("--max-tiles", type=int, default=387)
    ap.add_argument("--min-total", type=int, default=42_000_000)
    ap.add_argument("--max-total", type=int, default=46_000_000)
    a = ap.parse_args()
    try:
        with open(os.path.join(a.out, "manifest.json"), encoding="utf-8") as f:
            m = json.load(f)
        errors = check_manifest(m)
        created = int(m["generated"].replace("-", ""))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        print(f"ERROR: manifest.json: {e!r}", file=sys.stderr)
        return 1
    if errors:                              # the checks below rely on the manifest
        return report(errors)
    tiles, base = m["tiles"], m["base"]

    listed = {BASE} | {e["name"] for e in tiles}
    extra = sorted(n for n in os.listdir(a.out) if n.endswith(".bin.gz") and n not in listed)
    if extra:
        errors.append(f"files not in the manifest: {extra[:5]} ({len(extra)})")

    # ---- every file, with the reference reader ------------------------------------------------
    raw, e = read_file(os.path.join(a.out, BASE), base)
    errors += e
    land = None
    if raw is not None:
        sections, e = parse(raw, BASE,
                            {"kind": rt.KIND_BASE, "created": created, "lat": -90, "lon": -180},
                            {rt.LAND: (2160, 4320, -323850, -647850, 300, 100, True),
                             rt.DEPTH: (1080, 2160, -323700, -647700, 600, 10000, True),
                             rt.GEOID: (181, 360, -324000, -648000, 3600, 10, False)})
        errors += e
        land = sections and sections[rt.LAND]
    with mp.Pool() as pool:
        for e in pool.imap(check_tile, [(a.out, t, created) for t in tiles], 4):
            errors += e
    readable = not errors
    if readable:
        print(f"ok   {len(tiles) + 1} files: size, sha256, gzip, reference reader")
    if land:
        want, got = land_squares(land), {(t["lat"], t["lon"]) for t in tiles}
        if want != got:
            errors.append("tiles do not match the land in the base file: missing "
                          f"{[rt.tile_name(*c) for c in sorted(want - got)]}, without land "
                          f"{[rt.tile_name(*c) for c in sorted(got - want)]}")

    # ---- sizes --------------------------------------------------------------------------------
    if base["bytes"] > a.max_base:
        errors.append(f"{BASE}: {base['bytes']} bytes, over the budget of {a.max_base}")
    if not a.min_tiles <= len(tiles) <= a.max_tiles:
        errors.append(f"{len(tiles)} tiles, expected {a.min_tiles}..{a.max_tiles}")
    if not a.min_total <= m["tileBytes"] <= a.max_total:
        errors.append(f"tiles {m['tileBytes']} bytes, expected {a.min_total}..{a.max_total}")
    print(f"     base {base['bytes']} bytes (budget {a.max_base}), {len(tiles)} tiles, "
          f"{m['tileBytes']} bytes")

    if readable:                            # broken files: the spots would only repeat it
        errors += check_spots(a.out)
    if a.prev:
        errors += check_prev(m, a.prev)
    return report(errors)


def report(errors):
    sys.stdout.flush()
    if errors:
        print(f"ERROR: {len(errors)} check(s) failed, not publishing:", file=sys.stderr)
        for e in errors[:50]:
            print("  - " + e, file=sys.stderr)
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
