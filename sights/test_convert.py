#!/usr/bin/env python3
"""Tests for convert.py, geo.py and read_sights.py on synthetic data.

    python3 -I backend/sights-mirror/test_convert.py [-v]
"""
import datetime
import gzip
import math
import os
import shutil
import struct
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import convert  # noqa: E402
import geo  # noqa: E402
import read_sights as rs  # noqa: E402
import shapes  # noqa: E402

DAY = datetime.datetime(2026, 6, 15, 12, 0)      # noon UTC: sun high over 0°E in June
NIGHT = datetime.datetime(2026, 12, 15, 0, 0)    # midnight UTC: sun far below over 0°E


def square(lat0, lon0, side_km):
    """Clockwise square ring (shapefile outer-ring orientation), south-west corner given."""
    dlat = side_km / geo.KM_PER_DEG
    dlon = side_km / (geo.KM_PER_DEG * math.cos(math.radians(lat0 + dlat / 2)))
    return [(lon0, lat0), (lon0, lat0 + dlat), (lon0 + dlon, lat0 + dlat), (lon0 + dlon, lat0),
            (lon0, lat0)]


class CapitalTest(unittest.TestCase):
    def test_former_capitals_and_seats_of_government_are_not_capitals(self):
        self.assertTrue(convert.is_capital("Admin-0 capital", "Amsterdam"))
        self.assertTrue(convert.is_capital("Admin-0 capital alt", "Porto-Novo"))
        for name in ("The Hague", "Kyoto", "Lagos", None):
            self.assertFalse(convert.is_capital("Admin-0 capital alt", name))
        self.assertFalse(convert.is_capital("Admin-1 capital", "Haarlem"))


class SamplingTest(unittest.TestCase):
    def test_square_contour_and_interior(self):
        ring = square(0.0, 10.0, 100.0)
        area = geo.polygon_area_km2([ring])
        self.assertAlmostEqual(area, 10_000, delta=150)
        self.assertAlmostEqual(geo.path_length_km(ring), 400, delta=5)
        o = convert.Obj("lake", "test")
        convert.sample_area(o, [ring], area, 400)
        step = min(convert.STEP_MAX_KM, max(convert.STEP_MIN_KM,
                                            math.sqrt(area) / convert.STEP_AREA_DIVISOR))
        contour = [p for p in o.points if p[2] & 3 == convert.K_CONTOUR]
        inner = [p for p in o.points if p[2] & 3 == convert.K_INTERIOR]
        self.assertAlmostEqual(len(contour), 400 / step, delta=2)
        istep = max(step * convert.INTERIOR_STEP_FACTOR,
                    math.sqrt(area / convert.INTERIOR_MAX_POINTS))
        self.assertAlmostEqual(len(inner), area / istep ** 2, delta=0.25 * area / istep ** 2)
        for lat, lon, _ in inner:
            self.assertTrue(geo.point_in_rings(lon, lat, [ring]))
        for lat, lon, _ in contour:     # on the edge: within 0.5 km of the square's sides
            self.assertTrue(lat < 0.005 or lat > 0.9 - 0.005 or lon < 10.005 or lon > 10.895)
        self.assertEqual(sum(1 for p in o.points if p[2] & convert.K_ANCHOR), 1)
        self.assertTrue(o.flags & convert.F_AREA)
        self.assertAlmostEqual(o.radius_km, math.sqrt(area / math.pi), delta=0.5)

    def test_ring_with_hole(self):
        outer = square(40.0, 0.0, 200.0)
        hole = list(reversed(square(40.0 + 50 / geo.KM_PER_DEG, 50 / (geo.KM_PER_DEG * math.cos(math.radians(40.9))), 100.0)))
        rings = [outer, hole]
        area = geo.polygon_area_km2(rings)
        self.assertAlmostEqual(area, 40_000 - 10_000, delta=600)
        pts = geo.interior_grid(rings, 10.0)
        self.assertTrue(pts)
        for lon, lat in pts:
            self.assertFalse(geo.point_in_rings(lon, lat, [hole]), (lat, lon))
            self.assertTrue(geo.point_in_rings(lon, lat, [outer]))
        # about (area / step²) points
        self.assertAlmostEqual(len(pts), area / 100, delta=area / 100 * 0.15)

    def test_small_area_single_point(self):
        ring = square(10.0, 10.0, 3.0)
        o = convert.Obj("lake", "test")
        convert.sample_area(o, [ring], 9.0, 12.0)
        self.assertEqual(len(o.points), 1)
        self.assertEqual(o.points[0][2], convert.K_SINGLE | convert.K_ANCHOR)

    def test_mega_area_polygon_and_contour(self):
        ring = square(10.0, 10.0, 400.0)          # 160 000 km²
        o = convert.Obj("desert", "test")
        convert.sample_area(o, [ring], 160_000, 1600)
        self.assertTrue(o.flags & convert.F_POLYGON)
        self.assertFalse([p for p in o.points if p[2] & 3 == convert.K_INTERIOR])
        self.assertTrue(o.points)
        o2 = convert.Obj("plain", "test")           # not an edge type: polygon only
        convert.sample_area(o2, [ring], 160_000, 1600)
        self.assertEqual(o2.points, [])
        self.assertTrue(o2.flags & convert.F_POLYGON)

    def test_line_sampling(self):
        line = [(0.0, 0.0), (0.0, 3.0)]            # 333 km north
        o = convert.Obj("river", "test")
        convert.sample_line(o, [line], geo.path_length_km(line))
        step = o.step_km
        self.assertGreaterEqual(step, convert.LINE_STEP_MIN_KM)
        self.assertAlmostEqual(len(o.points), 333 / step, delta=1.5)
        for lat, lon, k in o.points:
            self.assertEqual(k & 3, convert.K_LINE)
            self.assertAlmostEqual(lon, 0.0)
        gaps = [geo.haversine_km(o.points[i][0], 0, o.points[i + 1][0], 0) for i in range(len(o.points) - 1)]
        for g in gaps:
            self.assertAlmostEqual(g, step, delta=0.1)

    def test_simplify_keeps_shape(self):
        ring = [(math.cos(a) * 1.0, math.sin(a) * 1.0) for a in [i * 2 * math.pi / 720 for i in range(720)]]
        s = geo.simplify(ring, 2.0)
        self.assertLess(len(s), 100)
        self.assertGreater(len(s), 8)
        self.assertAlmostEqual(geo.polygon_area_km2([s]), geo.polygon_area_km2([ring]),
                               delta=0.03 * geo.polygon_area_km2([ring]))


class EncodingTest(unittest.TestCase):
    def test_value_roundtrip(self):
        for x in [0, 0.05, 1, 7.5, 345, 8848.86, 21_000_000, 1.7e6, -430.5, -28]:
            v = convert.enc_value(x)
            self.assertNotEqual(v, 0)
            back = convert.dec_value(v)
            self.assertEqual(back < 0, x < 0)
            self.assertAlmostEqual(back, x, delta=abs(x) * 0.0012 + 0.003)
            self.assertAlmostEqual(rs.dec_value(v), back)
        self.assertEqual(convert.enc_value(None), 0)
        self.assertIsNone(convert.dec_value(0))

    def test_radius_step_prominence(self):
        for km in [0.1, 0.3, 1, 12.5, 600, 2000]:
            back = convert.dec_radius(convert.enc_radius(km))
            self.assertAlmostEqual(back, km, delta=km * 0.023)
            self.assertAlmostEqual(rs.dec_radius(convert.enc_radius(km)), back)
        for km in [0, 3, 7.25, 25, 50]:
            self.assertAlmostEqual(convert.dec_step(convert.enc_step(km)), km, delta=0.125)
        for sl in [0, 1, 3, 10, 100, 434]:
            p = convert.enc_prominence(sl)
            self.assertLessEqual(p, 255)
            self.assertAlmostEqual(convert.dec_prominence(p), sl, delta=sl * 0.02 + 0.02)

    def test_varint(self):
        buf = bytearray()
        vals = [0, 1, -1, 63, -64, 1000, -100000, 18_000_000, -36_000_000]
        for v in vals:
            geo.put_varint(buf, geo.zigzag(v))
        off = 0
        for v in vals:
            u, off = geo.get_varint(buf, off)
            self.assertEqual(geo.unzigzag(u), v)
        self.assertEqual(off, len(buf))

    def test_cell_of(self):
        self.assertEqual(convert.cell_of(-90, -180), 0)
        self.assertEqual(convert.cell_of(90, 180), 179 * 360 + 359)
        self.assertEqual(convert.cell_of(51.5, -0.1), (51 + 90) * 360 + (-1 + 180))

    def test_point_offsets(self):
        for lat, lon in [(51.5, -0.1), (-33.86, 151.21), (0.0, 0.0), (-0.000001, -0.000001),
                         (90.0, 180.0), (-90.0, -180.0), (89.99999, 179.99999), (12.3456789, -45.6789)]:
            c, fl, fo = convert.enc_point(lat, lon)
            self.assertEqual(c, convert.cell_of(lat, lon))
            self.assertTrue(0 <= fl <= 65535 and 0 <= fo <= 65535)
            la, lo = convert.dec_point(c, fl, fo)
            self.assertAlmostEqual(la, lat, delta=1.0 / 65536)       # <= 1.7 m
            self.assertAlmostEqual(lo, lon, delta=1.0 / 65536)

    def test_qid_num(self):
        self.assertEqual(convert.qid_num("Q84"), 84)
        self.assertEqual(convert.qid_num(None), 0)
        self.assertEqual(convert.qid_num("x"), 0)

    def test_city_radius(self):
        # own population with density growing slowly: London 8.8 M -> ~24 km, a town -> 2.5 km
        self.assertAlmostEqual(convert.city_radius_km(8.8e6), 23.5, delta=0.5)
        self.assertAlmostEqual(convert.city_radius_km(50_000), 2.5, delta=0.1)
        self.assertEqual(convert.city_radius_km(1e9), convert.CITY_RADIUS_KM[1])


def synthetic_objects():
    objs = []
    # 0: city 50 km to the east of (50, 0)
    city = convert.Obj("city", "test")
    city.flags |= convert.F_NIGHT
    city.sitelinks = 100
    city.radius_km = 8
    city.value = 1_000_000
    lat, lon = geo.destination(50.0, 0.0, 90, 50)
    city.points = [(lat, lon, convert.K_SINGLE | convert.K_ANCHOR)]
    objs.append(city)
    # 1: lake as contour+interior, 60 km to the west
    lake = convert.Obj("lake", "test")
    lake.sitelinks = 30
    clat, clon = geo.destination(50.0, 0.0, 270, 60)
    ring = square(clat - 0.1, clon - 0.15, 22.0)
    convert.sample_area(lake, [ring], geo.polygon_area_km2([ring]), 88)
    objs.append(lake)
    # 2: mountain far north (out of range from (50, 0))
    mtn = convert.Obj("mountain", "test")
    mtn.flags |= convert.F_UPRIGHT
    mtn.sitelinks = 50
    mtn.radius_km = 2
    mtn.value = 4000
    mtn.points = [(55.0, 0.0, convert.K_SINGLE | convert.K_ANCHOR)]
    objs.append(mtn)
    # 3: a sea polygon (under-us only) around (0, 30)
    sea = convert.Obj("ocean", "test")
    sea.flags |= convert.F_POLYGON
    sea.rings = [square(-1.0, 29.0, 222.0)]
    objs.append(sea)
    # 4: a country with a hole, around (10, 10)
    c = convert.Obj("country", "test")
    c.flags |= convert.F_POLYGON
    c.rings = [square(9.0, 9.0, 300.0), list(reversed(square(10.0, 10.0, 60.0)))]
    objs.append(c)
    # 5: a small waterfall-like point (radius 0.5 km) at (50, 2)
    w = convert.Obj("waterfall", "test")
    w.sitelinks = 40
    w.radius_km = 0.5
    w.points = [(50.0, 2.0, convert.K_SINGLE | convert.K_ANCHOR)]
    objs.append(w)
    # 6: an unnamed glacier far away (-60, 100); QID matched by name (approximate)
    g = convert.Obj("glacier", "test")
    g.extra["unnamed"] = True
    g.radius_km = 20
    g.points = [(-60.0, 100.0, convert.K_SINGLE | convert.K_ANCHOR)]
    objs.append(g)
    city.qid = "Q84"
    lake.qid, lake.extra["qid_approx"] = "Q123456789", True
    return objs


NAMES_EN = [("Big City", "a city"), ("Lake One", ""), ("Mount X", "high"), ("Ocean", ""),
            ("Country", ""), ("Falls", ""), ("", "")]


class FileTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.objs = synthetic_objects()
        base, self.info = convert.base_bytes(self.objs, 20261225)
        self.base = base
        convert.write_gz(os.path.join(self.dir, "sights-base.bin.gz"), base)
        rows = NAMES_EN
        ru = [("Большой город", "город"), ("Lake One", ""), ("", ""), ("Океан", ""), ("", ""),
              ("", ""), ("", "")]
        convert.write_gz(os.path.join(self.dir, "names-en.bin.gz"), convert.names_bytes("en", rows))
        convert.write_gz(os.path.join(self.dir, "names-ru.bin.gz"), convert.names_bytes("ru", ru, rows))

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_header_and_index(self):
        b = self.base
        h = convert.HEADER.unpack_from(b)
        self.assertEqual(h[0], b"SKYS")
        self.assertEqual(h[1], 2)
        self.assertEqual(h[2], 10)
        self.assertEqual(h[3], 8)
        n_obj, n_pts, o_obj, o_grid, o_pts, o_poly, poly_bytes = h[5:12]
        o_qids = h[14]
        self.assertEqual(n_obj, len(self.objs))
        self.assertEqual(o_obj, 64)
        self.assertEqual(o_grid, 64 + 10 * n_obj)
        self.assertEqual(o_pts, o_grid + 4 * 64801)
        self.assertEqual(o_poly, o_pts + 8 * n_pts)
        self.assertEqual(o_qids, o_poly + poly_bytes)
        self.assertEqual(o_qids + 4 * n_obj, len(b))
        self.assertEqual(struct.unpack_from(">I", b, o_qids)[0], 84)
        grid = struct.unpack_from(">64801I", b, o_grid)
        self.assertEqual(grid[0], 0)
        self.assertEqual(grid[-1], n_pts)
        self.assertTrue(all(grid[i] <= grid[i + 1] for i in range(64800)))
        # every point decodes (cell + offsets) to its source position
        src = sorted((i, p[0], p[1]) for i, o in enumerate(self.objs) for p in o.points)
        seen = []
        for c in range(64800):
            for k in range(grid[c], grid[c + 1]):
                fl, fo, ok = struct.unpack_from(">HHI", b, o_pts + 8 * k)
                lat, lon = convert.dec_point(c, fl, fo)
                self.assertLess(ok >> 8, n_obj)
                seen.append((ok >> 8, lat, lon))
        seen.sort()
        self.assertEqual(len(seen), len(src))
        for (i, la, lo), (j, la2, lo2) in zip(seen, src):
            self.assertEqual(i, j)
            self.assertAlmostEqual(la, la2, delta=1 / 65536)
            self.assertAlmostEqual(lo, lo2, delta=1 / 65536)

    def test_reader_roundtrip(self):
        s = rs.Sights(self.dir, langs=("ru",))
        self.assertEqual(s.n_objects, 7)
        self.assertEqual(s.qid(0), ("Q84", False))
        self.assertEqual(s.qid(1), ("Q123456789", True))
        self.assertEqual(s.qid(2), (None, False))
        self.assertEqual(s.name(6, "ru"), ("", ""))              # unnamed: type name in the app
        self.assertTrue(s.obj(6)["flags2"] & rs.F2_UNNAMED)
        self.assertEqual(s.label(6), "<glacier>")
        o = s.obj(0)
        self.assertEqual(o["type"], "city")
        self.assertTrue(o["flags"] & rs.F_NIGHT)
        self.assertAlmostEqual(o["value"], 1_000_000, delta=1500)
        self.assertAlmostEqual(o["radius_km"], 8, delta=0.2)
        self.assertEqual(s.name(0, "ru"), ("Большой город", "город"))
        self.assertEqual(s.name(1, "ru")[0], "Lake One")      # same as English: stored empty
        self.assertEqual(s.name(2, "ru"), ("Mount X", "high"))  # falls back to English
        pts = s.candidates(50.0, 0.0, 150)
        objs = {p[2] for p in pts}
        self.assertEqual(objs, {0, 1, 5})
        self.assertEqual(len(pts), sum(len(self.objs[i].points) for i in (0, 1, 5)))
        # polygons
        self.assertEqual([c for _, c in s.under(0.0, 30.0)], [rs.T_OCEAN])
        self.assertEqual([c for _, c in s.under(9.5, 9.5)], [rs.T_COUNTRY])
        self.assertEqual(s.under(10.25, 10.25), [])          # inside the hole
        self.assertEqual(s.under(-30, -30), [])


class VisibilityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        objs = synthetic_objects()
        base, _ = convert.base_bytes(objs, 20261225)
        convert.write_gz(os.path.join(cls.dir, "sights-base.bin.gz"), base)
        convert.write_gz(os.path.join(cls.dir, "names-en.bin.gz"), convert.names_bytes("en", NAMES_EN))
        cls.s = rs.Sights(cls.dir)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir)

    def test_horizon_and_depression(self):
        self.assertAlmostEqual(rs.horizon_km(10500), 365.8, delta=1)
        self.assertAlmostEqual(rs.horizon_km(0), 0)
        # at the horizon the depression equals the dip of the horizon, sqrt(2h/R)
        dip = math.degrees(math.sqrt(2 * 10.5 / geo.R_KM))
        self.assertAlmostEqual(rs.depression_deg(rs.horizon_km(10500), 10500), dip, delta=0.02)
        # flat-Earth part plus curvature
        d = 150
        expect = math.degrees(10.5 / d + d / (2 * geo.R_KM))
        self.assertAlmostEqual(rs.depression_deg(d, 10500), expect, delta=0.05)
        self.assertGreater(rs.depression_deg(5, 10500), 60)          # below the window
        self.assertLess(rs.depression_deg(150, 10500, 4000), rs.depression_deg(150, 10500))

    def test_side_sector_clock(self):
        self.assertEqual(rs.side_of(90), "right")
        self.assertEqual(rs.side_of(270), "left")
        self.assertIsNone(rs.side_of(10))      # ahead
        self.assertIsNone(rs.side_of(180))     # behind
        self.assertEqual(rs.side_of(30), "right")
        self.assertIsNone(rs.side_of(29.9))
        self.assertEqual(rs.clock(90), 3)
        self.assertEqual(rs.clock(270), 9)
        self.assertEqual(rs.clock(0), 12)
        self.assertEqual(rs.clock(350), 12)

    def test_visible_sides(self):
        # flying north at (50, 0): city 50 km east -> right, 3 o'clock; lake 60 km west -> left
        vis = rs.visible_now(self.s, 50.0, 0.0, 10500, 0.0, DAY)
        by = {v["obj"]: v for v in vis}
        self.assertEqual(by[0]["side"], "right")
        self.assertEqual(by[0]["clock"], 3)
        self.assertAlmostEqual(by[0]["dist_km"], 50 - 8, delta=0.5)     # to the disk's edge
        self.assertEqual(by[1]["side"], "left")
        self.assertEqual(by[1]["clock"], 9)
        self.assertNotIn(2, by)                              # 555 km away
        # side filter
        right = rs.visible_now(self.s, 50.0, 0.0, 10500, 0.0, DAY, side="right")
        self.assertEqual({v["obj"] for v in right}, {0})
        # flying east: the city is straight ahead -> outside the window sector
        ahead = rs.visible_now(self.s, 50.0, 0.0, 10500, 90.0, DAY)
        self.assertNotIn(0, {v["obj"] for v in ahead})
        # flying south: city on the left now
        south = {v["obj"]: v for v in rs.visible_now(self.s, 50.0, 0.0, 10500, 180.0, DAY)}
        self.assertEqual(south[0]["side"], "left")

    def test_depression_limits(self):
        # 2 km from a small object: it is below the 60° limit, not visible
        lat, lon = geo.destination(50.0, 2.0, 270, 2)
        vis = rs.visible_now(self.s, lat, lon, 10500, 0.0, DAY)
        self.assertNotIn(5, {v["obj"] for v in vis})
        # 20 km away it is
        lat, lon = geo.destination(50.0, 2.0, 270, 20)
        vis = {v["obj"]: v for v in rs.visible_now(self.s, lat, lon, 10500, 0.0, DAY)}
        self.assertEqual(vis[5]["side"], "right")
        # above the big city (inside its 8 km disk): it surrounds the aircraft, both sides
        lat, lon = geo.destination(50.0, 0.0, 90, 50)
        vis = rs.visible_now(self.s, lat, lon - 0.01, 10500, 0.0, DAY)
        self.assertEqual({v["side"] for v in vis if v["obj"] == 0}, {"left", "right"})
        # haze: 160 km away is beyond 150 km
        lat2, lon2 = geo.destination(50.0, 0.0, 270, 110)
        vis = rs.visible_now(self.s, lat2, lon2, 10500, 0.0, DAY)
        self.assertNotIn(0, {v["obj"] for v in vis})

    def test_night(self):
        self.assertGreater(rs.sun_elevation_deg(50, 0, DAY), 50)
        self.assertLess(rs.sun_elevation_deg(50, 0, NIGHT), -40)
        vis = {v["obj"]: v for v in rs.visible_now(self.s, 50.0, 0.0, 10500, 0.0, NIGHT)}
        self.assertIn(0, vis)            # city lights
        self.assertTrue(vis[0]["night"])
        self.assertNotIn(1, vis)         # lake not visible at night

    def test_soon(self):
        # 200 km south of the city's latitude, flying north: city appears within 30 min
        lat, lon = geo.destination(50.0, 0.0, 180, 200)
        now = rs.visible_now(self.s, lat, lon, 10500, 0.0, DAY)
        self.assertNotIn(0, {v["obj"] for v in now})
        sn = rs.soon(self.s, lat, lon, 10500, 0.0, 850, DAY, now=now)
        found = {v["obj"]: v for v in sn["right"]}
        self.assertIn(0, found)
        # the centre enters the window sector (30° off the track) after
        # 200 - 50/tan(30°) = 113 km = 8.0 min; the 8 km disk's edge a little earlier
        expect = (200 - 50 / math.tan(math.radians(rs.WINDOW_REL[0]))) / 850 * 60
        self.assertGreaterEqual(found[0]["minutes"], math.floor(expect) - 2)
        self.assertLessEqual(found[0]["minutes"], math.ceil(expect))

    def test_under_excluded(self):
        vis = rs.visible_now(self.s, 0.0, 30.0, 10500, 0.0, DAY)
        self.assertEqual(vis, [])

    def test_type_weight(self):
        base = {v["obj"]: v["score"] for v in rs.visible_now(self.s, 50.0, 0.0, 10500, 0.0, DAY)}
        rs.TYPE_WEIGHT[34] = 0.5
        try:
            damped = {v["obj"]: v["score"] for v in rs.visible_now(self.s, 50.0, 0.0, 10500, 0.0, DAY)}
        finally:
            del rs.TYPE_WEIGHT[34]
        self.assertAlmostEqual(damped[1], base[1] * 0.5)
        self.assertAlmostEqual(damped[0], base[0])
        self.assertTrue(all(rs.TYPE_WEIGHT[c] < 1 for c in (rs.T_SEA, rs.T_BAY, rs.T_STRAIT)))

    def test_city_day_reach(self):
        # the city's near edge 112 km away: not by day (low contrast), yes at night (lights)
        lat, lon = geo.destination(50.0, 0.0, 270, 70)
        day = {v["obj"] for v in rs.visible_now(self.s, lat, lon, 10500, 0.0, DAY)}
        night = {v["obj"] for v in rs.visible_now(self.s, lat, lon, 10500, 0.0, NIGHT)}
        self.assertNotIn(0, day)
        self.assertIn(0, night)

    def test_under_tracker(self):
        # the country square (object 4) has its west edge at lon 9; fly north along it with the
        # raw answer flipping in/out within 2 km of the edge: the shown answer must not flip
        kx = geo.KM_PER_DEG * math.cos(math.radians(9.5))
        tr = rs.UnderTracker(self.s)
        shown = []
        for k in range(20):
            lat = 9.2 + k * 3 / geo.KM_PER_DEG
            lon = 9.0 + (2 if k % 2 else -2) / kx
            shown.append(tuple(o for o, _ in tr.update(lat, lon)))
        self.assertEqual(set(shown), {shown[0]})
        # 20 km inside (past the 5 km margin): switches at once
        self.assertEqual(tr.update(9.2 + 63 / geo.KM_PER_DEG, 9.0 + 20 / kx), [(4, rs.T_COUNTRY)])
        # a steady crossing 4 km out: switches after the hold distance (25 km) at the latest
        tr2 = rs.UnderTracker(self.s)
        tr2.update(9.5, 9.0 + 20 / kx)
        out = [tr2.update(9.5 + k * 5 / geo.KM_PER_DEG, 9.0 - 4 / kx) for k in range(1, 9)]
        self.assertEqual(out[0], [(4, rs.T_COUNTRY)])        # held at first
        self.assertEqual(out[-1], [])                         # then switched
        self.assertEqual(sum(1 for x in out if x), 5)         # after 25 km of the new answer


class NamesTest(unittest.TestCase):
    def test_names_layout(self):
        rows = [("A", "desc"), ("", ""), ("Ж", "")]
        d = convert.names_bytes("ru", rows)
        magic, ver, _, n, lang = convert.NAMES_HEADER.unpack_from(d)
        self.assertEqual((magic, ver, n, lang.rstrip(b"\0")), (b"SKYN", 2, 3, b"ru"))
        lens = struct.unpack_from(">3H", d, convert.NAMES_HEADER.size)
        self.assertEqual(lens, (6, 0, 2))
        self.assertEqual(len(d), convert.NAMES_HEADER.size + 6 + sum(lens))

    def test_kk_falls_back_to_ru(self):
        a, b, c = (convert.Obj("lake", "t") for _ in range(3))
        a.qid, b.qid = "Q1", "Q2"
        c.extra["unnamed"] = True
        lab = {"Q1": {"en": "Lake", "kk": "Көл", "ru": "Озеро"}, "Q2": {"en": "Sea", "ru": "Море"}}
        desc = {"Q2": {"ru": "море"}}
        names, cover = convert.build_names([a, b, c], lab, desc)
        self.assertEqual([r[0] for r in names["kk"]], ["Көл", "Море", ""])
        self.assertEqual(names["kk"][1][1], "море")
        self.assertEqual(names["en"][2], ("", ""))           # unnamed stays empty in English too
        self.assertEqual(cover["kk"][:1] + cover["kk"][2:3], (1, 2))

    def test_overlap_merge(self):
        park, rng, other = convert.Obj("national_park", "t"), convert.Obj("range", "t"), \
            convert.Obj("national_park", "t")
        park.qid, rng.qid, other.qid = "Q20888920", "Q867913", "Q5"
        park.sitelinks, rng.sitelinks, other.sitelinks = 18, 44, 10
        park.radius_km, rng.radius_km, other.radius_km = 26, 12.5, 25
        park.points = [(52.93, -3.93, convert.K_SINGLE | convert.K_ANCHOR)]
        rng.points = [(52.90, -3.85, convert.K_SINGLE | convert.K_ANCHOR)]
        other.points = [(52.95, -3.90, convert.K_SINGLE | convert.K_ANCHOR)]   # same place, other name
        en = [("Eryri National Park", ""), ("Snowdonia", ""), ("Clwydian National Park", "")]
        lab = {"Q867913": {"en": "Snowdonia", "es": "Eryri"}}
        d = convert.find_overlaps([park, rng, other], en, lab, set())
        self.assertEqual(d, {0: 1})
        self.assertEqual(rng.radius_km, 26)                  # the larger disk

    @staticmethod
    def _spot(key, label, lat, lon, radius, sitelinks, qid, src="wd:t", ring_km=None):
        """(object, English row) for find_overlaps; ring_km: a square NE shape around the point."""
        o = convert.Obj(key, src)
        o.qid, o.sitelinks, o.radius_km = qid, sitelinks, radius
        o.points = [(lat, lon, convert.K_SINGLE | convert.K_ANCHOR)]
        if ring_km:
            dy = ring_km / geo.KM_PER_DEG
            dx = dy / math.cos(math.radians(lat))
            o.flags |= convert.F_AREA
            o.extra["rings"] = [[(lon - dx, lat - dy), (lon - dx, lat + dy),
                                 (lon + dx, lat + dy), (lon + dx, lat - dy)]]
        return o, (label, "")

    def _merged(self, *spots, lab=None):
        objs, en = zip(*spots)
        return convert.find_overlaps(list(objs), list(en), lab or {}, set())

    def test_overlap_must_not_merge(self):
        S = self._spot
        self.assertEqual(self._merged(         # a site on an island is not the island
            S("heritage", "Laurisilva of Madeira", 32.76, -16.98, 6.9, 19, "Q1"),
            S("island", "Madeira Island", 32.73, -16.97, 14.9, 47, "Q2", "ne", 20)), {})
        self.assertEqual(self._merged(         # a shared demonym
            S("range", "Tajik National Academy of Sciences Range", 38.8, 72.1, 35, 27, "Q3"),
            S("national_park", "Pamir National Park", 38.74, 72.12, 91, 41, "Q4"),
            lab={"Q4": {"vi": "Vườn quốc gia Tajik"}}), {})
        self.assertEqual(self._merged(         # a shared word for "park" (Indonesian)
            S("heritage", "Laponia", 67.33, 17.58, 54.7, 37, "Q5"),
            S("national_park", "Sarek National Park", 67.29, 17.67, 25, 37, "Q6"),
            lab={"Q5": {"id": "Taman Nasional Laponia"}, "Q6": {"id": "Taman Nasional Sarek"}}), {})
        self.assertEqual(self._merged(
            S("national_park", "Dunes of Texel National Park", 53.1, 4.81, 5, 14, "Q7"),
            S("island", "Texel", 53.08, 4.83, 12, 40, "Q8")), {})

    def test_overlap_must_merge(self):
        S = self._spot
        self.assertEqual(self._merged(         # only generic words left: compared as they are
            S("national_park", "Grand Canyon National Park", 36.1, -112.1, 39, 63, "Q1"),
            S("canyon", "Grand Canyon", 36.1, -112.2, 45, 116, "Q2")), {0: 1})
        self.assertEqual(self._merged(         # a park named after its island
            S("national_park", "Rakiura National Park", -46.98, 167.81, 23, 27, "Q3"),
            S("island", "Stewart Island/Rakiura", -46.97, 167.88, 22, 57, "Q4", "ne", 25)), {0: 1})
        self.assertEqual(self._merged(         # the exact name wins over a closer namesake
            S("national_park", "Shantar Islands National Park", 54.93, 137.7, 28, 21, "Q5"),
            S("island", "Bolshoy Shantar", 54.95, 137.71, 24, 23, "Q6"),
            S("island_group", "Shantar Islands", 54.82, 137.6, 47, 31, "Q7", "ne", 50)), {0: 2})

    def test_shape_takes_point_first(self):
        """Jostedalsbreen: the NE shape takes the point's QID, then the park joins the shape."""
        S = self._spot
        shape = S("glacier", "Jostedalsbreen", 61.688, 7.111, 17.4, 20, None, "ne", 17)
        d = self._merged(
            shape,
            S("glacier", "Jostedal Glacier", 61.711, 6.924, 13.2, 40, "Q654352"),
            S("national_park", "Jostedalsbreen National Park", 61.72, 6.92, 20, 22, "Q185602"),
            lab={"Q654352": {"de": "Jostedalsbreen"}})
        self.assertEqual(d, {1: 0, 2: 0})
        self.assertEqual((shape[0].qid, shape[0].sitelinks), ("Q654352", 40))
        self.assertTrue(shape[0].extra["qid_approx"])

    def test_no_qid_sitelinks_cap(self):
        b = convert.Builder("", "", {})
        b.items, b.unesco = {}, set()
        for key, want in (("glacier", 20), ("lake", 30), ("region", 300)):
            o = convert.Obj(key, "ne")
            b.attach(o, {"scalerank": "0", "name": "X"})
            self.assertEqual(o.sitelinks, want, key)

    def test_small_landmass_in_city(self):
        b = convert.Builder("", "", {})
        b.items, b.en_labels = {}, {}
        S = self._spot
        city = S("city", "London", 51.5, -0.12, 24, 300, "Q84")[0]
        inside = S("peninsula", "Isle of Dogs", 51.489, -0.019, 8, 31, "Q1")[0]
        famous = S("island", "Famous", 51.489, -0.019, 8, 90, "Q2")[0]
        at_sea = S("island", "Skerry", 53.5, -5.0, 0.5, 45, "Q3")[0]
        b.objects = [city, inside, famous, at_sea]
        b.drop_small_landmasses()
        self.assertEqual(b.objects, [city, famous, at_sea])

    def test_norm_name(self):
        self.assertEqual(convert.norm_name("Mt. Vesuvius"), convert.norm_name("Mount Vesuvius"))
        self.assertEqual(convert.norm_name("Greenland Ice Sheet"), convert.norm_name("Greenland ice sheet"))
        self.assertEqual(convert.norm_name("Lac Léman"), "lac leman")


class LakePartsTest(unittest.TestCase):
    """Natural Earth records that share a name or a QID; fresh "alkaline" lakes; polders."""

    def _build(self, records, items, layer="ne_10m_lakes", cls="Lake"):
        """records: (name, qid, ring[, class]); items: {qid: (label, lat, lon, km², type)}."""
        b = convert.Builder("", "", {})
        b.items = {}
        for q, (label, lat, lon, km2, t) in items.items():
            it = b.items[q] = convert.WdItem(q)
            it.types, it.sitelinks, it.coord = [t], 10, (lat, lon)
            if km2:
                it.props["P2046"] = km2 * 1e6
        b.unesco, b.fresh, b.label_qids = set(), getattr(self, "fresh", set()), set(b.items)
        b.parts_of = convert.collections.defaultdict(list)
        b.by_label = convert.collections.defaultdict(list)
        for q, v in items.items():
            b.by_label[convert.norm_name(v[0])].append(b.items[q])
        b.stats_name_join, b.stats_retyped = (convert.collections.Counter() for _ in range(2))
        rows = [({"name": n, "wikidataid": q, "featurecla": (c or [cls])[0]}, ("polygon", [ring]))
                for n, q, ring, *c in records]
        b.layer = lambda name: rows if name == layer else []
        b.ne_polygons([])
        return b, {(o.qid, round(geo.centroid(o.extra["rings"])[1])): o for o in b.objects}

    def test_same_name_far_apart(self):
        items = {"Q1": ("Lake Murray", -7, 141.5, 650, "lake"), "Q2": ("Lake Murray", 34, -81, None, "lake")}
        _, got = self._build([("Lake Murray", "Q1", square(-7, 141.4, 20)),
                              ("Lake Murray", "Q2", square(34, -81.1, 12)),
                              ("Lake Murray", "", square(-7.3, 141.4, 12))], items)
        self.assertEqual(set(got), {("Q1", -7), ("Q2", 34)})
        self.assertEqual(len(got["Q1", -7].extra["rings"]), 2)       # a part close by still joins
        self.assertAlmostEqual(got["Q1", -7].value, 544, delta=20)

    def test_big_shapes_join_over_a_wider_gap(self):
        parts = [("Great Rift Valley", "Q1", square(0, 30, 500), "Valley"),
                 ("Great Rift Valley", "Q1", square(-6, 30, 400), "Valley")]
        _, got = self._build(parts, {}, "ne_10m_geography_regions_polys")
        self.assertEqual(len(got), 1)

    def test_shared_qid_stays_at_the_items_position(self):
        items = {"Q1": ("Trout Lake", 51.1, -93.2, 368, "lake"), "Q3": ("Sambaa K'e", 60.6, -121.2, 500, "lake")}
        far, own = square(60.5, -121.4, 22), square(51, -93.4, 22)
        for records in ([far, own], [own, far]):
            b, got = self._build([("Trout Lake", "Q1", r) for r in records], items)
            self.assertEqual(set(got), {("Q1", 51), ("Q3", 61)})     # the other one: item inside it
            self.assertTrue(got["Q3", 61].extra["qid_approx"])
            self.assertFalse(got["Q1", 51].extra.get("qid_approx"))
            self.assertEqual(len(b.stats["ne_same_name_apart"]), 1)
        del items["Q3"]
        _, got = self._build([("Trout Lake", "Q1", r) for r in (far, own)], items)
        self.assertEqual(set(got), {("Q1", 51), (None, 61)})

    def test_neighbour_with_a_wrong_qid(self):
        """Lake Maggiore under the QID of Lake Como, 35 km away; without a known area they join."""
        como, maggiore = square(46, 9.2, 12), square(45.95, 8.55, 14)
        for km2, n in ((145, 2), (None, 1)):
            items = {"Q1": ("Lake Como", 46.05, 9.25, km2, "lake"), "Q2": ("Lake Maggiore", 46, 8.6, 212, "lake")}
            _, got = self._build([("Lago di Como", "Q1", maggiore), ("Lago di Como", "Q1", como)], items)
            self.assertEqual({q for q, _ in got}, {"Q1", "Q2"} if n == 2 else {"Q1"})
            if n == 2:
                self.assertEqual(got["Q1", 46].extra["rings"], [como])
                self.assertEqual(got["Q2", 46].ne_names, {})         # not "Lago di Como"

    def test_repeat_of_another_lake_dropped(self):
        items = {"Q1": ("Lake Bracciano", 42.12, 12.23, 57, "lake"), "Q2": ("Lake Bolsena", 42.6, 11.93, 113, "lake")}
        bolsena = square(42.55, 11.85, 10.5)
        _, got = self._build([("Lago di Bracciano", "Q1", bolsena), ("Lago di Bracciano", "Q1", square(42.08, 12.18, 7.5)),
                              ("Lago di Bolsena", "Q2", square(42.551, 11.851, 10.4))], items)
        self.assertEqual(sorted(q for q, _ in got), ["Q1", "Q2"])

    def test_fresh_alkaline_lake(self):
        self.assertTrue(convert.is_fresh(set(), ["lake", "Größter Süßwassersee der Niederlande"]))
        self.assertTrue(convert.is_fresh({"Q3505788"}, []))
        self.assertFalse(convert.is_fresh(set(), ["lake in Ethiopia"]))
        self.assertFalse(convert.is_fresh(set(), ["laguna d'acqua dolce", "brackish water lagoon"]))
        self.assertFalse(convert.is_fresh({"Q188025"}, ["freshwater lake"]))
        self.fresh = {"Q1"}
        _, got = self._build([("IJsselmeer", "Q1", square(52, 5, 40)), ("Lake Van", "Q2", square(38, 43, 50))],
                             {}, cls="Alkaline Lake")
        self.assertEqual([got["Q1", 52].key, got["Q2", 38].key], ["lake", "salt_lake"])

    def test_polder_joined_to_the_land(self):
        def rect(x0, y0, x1, y1):
            return [(x0, y0), (x0, y1), (x1, y1), (x1, y0), (x0, y0)]
        def dense(ring, n=20):
            return [(a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n)
                    for a, b in zip(ring, ring[1:]) for k in range(n)] + ring[:1]
        lake = dense(rect(0, 0, 0.6, 0.3))      # open water in the west, 1 km channels round the rest
        polder = dense(rect(0.3, 0.01, 0.59, 0.297)[::-1])
        got = convert.without_polders([lake, polder])
        self.assertEqual(len(got), 1)
        self.assertLess(shapes.signed_area(got[0]), 0)
        self.assertAlmostEqual(geo.ring_area_km2(got[0]), 0.3 * 0.3 * geo.KM_PER_DEG ** 2, delta=30)
        self.assertFalse(geo.point_in_rings(0.45, 0.15, got))
        self.assertTrue(geo.point_in_rings(0.15, 0.15, got))
        for island in (rect(0.3, 0.05, 0.55, 0.25), rect(0.2, 0.002, 0.24, 0.1), rect(0.1, 0.1, 0.5, 0.2)):
            rings = [lake, dense(island[::-1])]
            self.assertIs(convert.without_polders(rings), rings)


class ShapesTest(unittest.TestCase):
    def _obj(self, key, **extra):
        o = convert.Obj(key, "t")
        o.extra.update(extra)
        return o

    def _file(self, *objects):
        data, info = shapes.shapes_bytes(list(objects), b"base", 20261226)
        return shapes.Shapes(data, b"base"), info

    def test_roundtrip_hole_and_missing(self):
        lake = [square(50, 10, 50), list(reversed(square(50.1, 10.1, 10)))]
        sh, info = self._file(self._obj("city"), self._obj("lake", rings=lake), self._obj("city"),
                              self._obj("river", parts=[[(1, 1), (2, 3)], [(2, 3), (3, 3.5)], [(5, 5), (6, 6)]]))
        self.assertEqual((sh.count, sh.objects, sh.created), (2, 4, 20261226))
        self.assertIsNone(sh.get(0))
        self.assertIsNone(sh.get(2))
        g = sh.get(1)
        self.assertEqual([k for k, _ in g["parts"]], [shapes.OUTER, shapes.HOLE])
        self.assertEqual([len(p) for _, p in g["parts"]], [4, 4])      # open rings
        for (x, y), (u, v) in zip(sorted(g["parts"][0][1]), sorted(lake[0][:-1])):
            self.assertAlmostEqual(x, u, delta=0.002)
            self.assertAlmostEqual(y, v, delta=0.002)
        self.assertEqual([(k, len(p)) for k, p in sh.get(3)["parts"]], [(shapes.LINE, 3), (shapes.LINE, 2)])
        self.assertEqual(sh.get(3)["frame"], (1, 1, 6, 6))

    def test_rejects_other_base_and_damage(self):
        data, _ = shapes.shapes_bytes([self._obj("lake", rings=[square(0, 0, 9)])], b"base", 1)
        for raw, base in ((data, b"other"), (data[:-1], b"base"), (b"XXXX" + data[4:], b"base"), (data[:20], b"base")):
            with self.assertRaises(ValueError):
                shapes.Shapes(raw, base)

    def test_antimeridian_joined(self):
        def rect(x0, y0, x1, y1):
            return [(x0, y0), (x0, y1), (x1, y1), (x1, y0), (x0, y0)]
        sh, _ = self._file(self._obj("island", rings=[rect(179, 10, 180, 11), rect(-180, 10, -178.5, 11)]))
        g = sh.get(0)
        self.assertEqual(len(g["parts"]), 1)
        self.assertEqual(g["frame"], (10, 179, 11, 181.5))
        self.assertAlmostEqual(geo.ring_area_km2(g["parts"][0][1]),
                               geo.ring_area_km2(rect(0, 10, 2.5, 11)), delta=300)
        # a side without a counterpart stays, moved next to the rest
        parts = shapes.area_parts([rect(179, 10, 180, 11), rect(-180, 20, -179, 21)])
        self.assertEqual(sorted(min(p[0] for p in r) for _, r in parts), [179, 180])

    def test_antimeridian_halves_drawn_apart(self):
        """No line along 180° when the halves are cut beside it or at different latitudes."""
        def rect(x0, y0, x1, y1):
            return [(x0, y0), (x0, y1), (x1, y1), (x1, y0), (x0, y0)]
        west = rect(172, 51.35, 179.9922, 52.13)
        for east in (rect(-179.9873, 50.9, -170, 51.99), rect(-180, 51.33, -170, 52.15), rect(-180, 51.35, -170, 53)):
            parts = shapes.area_parts([west, east])
            self.assertEqual(len(parts), 1, east)
            ring = parts[0][1]
            for a, b in zip(ring, ring[1:] + ring[:1]):
                on = abs(a[0] - 180) < 0.03 and abs(b[0] - 180) < 0.03
                self.assertFalse(on and abs(a[1] - b[1]) > 0.021, (a, b))
        # sides that hardly face each other are not one shape
        self.assertEqual(len(shapes.area_parts([west, rect(-180, 52.0, -170, 55)])), 2)
        # a shore that merely comes close to the meridian stays where it is
        near = rect(179, 10, 179.99, 10.05)
        self.assertEqual(shapes._to_seam(near, 180.0), near)

    def test_repeats_dropped(self):
        a, b = square(50, 10, 50), square(50.01, 10.01, 48)
        self.assertEqual(len(shapes.area_parts([a, b])), 1)
        line = [(x / 10, 0.0) for x in range(50)]
        again = [(x / 10 + 0.05, 0.001) for x in range(40)]
        self.assertEqual(len(shapes.line_parts([line, again], 0.01)), 1)

    def test_frame_leaves_far_parts_out(self):
        main, near, far = square(46, 0, 800), square(42, 9, 100), square(3, -54, 280)
        for key, want in (("country", 9), ("lake", -50)):
            f = shapes.collect(self._obj(key, rings=[main, near, far]))[1]
            self.assertTrue(f[0] <= want, key)
            self.assertEqual(f[0] > -1, key == "country")
        atolls = [square(i * 5, i * 9, 5) for i in range(8)]
        f = shapes.collect(self._obj("country", rings=atolls))[1]
        self.assertGreater(f[2], 63)

    def test_deviation_within_tolerance(self):
        ring = [(20 + (5 + 0.3 * math.sin(9 * t)) * math.cos(-t), 45 + (3 + 0.2 * math.cos(7 * t)) * math.sin(-t))
                for t in (i * math.pi / 1500 for i in range(3000))]
        full = shapes.collect(self._obj("lake", rings=[ring]))
        sh, _ = self._file(self._obj("lake", rings=[ring]))
        got = sh.get(0)["parts"][0][1]
        self.assertLess(len(got), 300)
        limit = 1.5 * shapes.TOLERANCE_DP * shapes.dp_degrees(full[1])
        m = [(x, shapes.merc_y(y)) for x, y in got]
        for x, y in ring[::7]:
            y = shapes.merc_y(y)
            best = min(_segment(x, y, *a, *b) for a, b in zip(m, m[1:] + m[:1]))
            self.assertLessEqual(best, limit)

    def test_tiny_objects_keep_a_shape(self):
        sh, _ = self._file(self._obj("island", rings=[square(12, 121, 0.05)]))
        self.assertGreaterEqual(len(sh.get(0)["parts"][0][1]), 3)

    def test_shape_found_by_position(self):
        coast, other = square(10, 20, 30), square(10, 21, 200)
        layers = {"ne_10m_land": [({}, ("polygon", [coast, other]))], "ne_10m_minor_islands": []}
        def isl(lat, lon, area):
            o = convert.Obj("island", "wd:island")
            o.points, o.value = [(lat, lon, convert.K_SINGLE | convert.K_ANCHOR)], area
            return o
        fits, wrong, sea = isl(10.1, 20.1, 1000), isl(10.5, 21.5, 20), isl(30, 30, 900)
        shapes.find_shapes(shapes.Polygons(layers.__getitem__), [fits, wrong, sea], {})
        self.assertEqual(fits.extra["shape"][0], coast)
        self.assertNotIn("shape", wrong.extra)       # an islet by a big island is not that island
        self.assertNotIn("shape", sea.extra)


def _segment(x, y, x1, y1, x2, y2):
    dx, dy = x2 - x1, y2 - y1
    t = max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / (dx * dx + dy * dy or 1)))
    return math.hypot(x - x1 - t * dx, y - y1 - t * dy)


if __name__ == "__main__":
    unittest.main()
