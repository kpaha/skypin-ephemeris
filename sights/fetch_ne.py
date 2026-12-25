#!/usr/bin/env python3
"""Download pinned Natural Earth layers (public domain) into raw/naturalearth/<version>/.

    python3 -I fetch_ne.py [--version 5.1.2] [--force] [--only NAME ...]

Source: the official Natural Earth CDN, versioned path
https://naciscdn.org/naturalearth/<version>/<scale>/<category>/<layer>.zip
(the same files as the nvkelso/natural-earth-vector release tag v<version>).
Archives are stored as downloaded (not unpacked). Each file goes into raw/MANIFEST.json with its
URL, size and sha256; layers that do not exist in this version are listed under "missing".
Already downloaded archives are skipped unless --force.
"""
import argparse
import json
import os
import sys
import time

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import RAW, HttpError, http_retry, log, update_manifest, load_manifest, MANIFEST  # noqa: E402

DEFAULT_VERSION = "5.1.2"   # latest release (2022-05-13) as of 2026-12; pin, change deliberately
CDN = "https://naciscdn.org/naturalearth"

# (scale, category, layer) — layer names without the ne_<scale>_ prefix.
LAYERS = [
    ("10m", "cultural", "admin_0_countries"),
    ("10m", "cultural", "admin_0_map_units"),
    ("10m", "cultural", "admin_0_boundary_lines_land"),
    ("10m", "cultural", "admin_1_states_provinces"),
    ("10m", "cultural", "populated_places"),
    ("50m", "cultural", "admin_0_countries"),
    ("50m", "cultural", "admin_0_boundary_lines_land"),
    ("50m", "cultural", "admin_1_states_provinces"),
    ("10m", "physical", "geography_marine_polys"),
    ("10m", "physical", "geography_regions_polys"),
    ("10m", "physical", "geography_regions_points"),
    ("10m", "physical", "geography_regions_elevation_points"),
    ("10m", "physical", "lakes"),
    ("10m", "physical", "lakes_historic"),
    ("10m", "physical", "lakes_pluvial"),
    ("10m", "physical", "lakes_europe"),
    ("10m", "physical", "lakes_north_america"),
    ("10m", "physical", "lakes_australia"),
    ("10m", "physical", "rivers_lake_centerlines"),
    ("10m", "physical", "rivers_lake_centerlines_scale_rank"),
    ("10m", "physical", "rivers_europe"),
    ("10m", "physical", "rivers_north_america"),
    ("10m", "physical", "rivers_australia"),
    ("10m", "physical", "glaciated_areas"),
    ("10m", "physical", "playas"),
    ("10m", "physical", "reefs"),
    ("10m", "physical", "minor_islands"),
    ("10m", "physical", "land"),
    ("10m", "physical", "antarctic_ice_shelves_polys"),
    ("10m", "physical", "antarctic_ice_shelves_lines"),
    ("50m", "physical", "geography_marine_polys"),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", default=DEFAULT_VERSION)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--only", nargs="*", help="layer file names, e.g. ne_10m_lakes")
    args = ap.parse_args()

    out = os.path.join(RAW, "naturalearth", args.version)
    os.makedirs(out, exist_ok=True)
    missing, got, skipped = [], 0, 0
    t0 = time.time()
    for scale, cat, layer in LAYERS:
        name = f"ne_{scale}_{layer}"
        if args.only and name not in args.only:
            continue
        path = os.path.join(out, name + ".zip")
        url = f"{CDN}/{args.version}/{scale}/{cat}/{name}.zip"
        if os.path.exists(path) and not args.force:
            skipped += 1
            continue
        try:
            body, _ = http_retry(url, timeout=600, no_retry=lambda e: e.code in (403, 404))
        except HttpError as e:
            if e.code in (403, 404):     # S3 answers 403 for a missing key
                log(f"missing in {args.version}: {name} (HTTP {e.code})")
                missing.append(name)
                continue
            raise
        if body[:2] != b"PK":
            raise SystemExit(f"ERROR: {url} is not a zip archive")
        tmp = path + ".part"
        with open(tmp, "wb") as f:
            f.write(body)
        os.replace(tmp, path)
        e = update_manifest(path, source="naturalearth", version=args.version, url=url,
                            fetched=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                            licence="public domain")
        log(f"{name}: {e['bytes']} bytes sha256 {e['sha256'][:12]}")
        got += 1
        time.sleep(1)
    m = load_manifest()
    m.setdefault("naturalearth", {})[args.version] = {"missing": sorted(set(
        m.get("naturalearth", {}).get(args.version, {}).get("missing", []) + missing))}
    with open(MANIFEST, "w") as f:
        json.dump(m, f, indent=1, ensure_ascii=False, sort_keys=True)
    log(f"done: {got} downloaded, {skipped} already present, {len(missing)} missing "
        f"({', '.join(missing) or '-'}) in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
