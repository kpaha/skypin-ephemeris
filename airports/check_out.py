#!/usr/bin/env python3
"""Release gate for a convert.py output folder: exit 0 only if it is safe to publish.

    python3 -I check_out.py OUT [--airports airports.csv] [--prev PREV_OUT]
                            [--max-airports-changed 0.01] [--max-map-changed 0.02]

Checks (every failure is listed, exit 1 if any):
  - manifest.json has the current format and all fields; both files are there with the listed size and
    sha256 and unpack to what it says; sizes are within the budget;
  - the reference reader (read_zones) accepts both files;
  - every airport of airports.csv has a zone, and there are no others;
  - every id is well formed and known to this machine's tz database (an older one than the release's
    would hide a mistake), and a zone that older phones may not know has a substitute they do know;
  - known airports (AIRPORTS), also on both sides of zone borders, and known points of the map (POINTS);
  - no airport's standard time is further than MAX_SOLAR_H hours from the Sun's (the poles apart);
  - the map agrees with the airport table for all but MAX_DISAGREE of the airports;
  - with --prev, the folder with the published files: at most --max-airports-changed of the airports
    in both have another zone, at most --max-map-changed of the map (by area, inside zones) is
    different. A larger change needs a look and a manual run with higher limits.
Python 3 standard library only.
"""
import argparse
import datetime
import gzip
import hashlib
import json
import math
import os
import re
import sys
import zoneinfo

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import convert  # noqa: E402
import fallback  # noqa: E402
import read_zones  # noqa: E402
import zones as Z  # noqa: E402

ID = re.compile(r"^[A-Za-z]+(/[A-Za-z0-9_+-]+){0,2}$")
MAX_BYTES = {convert.AIRPORT_FILE: 60_000, convert.MAP_FILE: 300_000}
MIN_AIRPORTS = 5000
MIN_ZONES = 400
MAX_SOLAR_H = 3.5
MAX_DISAGREE = 0.005
AIRPORTS = {
    "KJFK": "America/New_York", "EGLL": "Europe/London", "EDDF": "Europe/Berlin", "RJAA": "Asia/Tokyo",
    "VIDP": "Asia/Kolkata", "VNKT": "Asia/Kathmandu", "YSSY": "Australia/Sydney", "YPAD": "Australia/Adelaide",
    "SCEL": "America/Santiago", "PHNL": "Pacific/Honolulu", "KPHX": "America/Phoenix", "EHAM": "Europe/Amsterdam",
    "RPLL": "Asia/Manila", "LTFM": "Europe/Istanbul", "EHEH": "Europe/Amsterdam",
    # Built on the sea.
    "RJBB": "Asia/Tokyo", "VHHH": "Asia/Hong_Kong", "RKSI": "Asia/Seoul", "LFMN": "Europe/Paris", "VRMM": "Indian/Maldives",
    # Pairs across a border.
    "KELP": "America/Denver", "MMCS": "America/Ciudad_Juarez", "KSAN": "America/Los_Angeles", "MMTJ": "America/Tijuana",
    "YBCG": "Australia/Brisbane", "YBNA": "Australia/Sydney", "LEVX": "Europe/Madrid", "LPPR": "Europe/Lisbon",
    "LFSB": "Europe/Paris", "LSZH": "Europe/Zurich", "SBFI": "America/Sao_Paulo", "SARI": "America/Argentina/Cordoba",
    "KLAS": "America/Los_Angeles", "KIFP": "America/Phoenix",
}
POINTS = [      # latitude, longitude, zone; None: at sea outside every zone
    (48.8566, 2.3522, "Europe/Paris"), (41.9029, 12.4534, "Europe/Vatican"), (43.7384, 7.4246, "Europe/Monaco"),
    (43.9424, 12.4578, "Europe/San_Marino"), (47.166, 9.555, "Europe/Vaduz"), (-0.53, 166.93, "Pacific/Nauru"),
    (-24.38, -128.32, "Pacific/Pitcairn"), (-54.42, 3.36, None), (50.0, -30.0, None), (0.0, 0.0, None),
    (-90.0, 0.0, "Antarctica/McMurdo"), (90.0, 0.0, None), (-16.8, -179.97, "Pacific/Fiji"), (-16.8, 179.97, "Pacific/Fiji"),
]


def map_difference(a, b):
    """Share of the area inside a zone in either map where the two name different zones; None: other grids."""
    if a.n != b.n:
        return None
    inside = different = 0.0
    name_a = [None] + [z[0] for z in a.zones]
    name_b = [None] + [z[0] for z in b.zones]
    for r in range(a.height):
        w = math.cos(math.radians((r + 0.5) / a.n - 90))
        i = j = at = 0
        while at < a.width:
            end = min(a.ends[r][i], b.ends[r][j])
            x, y = name_a[a.values[r][i]], name_b[b.values[r][j]]
            if x or y:
                inside += (end - at) * w
                if x != y:
                    different += (end - at) * w
            at = end
            i += a.ends[r][i] == end
            j += b.ends[r][j] == end
    return different / inside


def load(out):
    return (read_zones.read_airports(os.path.join(out, convert.AIRPORT_FILE)),
            read_zones.ZoneMap.open(os.path.join(out, convert.MAP_FILE)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--airports", default=convert.default_airports())
    ap.add_argument("--prev")
    ap.add_argument("--max-airports-changed", type=float, default=0.01)
    ap.add_argument("--max-map-changed", type=float, default=0.02)
    a = ap.parse_args()
    errors = []

    def fail(msg):
        errors.append(msg)
        print("FAIL", msg, flush=True)

    # ---- manifest and files --------------------------------------------------------------------
    try:
        with open(os.path.join(a.out, "manifest.json"), encoding="utf-8") as f:
            m = json.load(f)
        if m["format"] != convert.FORMAT or m["licence"] != convert.LICENCE or m["attribution"] != convert.ATTRIBUTION:
            fail("manifest: format, licence or attribution")
        if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\dZ", m["generated"]) or not m["source"]["release"]:
            fail("manifest: generated or source")
        if [(e["name"], e["kind"]) for e in m["files"]] != [(convert.AIRPORT_FILE, "airports"), (convert.MAP_FILE, "map")]:
            fail("manifest: files")
        for e in m["files"]:
            with open(os.path.join(a.out, os.path.basename(e["name"])), "rb") as f:
                data = f.read()
            raw = gzip.decompress(data) if e["kind"] == "map" else data
            if (len(data), hashlib.sha256(data).hexdigest()) != (e["bytes"], e["sha256"]):
                fail(f"{e['name']}: size or sha256 does not match the manifest")
            if (len(raw), hashlib.sha256(raw).hexdigest()) != (e["rawBytes"], e["rawSha256"]):
                fail(f"{e['name']}: unpacked size or sha256 does not match the manifest")
            if len(data) > MAX_BYTES[e["name"]]:
                fail(f"{e['name']}: {len(data)} bytes, budget {MAX_BYTES[e['name']]}")
        table, zmap = load(a.out)
    except (OSError, ValueError, KeyError, EOFError) as e:
        fail(f"unreadable: {type(e).__name__}: {e}")
        return report(errors)

    # ---- airports and ids ----------------------------------------------------------------------
    airports = {i: (y / Z.U, x / Z.U) for i, x, y, _ in convert.read_airports(a.airports)}
    missing, extra = sorted(set(airports) - set(table)), sorted(set(table) - set(airports))
    if missing or extra:
        fail(f"airports without a zone: {missing[:20]}, not in airports.csv: {extra[:20]}")
    if len(table) < MIN_AIRPORTS or len(table) != m["airports"] or len({z for z, _ in table.values()}) != m["zones"]:
        fail(f"{len(table)} airports, {len({z for z, _ in table.values()})} zones; manifest {m['airports']}, {m['zones']}")
    if len(zmap.zones) < MIN_ZONES or len(zmap.zones) != m["mapZones"] or zmap.n != convert.CELLS:
        fail(f"map: {len(zmap.zones)} zones (manifest {m['mapZones']}), {zmap.n} cells per degree")
    old = fallback.established()
    known = zoneinfo.available_timezones()
    pairs = dict(zmap.zones)
    for ident, (z, s) in table.items():
        if pairs.setdefault(z, s) != s:
            fail(f"{z}: another substitute in the map")
    for z, s in sorted(pairs.items()):
        if not ID.match(z) or z not in known:
            fail(f"{z}: not an id this machine's tz database knows")
        elif z in old:
            if s:
                fail(f"{z}: needs no substitute, has {s}")
        elif not s:
            fail(f"{z}: new to older phones and without a substitute")
        elif s not in old and fallback.RENAMED.get(z) != s:
            fail(f"{z}: substitute {s} is itself new")
        else:
            print(f"ok   {z}: older phones use {s}")

    # ---- known places ----------------------------------------------------------------------------
    for ident, z in AIRPORTS.items():
        if table.get(ident, ("nothing",))[0] != z:
            fail(f"{ident}: {table.get(ident)}, expected {z}")
    for lat, lon, z in POINTS:
        got = zmap.at(lat, lon) if zmap.number(lat, lon) else None
        if got != z:
            fail(f"map at {lat}, {lon}: {got}, expected {z}")
    january = datetime.datetime(int(m["generated"][:4]), 1, 15, 12, tzinfo=datetime.timezone.utc)
    solar = []
    for ident in set(table) & set(airports):
        z = table[ident][0]
        if z in known and abs(airports[ident][0]) < 80:     # the South Pole has the time of New Zealand
            tz = zoneinfo.ZoneInfo(z)
            h = min((january.astimezone(tz).utcoffset(), (january + datetime.timedelta(181)).astimezone(tz).utcoffset())).total_seconds() / 3600
            solar.append((abs((h - airports[ident][1] / 15 + 12) % 24 - 12), ident, z))
    solar.sort(reverse=True)
    for h, ident, z in solar:
        if h > MAX_SOLAR_H:
            fail(f"{ident}: the clocks of {z} are {h:.1f} h from the Sun")
    if solar:
        print("ok   furthest from the Sun: " + ", ".join(f"{i} {z} {h:.1f} h" for h, i, z in solar[:3]))
    differ = [i for i in table if i in airports and zmap.at(*airports[i]) != table[i][0]]
    if len(differ) > MAX_DISAGREE * len(table):
        fail(f"map and airport table differ at {len(differ)} airports")
    print(f"ok   {len(table)} airports in {m['zones']} zones, {len(differ)} differ in the map ({', '.join(sorted(differ)[:10])}); map: {len(zmap.zones)} zones")

    # ---- the published release -------------------------------------------------------------------
    if a.prev:
        try:
            table0, map0 = load(a.prev)
        except (OSError, ValueError, EOFError) as e:
            fail(f"the published files cannot be read ({type(e).__name__}: {e}): a release of another format needs --prev left out")
            return report(errors)
        both = set(table) & set(table0)
        moved = sorted(i for i in both if table[i][0] != table0[i][0])
        for i in moved[:100]:
            print(f"     {i}: {table0[i][0]} -> {table[i][0]}")
        share = len(moved) / max(len(both), 1)
        print(f"     {len(moved)} of {len(both)} airports changed ({share:.2%}), {len(set(table) - both)} new, {len(set(table0) - both)} gone")
        if share > a.max_airports_changed:
            fail(f"{share:.2%} of the airports changed their zone, limit {a.max_airports_changed:.2%}")
        share = map_difference(map0, zmap)
        if share is None:
            fail("the published map has another cell size")
        else:
            print(f"     {share:.3%} of the map changed")
            if share > a.max_map_changed:
                fail(f"{share:.2%} of the map changed, limit {a.max_map_changed:.2%}")
    return report(errors)


def report(errors):
    sys.stdout.flush()
    if errors:
        print(f"ERROR: {len(errors)} check(s) failed, not publishing", file=sys.stderr)
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
