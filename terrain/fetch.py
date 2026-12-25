#!/usr/bin/env python3
"""Download the sources (all public domain): NOAA ETOPO 2022 60″ grids into raw/etopo2022/60s/,
Natural Earth 5.1.2 land and lakes into raw/naturalearth/5.1.2/.

    python3 -I fetch.py [--list | --check] [--force] [--only surface|geoid|land|lakes|bed ...]

Source: NOAA NCEI, the official ETOPO 2022 v1 download tree
https://www.ngdc.noaa.gov/mgg/global/relief/ETOPO2022/data/60s/<folder>/<file>.tif
(one global GeoTIFF per product, 21600 × 10800 cells, cell-centred, deflate-compressed tiles).

Products:
- surface — top of the surface: land and ice-sheet top (Greenland, Antarctica), sea floor in the
  oceans. This is what a plane flies over; the converter reads only this and the geoid.
- geoid   — EGM2008 geoid height above the WGS 84 ellipsoid on the same grid (ETOPO's own geoid
  product; ETOPO heights are relative to this geoid).
- land, lakes — Natural Earth 10m polygons, https://naciscdn.org/naturalearth/5.1.2/ (the same
  files as ../sights-mirror uses): tell ocean from land below sea level and find the lakes.
- bed     — bedrock under the ice (not used; only with --only bed).

Before downloading, every file is HEAD-requested and its exact size printed. A single file larger
than MAX_BYTES (2 GB) stops the script. Downloads resume (HTTP Range) from a `.part` file; the
finished file is checked against Content-Length and recorded with its sha256 in raw/MANIFEST.json.
Already downloaded files are skipped unless --force. `--list` only prints names and sizes.
`--check` works offline: exit 0 if the files are there with the sha256 pinned below. A download
with another sha256 is an error.

Python 3 standard library only. The User-Agent is deliberately generic.
"""
import argparse
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request

USER_AGENT = "terrain-data-prototype/0.1 (offline research script)"
HERE = os.path.dirname(os.path.abspath(__file__))
RAW = os.environ.get("TERRAIN_RAW") or os.path.join(HERE, "raw")
MANIFEST = os.path.join(RAW, "MANIFEST.json")
ETOPO_URL = "https://www.ngdc.noaa.gov/mgg/global/relief/ETOPO2022/data/60s"
NE_URL = "https://naciscdn.org/naturalearth/5.1.2/10m/physical"
MAX_BYTES = 2 * 1024 ** 3

# product: (URL, folder under raw/)
PRODUCTS = {
    "surface": (ETOPO_URL + "/60s_surface_elev_gtif/ETOPO_2022_v1_60s_N90W180_surface.tif", "etopo2022/60s"),
    "geoid": (ETOPO_URL + "/60s_geoid_gtif/ETOPO_2022_v1_60s_N90W180_geoid.tif", "etopo2022/60s"),
    "land": (NE_URL + "/ne_10m_land.zip", "naturalearth/5.1.2"),
    "lakes": (NE_URL + "/ne_10m_lakes.zip", "naturalearth/5.1.2"),
    "bed": (ETOPO_URL + "/60s_bed_elev_gtif/ETOPO_2022_v1_60s_N90W180_bed.tif", "etopo2022/60s"),
}
DEFAULT = ["surface", "geoid", "land", "lakes"]
# The sources are fixed releases; other content means a broken download or a changed source.
SHA256 = {
    "surface": "9d27d4b8ea8e76977e2988bca667d7c8fa68b927355feffcddd6b4875a7fd08e",
    "geoid": "7e93f8f14a0030207228af68be37b27d7f8cdfb5ab71fe1393e121fc45adfa3f",
    "land": "e547d749445eaa0964aba76738090ec88f5e63c4585122170f98c67a7ea922dc",
    "lakes": "0803a06f9c3cb4671d89b68c48b142aad9366ba40f665245e12a913fbc61722a",
}


def log(*args):
    print(time.strftime("%H:%M:%S"), *args, file=sys.stderr, flush=True)


def local_path(product):
    url, folder = PRODUCTS[product]
    return os.path.join(RAW, folder, os.path.basename(url))


def head(url):
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=60) as r:
        return int(r.headers["Content-Length"]), r.headers.get("Last-Modified")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verified(product):
    """The file is there and is the pinned one (products without a pinned sha256: just there)."""
    path = local_path(product)
    return os.path.exists(path) and SHA256.get(product) in (None, sha256_file(path))


def download(url, dest, size, tries=8):
    part = dest + ".part"
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    delay = 10
    for attempt in range(1, tries + 1):
        have = os.path.getsize(part) if os.path.exists(part) else 0
        if have > size:
            os.remove(part)
            have = 0
        if have == size:
            break
        headers = {"User-Agent": USER_AGENT}
        if have:
            headers["Range"] = f"bytes={have}-"
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=120) as r:
                if have and r.status != 206:
                    log("server ignored Range, restarting")
                    have = 0
                t0, last, done = time.time(), time.time(), have
                with open(part, "ab" if have else "wb") as f:
                    for chunk in iter(lambda: r.read(1 << 20), b""):
                        f.write(chunk)
                        done += len(chunk)
                        if time.time() - last > 15:
                            rate = (done - have) / (time.time() - t0) / 1e6
                            log(f"  {done / 1e6:.0f}/{size / 1e6:.0f} MB, {rate:.1f} MB/s")
                            last = time.time()
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            if attempt == tries:
                raise
            log(f"network error {e!r}, retry {attempt}/{tries - 1} in {delay}s")
            time.sleep(delay)
            delay = min(delay * 2, 300)
    got = os.path.getsize(part)
    if got != size:
        raise SystemExit(f"{dest}: got {got} bytes, expected {size}")
    os.replace(part, dest)


def in_manifest(path):
    if not os.path.exists(MANIFEST):
        return False
    with open(MANIFEST) as f:
        return os.path.relpath(path, RAW) in json.load(f)["files"]


def update_manifest(path, **fields):
    m = {"files": {}}
    if os.path.exists(MANIFEST):
        with open(MANIFEST) as f:
            m = json.load(f)
    rel = os.path.relpath(path, RAW)
    entry = {"file": rel, "bytes": os.path.getsize(path), "sha256": sha256_file(path)}
    entry.update(fields)
    m["files"][rel] = entry
    tmp = MANIFEST + ".tmp"
    with open(tmp, "w") as f:
        json.dump(m, f, indent=1, sort_keys=True)
    os.replace(tmp, MANIFEST)
    return entry


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", nargs="*", choices=sorted(PRODUCTS), help="products (default: all but bed)")
    ap.add_argument("--list", action="store_true", help="print names and sizes, download nothing")
    ap.add_argument("--force", action="store_true", help="download again even if present")
    ap.add_argument("--check", action="store_true", help="only check the files on disk, no network")
    a = ap.parse_args()
    products = a.only or DEFAULT
    if a.check:
        bad = [p for p in products if not verified(p)]
        log("sources missing or changed: " + ", ".join(bad) if bad else "sources complete, sha256 ok")
        raise SystemExit(1 if bad else 0)

    plan = []
    for p in products:
        url = PRODUCTS[p][0]
        size, modified = head(url)
        log(f"{p}: {url}  {size} bytes ({size / 2 ** 20:.1f} MiB), Last-Modified {modified}")
        if size > MAX_BYTES:
            raise SystemExit(f"{p}: {size} bytes is over the 2 GB limit, stopping")
        plan.append((p, url, size, modified))
    if a.list:
        return

    for p, url, size, modified in plan:
        dest = local_path(p)
        if os.path.exists(dest) and os.path.getsize(dest) == size and not a.force:
            log(f"{p}: already downloaded, {dest}")
            if not in_manifest(dest):
                update_manifest(dest, url=url, product=p, last_modified=modified)
            continue
        t0 = time.time()
        download(url, dest, size)
        entry = update_manifest(dest, url=url, product=p, last_modified=modified,
                                downloaded=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                                seconds=round(time.time() - t0, 1))
        log(f"{p}: done in {time.time() - t0:.0f}s, sha256 {entry['sha256']}")
    bad = [p for p in products if not verified(p)]
    if bad:
        raise SystemExit(f"sha256 differs from the pinned one: {', '.join(bad)}")


if __name__ == "__main__":
    main()
