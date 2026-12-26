#!/usr/bin/env python3
"""Golden test data for the Kotlin (and later Swift) sights core, from the Python reference.

    python3 -I backend/sights-mirror/make_golden.py [OUT_DIR]

Builds a small synthetic world around (46, 8) — a country with a hole, a region, a sea with an
island and a bay, a polygon-only plain, cities, a lake, a river, a summit, a volcano, an unnamed
glacier, a waterfall, a dam, a UNESCO site, an object of an unknown type code and a few objects
at the antimeridian — writes it with convert.py's writer (sights-base.bin.gz, names-en.bin.gz,
names-ru.bin.gz) and runs read_sights.py / simulate.py over a set of queries. Expected outputs go
to golden.json next to the files. The outlines (sights-shapes.bin.gz: a hole, a line in two parts,
a ring joined across the antimeridian, objects without a shape) have their own golden-shapes.json.

Default OUT_DIR: android/core/sights/src/test/resources/golden. The files are deterministic
(gzip mtime 0), so re-running without changes gives identical bytes. Python 3 stdlib only.
"""
import calendar
import datetime
import json
import math
import os
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import convert  # noqa: E402
import geo  # noqa: E402
import read_sights as rs  # noqa: E402
import shapes  # noqa: E402
import simulate  # noqa: E402

DEFAULT_OUT = os.path.join(HERE, "..", "..", "android", "core", "sights", "src", "test",
                           "resources", "golden")
C = (46.0, 8.0)          # centre of the synthetic world
CREATED = 20261225


def rect(lat0, lon0, lat1, lon1):
    """Clockwise rectangle ring [(lon, lat)] (shapefile outer-ring orientation), closed."""
    return [(lon0, lat0), (lon0, lat1), (lon1, lat1), (lon1, lat0), (lon0, lat0)]


def square_at(lat, lon, side_km):
    """Clockwise square ring with its south-west corner at (lat, lon)."""
    dlat = side_km / geo.KM_PER_DEG
    dlon = side_km / (geo.KM_PER_DEG * math.cos(math.radians(lat + dlat / 2)))
    return rect(lat, lon, lat + dlat, lon + dlon)


def dest(bearing, km, origin=C):
    return geo.destination(origin[0], origin[1], bearing, km)


def single(key, lat, lon, radius_km, sitelinks, flags=0, value=None, value2=None, qid=None):
    o = convert.Obj(key, "golden")
    o.flags |= flags
    o.radius_km = radius_km
    o.sitelinks = sitelinks
    o.value, o.value2, o.qid = value, value2, qid
    o.points = [(lat, lon, convert.K_SINGLE | convert.K_ANCHOR)]
    return o


def area(key, rings, sitelinks, qid=None):
    o = convert.Obj(key, "golden")
    o.sitelinks = sitelinks
    o.qid = qid
    a = geo.polygon_area_km2(rings)
    convert.sample_area(o, rings, a, sum(geo.path_length_km(r) for r in rings))
    o.value = a
    o.extra["rings"] = rings
    return o


def polygon_only(key, rings, sitelinks=0, qid=None):
    o = convert.Obj(key, "golden")
    o.flags |= convert.F_POLYGON
    o.rings = rings
    o.sitelinks = sitelinks
    o.qid = qid
    return o


def world():
    """[(object, en label, en description, ru label, ru description)]"""
    W = []

    def add(o, en, en_d="", ru="", ru_d=""):
        W.append((o, en, en_d, ru, ru_d))
        return o

    hole = list(reversed(rect(47.0, 5.0, 47.3, 5.4)))
    add(polygon_only("country", [rect(44.0, 4.0, 48.5, 12.0), hole], 300, "Q1001"),
        "Landia", "a synthetic country", "Ландия", "синтетическая страна")
    add(polygon_only("region", [rect(46.6, 4.0, 48.5, 12.0)], 40, "Q1002"),
        "Northshire", "", "Нортшир")
    add(area("sea", [rect(42.0, 4.0, 44.0, 12.0)], 120, "Q1003"),
        "Synthetic Sea", "an inland sea", "Синтетическое море")
    add(area("bay", [square_at(43.6, 9.6, 40.0)], 25, "Q1004"), "Bay of Golden", "", "")
    add(area("island", [square_at(42.8, 7.5, 50.0)], 45, "Q1005"),
        "Isla Prueba", "an island", "Исла-Пруэба", "")
    plain = convert.Obj("plain", "golden")
    plain.sitelinks = 35
    pr = [rect(46.8, 8.5, 49.0, 12.5)]
    convert.sample_area(plain, pr, geo.polygon_area_km2(pr), geo.path_length_km(pr[0]))
    add(plain, "Great Plain", "", "Великая равнина")
    la, lo = dest(270, 70)
    add(area("lake", [square_at(la - 0.13, lo - 0.2, 30.0)], 60, "Q1007"),
        "Lake Mirror", "a lake", "Зеркальное озеро", "озеро")
    river = convert.Obj("river", "golden")
    river.sitelinks = 90
    path = [(6.0, 45.0), (6.8, 45.6), (7.6, 45.9), (8.4, 46.4), (9.0, 47.0), (9.5, 47.6)]
    length = geo.path_length_km(path)
    convert.sample_line(river, [path], length)
    river.value = length
    river.extra["parts"] = [path, [(9.7, 47.8), (10.2, 48.1), (10.4, 48.6)]]
    river.qid = "Q1008"
    add(river, "Goldriver", "a river", "Золотая", "")
    la, lo = dest(90, 40)
    big = add(single("city", la, lo, convert.city_radius_km(1.5e6), 150,
                     convert.F_NIGHT | convert.F_CAPITAL, 1.5e6, 600, "Q1009"),
              "Bigtown", "capital of Landia", "Бигтаун", "столица Ландии")
    la, lo = dest(270, 130)
    add(single("city", la, lo, convert.city_radius_km(60_000), 20, convert.F_NIGHT, 60_000, None,
               "Q1010"), "Smallville", "", "Смолвиль")
    la, lo = dest(0, 260)
    add(single("city", la, lo, convert.city_radius_km(400_000), 60, convert.F_NIGHT, 400_000),
        "Farcity", "", "")
    la, lo = dest(90, 300)
    add(single("city", la, lo, convert.city_radius_km(250_000), 45, convert.F_NIGHT, 250_000),
        "Eastburg", "", "Истбург")
    la, lo = dest(45, 90)
    add(single("mountain", la, lo, 3.0, 80, convert.F_UPRIGHT, 4200, 1500, "Q1013"),
        "Mount Synth", "highest peak", "Синт", "")
    la, lo = dest(200, 140)
    add(single("volcano", la, lo, 2.5, 40, convert.F_UPRIGHT, 3000, 1800, "Q1014"),
        "Ignis", "", "Игнис", "вулкан")
    la, lo = dest(45, 105)
    g = area("glacier", [square_at(la, lo, 20.0)], 0, "Q1015")
    g.extra["unnamed"] = True
    g.extra["qid_approx"] = True
    add(g, "", "", "", "")
    la, lo = dest(100, 25)
    add(single("waterfall", la, lo, 0.4, 30, convert.F_UPRIGHT, 120, 900), "Silver Falls", "",
        "Серебряный водопад")
    la, lo = dest(160, 60)
    add(single("dam", la, lo, 1.0, 35, convert.F_UPRIGHT, 200, 1.2), "Great Dam", "", "")
    la, lo = dest(300, 45)
    add(single("heritage", la, lo, 1.5, 70, convert.F_UNESCO, 12), "Old Abbey", "a UNESCO site",
        "Старое аббатство", "")
    la, lo = dest(80, 30)
    unk = single("city", la, lo, 5.0, 200, 0, 1e6)
    unk.code = 99                       # a type code from a future version: readers skip it
    add(unk, "Future Thing", "", "")
    add(single("city", 65.0, -179.8, 5.0, 25, convert.F_NIGHT, 100_000), "Datelinia", "", "")
    peak = add(single("mountain", 65.2, 179.6, 2.0, 30, convert.F_UPRIGHT, 2000), "Peak 180", "", "")
    peak.extra["shape"] = [rect(65.0, 179.4, 65.4, 180.0), rect(65.0, -180.0, 65.4, -179.7)]
    # a second, tiny city right next to Bigtown (two single points in one cell)
    la, lo = dest(95, 10, (big.points[0][0], big.points[0][1]))
    add(single("city", la, lo, 1.2, 5, convert.F_NIGHT, 20_000), "Suburbia", "", "Субурбия")
    return W


def utc_ms(t):
    return calendar.timegm(t.timetuple()) * 1000 + t.microsecond // 1000


def vis_json(v):
    return {"obj": v["obj"], "side": v["side"], "score": v["score"], "angular_deg": v["angular_deg"],
            "dist_km": v["dist_km"], "clock": v["clock"], "rel": v["rel"], "points": v["points"],
            "night": v["night"]}


def route_plan(s, a, b, dep, every_tick=None):
    """simulate.run without the text: per-side top-5 score sums and per-object totals."""
    total, skip, ticks = simulate.route_ticks(a, b, dep)
    tracker = rs.UnderTracker(s)
    side_sum = {"left": 0.0, "right": 0.0}
    per_obj = {"left": {}, "right": {}}
    rng = min(rs.horizon_km(simulate.ALT_M), rs.HAZE_KM)
    tick_out = []
    for k, (dist, lat, lon, track, t) in enumerate(ticks):
        pts = s.candidates(lat, lon, rng + 30)
        under = tracker.update(lat, lon, s.under(lat, lon))
        vis = rs.visible_now(s, lat, lon, simulate.ALT_M, track, t, "any", points=pts,
                             under={i for i, _ in under})
        top = rs.top_per_side(vis)
        for sd in ("left", "right"):
            for v in top[sd]:
                side_sum[sd] += v["score"]
                po = per_obj[sd].setdefault(v["obj"], [0.0, 0, None])
                po[0] += v["score"]
                po[1] += 1
                po[2] = po[2] or (t - dep)
        if every_tick and k % every_tick == 0:
            tick_out.append({"k": k, "lat": lat, "lon": lon, "track": track,
                             "under": [i for i, _ in under],
                             "left": [v["obj"] for v in top["left"]],
                             "right": [v["obj"] for v in top["right"]]})
    res = {"total_km": total, "skip_km": skip, "ticks": len(ticks),
           "left_score": side_sum["left"], "right_score": side_sum["right"], "tick_samples": tick_out}
    for sd in ("left", "right"):
        res[sd] = [{"obj": i, "score": v[0], "ticks": v[1], "first_min": v[2].total_seconds() / 60}
                   for i, v in sorted(per_obj[sd].items(), key=lambda x: -x[1][0])]
    return res


def main():
    out = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_OUT)
    os.makedirs(out, exist_ok=True)
    W = world()
    objs = [w[0] for w in W]
    base, info = convert.base_bytes(objs, CREATED)
    convert.write_gz(os.path.join(out, "sights-base.bin.gz"), base)
    en = [(w[1], w[2]) for w in W]
    ru = [(w[3], w[4]) for w in W]
    convert.write_gz(os.path.join(out, "names-en.bin.gz"), convert.names_bytes("en", en))
    convert.write_gz(os.path.join(out, "names-ru.bin.gz"), convert.names_bytes("ru", ru, en))
    s = rs.Sights(out, langs=("ru",))

    g = {"generated_by": "backend/sights-mirror/make_golden.py",
         "info": info, "created": s.created,
         "objects": [], "names": [], "candidates": [], "under": [], "cases": [], "tracker": [],
         "routes": [], "sun": []}
    for i in range(s.n_objects):
        o = s.obj(i)
        g["objects"].append({k: o[k] for k in ("index", "code", "flags", "flags2", "prominence",
                                                "radius_km", "step_km", "value", "value2", "qid",
                                                "qid_approx")})
        for lang in ("en", "ru"):
            lab, de = s.name(i, lang)
            g["names"].append({"index": i, "lang": lang, "label": lab, "description": de})

    for (lat, lon, rng) in [(C[0], C[1], rs.HAZE_KM + 30), (65.0, 179.9, 120.0),
                            (43.9, 8.0, 60.0)]:
        pts = s.candidates(lat, lon, rng)
        g["candidates"].append({"lat": lat, "lon": lon, "range_km": rng,
                                "points": [[p[0], p[1], p[2], p[3]] for p in pts]})

    for lat, lon in [C, (43.0, 8.0), (43.9, 8.0), (44.1, 8.0), (47.1, 5.2), (47.5, 9.0),
                     (47.5, 13.0), (41.0, 8.0), (48.6, 9.0), (46.7, 7.0)]:
        g["under"].append({"lat": lat, "lon": lon, "objects": [i for i, _ in s.under(lat, lon)]})

    day = datetime.datetime(2026, 6, 15, 10, 0)
    night = datetime.datetime(2026, 12, 15, 22, 0)
    big = next(i for i, w in enumerate(W) if w[1] == "Bigtown")
    bpt = W[big][0].points[0]
    cases = [
        ("centre_north_day", C, 10500, 0.0, 850, day, "any"),
        ("centre_north_day_left", C, 10500, 0.0, 850, day, "left"),
        ("centre_north_day_right", C, 10500, 0.0, 850, day, "right"),
        ("centre_north_night", C, 10500, 0.0, 850, night, "any"),
        ("over_bigtown", geo.destination(bpt[0], bpt[1], 270, 2), 10500, 0.0, 850, day, "any"),
        ("west_flying_east", dest(270, 100), 10500, 90.0, 850, day, "any"),
        ("sea_coast_west", (43.9, 8.0), 10500, 270.0, 800, day, "any"),
        ("low_altitude", C, 3000, 30.0, 500, day, "any"),
        ("antimeridian_east", (65.0, 179.9), 10500, 90.0, 850,
         datetime.datetime(2026, 6, 15, 0, 0), "any"),
        ("antimeridian_west_night", (65.1, -179.7), 9000, 270.0, 850,
         datetime.datetime(2026, 1, 10, 12, 0), "any"),
        ("south_morning", (47.0, 9.0), 9000, 180.0, 780, datetime.datetime(2026, 3, 20, 6, 0),
         "any"),
        ("dusk_mixed", dest(250, 60), 11000, 315.0, 900,
         datetime.datetime(2026, 9, 1, 18, 40), "any"),
    ]
    for name, (lat, lon), alt, track, speed, t, side in cases:
        under = [i for i, _ in s.under(lat, lon)]
        vis = rs.visible_now(s, lat, lon, alt, track, t, side)
        sn = rs.soon(s, lat, lon, alt, track, speed, t, side, now=vis)
        top = rs.top_per_side(vis)
        g["cases"].append({
            "name": name, "lat": lat, "lon": lon, "alt_m": alt, "track_deg": track,
            "speed_kmh": speed, "time": t.isoformat(), "time_ms": utc_ms(t), "side": side,
            "under": under, "visible": [vis_json(v) for v in vis],
            "top": {sd: [v["obj"] for v in lst] for sd, lst in top.items()},
            "soon": {sd: [dict(vis_json(v), minutes=v["minutes"]) for v in lst]
                     for sd, lst in sn.items()}})
        g["sun"].append({"lat": lat, "lon": lon, "time_ms": utc_ms(t),
                         "elevation": rs.sun_elevation_deg(lat, lon, t)})
    for t in (day, night, datetime.datetime(2026, 3, 20, 6, 0, 30),
              datetime.datetime(2026, 12, 31, 23, 59, 59)):
        for lat, lon in ((46.0, 8.0), (-33.9, 151.2), (65.0, 179.9), (0.0, -75.0)):
            g["sun"].append({"lat": lat, "lon": lon, "time_ms": utc_ms(t),
                             "elevation": rs.sun_elevation_deg(lat, lon, t)})

    # "under us" hysteresis along the coast (lat 44.0) of the sea and across it
    kx = geo.KM_PER_DEG * math.cos(math.radians(44.0))
    seqs = {}
    zig = [(44.0 + (2 if k % 2 else -2) / geo.KM_PER_DEG, 6.0 + 3 * k / kx) for k in range(20)]
    zig.append((44.0 + 20 / geo.KM_PER_DEG, 6.0 + 60 / kx))           # clearly inland
    seqs["coast_zigzag"] = zig
    seqs["steady_crossing"] = [(44.0 + 20 / geo.KM_PER_DEG, 7.0)] + \
        [(44.0 - 4 / geo.KM_PER_DEG, 7.0 + 5 * k / kx) for k in range(1, 9)]
    seqs["hole_edge"] = [(47.15 + 0.5 * k / geo.KM_PER_DEG, 5.0 + (1 if k % 2 else -1) / kx)
                         for k in range(12)]
    for name, pts in seqs.items():
        tr = rs.UnderTracker(s)
        steps = []
        for lat, lon in pts:
            shown = tr.update(lat, lon)
            steps.append({"lat": lat, "lon": lon, "raw": [i for i, _ in s.under(lat, lon)],
                          "shown": [i for i, _ in shown]})
        g["tracker"].append({"name": name, "steps": steps})

    # boundary distances used by the tracker
    g["boundary"] = []
    for k in range(len(s.poly_dir)):
        for lat, lon in ((44.02, 7.0), (47.15, 5.2), (46.0, 8.0)):
            g["boundary"].append({"poly": k, "obj": s.poly_dir[k][0], "lat": lat, "lon": lon,
                                  "km": s.boundary_km(k, lat, lon)})

    # route plans (simulate.py's per-route summary): by day, by night, and without a time (day)
    simulate.AIRPORTS.update({"GWA": (46.6, 3.2), "GEB": (44.6, 13.6)})
    for name, a, b, dep in [("west_east_day", "GWA", "GEB", day),
                            ("east_west_night", "GEB", "GWA", night)]:
        r = route_plan(s, a, b, dep, every_tick=7)
        r.update(name=name, **{"from": simulate.AIRPORTS[a], "to": simulate.AIRPORTS[b]},
                 departure_ms=utc_ms(dep))
        g["routes"].append(r)
    real_sun = rs.sun_elevation_deg
    rs.sun_elevation_deg = lambda lat, lon, t: 90.0          # no departure time: daylight
    try:
        r = route_plan(s, "GWA", "GEB", day, every_tick=7)
        r.update(name="west_east_no_time", **{"from": simulate.AIRPORTS["GWA"],
                                               "to": simulate.AIRPORTS["GEB"]}, departure_ms=None)
        g["routes"].append(r)
    finally:
        rs.sun_elevation_deg = real_sun

    with open(os.path.join(out, "golden.json"), "w") as f:
        json.dump(g, f, indent=0, ensure_ascii=False, sort_keys=True)
        f.write("\n")
    for o in objs:                      # the object of a future type: the writer needs a known one
        if o.code not in convert.TYPES:
            o.code = convert.CODE["city"]
    data, _ = shapes.shapes_bytes(objs, base, CREATED)
    convert.write_gz(os.path.join(out, "sights-shapes.bin.gz"), data)
    sh = shapes.Shapes(data, base)
    with open(os.path.join(out, "golden-shapes.json"), "w") as f:
        json.dump({"created": sh.created, "objects": sh.objects, "base_crc32": sh.base_crc,
                   "count": sh.count, "line": shapes.LINE, "outer": shapes.OUTER, "hole": shapes.HOLE,
                   "shapes": [{"object": i, "name": W[i][1], "shape": sh.get(i)} for i in range(len(objs))]},
                  f, indent=0, ensure_ascii=False, sort_keys=True)
        f.write("\n")
    print(f"{out}: {s.n_objects} objects, {s.n_points} points, {len(s.poly_dir)} polygons, "
          f"{len(g['cases'])} cases, {sum(len(c['visible']) for c in g['cases'])} visible entries")


if __name__ == "__main__":
    main()
