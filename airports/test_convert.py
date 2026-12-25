#!/usr/bin/env python3
"""python3 -I test_convert.py — unit tests on synthetic zones, no downloads needed."""
import contextlib
import gzip
import io
import json
import os
import random
import sys
import tempfile
import unittest
from array import array
from unittest import mock

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import check_out  # noqa: E402
import convert  # noqa: E402
import fallback  # noqa: E402
import fetch  # noqa: E402
import read_zones  # noqa: E402
import zones as Z  # noqa: E402


def ring(*points):
    pts = list(points) + [points[0]]
    return array("i", [round(x * Z.U) for x, _ in pts]), array("i", [round(y * Z.U) for _, y in pts])


def box(w, s, e, n):
    return ring((w, s), (e, s), (e, n), (w, n))


def at(lon, lat):
    return round(lon * Z.U), round(lat * Z.U)


def world():
    """Two neighbours, a hole filled by a third, a dot, a zone inside a larger one, one at the antimeridian."""
    zs = [
        Z.Zone("Asia/Tokyo", [box(0, 0, 10, 10), box(4, 4, 6, 6)]),
        Z.Zone("Asia/Seoul", [box(10, 0, 20, 10)]),
        Z.Zone("Europe/Kyiv", [box(4, 4, 6, 6)]),
        Z.Zone("Europe/Vatican", [box(30.001, 5.001, 30.004, 5.004)]),
        Z.Zone("Asia/Urumqi", [box(12, 2, 14, 4)]),
        Z.Zone("Pacific/Fiji", [box(175, -20, 180, -15), box(-180, -20, -178, -15)]),
    ]
    Z.set_areas(zs)
    return zs, Z.precedence(zs)


class Polygons(unittest.TestCase):
    def test_locate_with_holes_overlap_and_vertices(self):
        zs, _ = world()
        ids = [[zs[i].tzid for i in f] for f in Z.locate(
            zs, [at(1, 1), at(5, 5), at(13, 3), at(25, 5), at(179.9, -16), at(-179.9, -16), at(1, 4), at(30.002, 5.002)])]
        self.assertEqual(ids, [["Asia/Tokyo"], ["Europe/Kyiv"], ["Asia/Seoul", "Asia/Urumqi"], [], ["Pacific/Fiji"],
                               ["Pacific/Fiji"], ["Asia/Tokyo"], ["Europe/Vatican"]])

    def test_same_as_a_plain_even_odd_test(self):
        rnd = random.Random(3)
        star = Z.Zone("A/B", [ring(*[(rnd.uniform(-5, 5), rnd.uniform(-5, 5)) for _ in range(25)])])
        pts = [at(rnd.uniform(-6, 6), rnd.uniform(-6, 6)) for _ in range(500)]

        def plain(x, y):
            odd = False
            for xs, ys in star.rings:
                for i in range(1, len(xs)):
                    if (ys[i] > y) != (ys[i - 1] > y) and xs[i - 1] + (y - ys[i - 1]) * (xs[i] - xs[i - 1]) / (ys[i] - ys[i - 1]) <= x:
                        odd = not odd
            return odd
        self.assertEqual([bool(f) for f in Z.locate([star], pts)], [plain(*p) for p in pts])

    def test_larger_zone_wins_an_overlap(self):
        zs, rank = world()
        a, notes = convert.assign_airports(zs, rank, [("XX", *at(13, 3), {"name": "X"})])
        self.assertEqual(zs[a["XX"]].tzid, "Asia/Seoul")
        self.assertIn("also in Asia/Urumqi", notes[0])

    def test_nearest_zone_within_the_limit(self):
        zs, rank = world()
        a, notes = convert.assign_airports(zs, rank, [
            ("NEAR", *at(5, 10.1), {}), ("FAR", *at(5, 12), {}), ("DATELINE", *at(-177.9, -16), {}), ("LEFT", *at(174.8, -16), {})])
        self.assertEqual({k: zs[v].tzid for k, v in a.items()}, {"NEAR": "Asia/Tokyo", "DATELINE": "Pacific/Fiji", "LEFT": "Pacific/Fiji"})
        self.assertIn("nearest: NEAR", notes[0])
        self.assertIn("11.1 km", notes[0])
        self.assertIn("NO ZONE", notes[1])

    def test_nearest_across_the_antimeridian(self):
        zs = [Z.Zone("A/B", [box(170, 0, 179.95, 10)])]
        self.assertAlmostEqual(Z.nearest(zs, *at(-179.95, 5), 50)[1], 0.1 * 111.195, delta=0.1)

    def test_override(self):
        zs = [Z.Zone("Australia/Brisbane", [box(0, 1, 1, 2)]), Z.Zone("Australia/Sydney", [box(0, 0, 1, 1)])]
        Z.set_areas(zs)
        a, notes = convert.assign_airports(zs, Z.precedence(zs), [("YBCG", *at(0.5, 0.99), {})])
        self.assertEqual(zs[a["YBCG"]].tzid, "Australia/Brisbane")
        self.assertEqual(len(notes), 1)

    def test_geojson_feature_by_feature(self):
        square = [[0, 0], [1, 0], [1, 1], [0, 0]]
        text = '{"type":"FeatureCollection","features":[' + ",".join(json.dumps(
            {"type": "Feature", "properties": {"tzid": t}, "geometry": {"type": k, "coordinates": c}}, separators=(",", ":"))
            for t, k, c in (("B/B", "Polygon", [square]), ("A/A", "MultiPolygon", [[square], [square, square]]))) + "]}"
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.json")
            with open(p, "w") as f:
                f.write(text)
            self.assertEqual([(z.tzid, len(z.rings)) for z in Z.load(p)], [("A/A", 3), ("B/B", 1)])


class Map(unittest.TestCase):
    def setUp(self):
        self.zones, self.rank = world()
        self.ids = [z.tzid for z in self.zones]
        self.subst = {i: "Europe/Kiev" if i == "Europe/Kyiv" else "" for i in self.ids}

    def build(self, n):
        rows = convert.raster(self.zones, self.rank, n)
        return rows, read_zones.ZoneMap(convert.encode_map(self.ids, self.subst, rows, n))

    def test_round_trip(self):
        rows, m = self.build(10)
        self.assertEqual([e for r in rows for _, e in r], [e for r in m.ends for e in r])
        for lat, lon, z in ((1, 1, "Asia/Tokyo"), (5, 5, "Europe/Kyiv"), (3, 13, "Asia/Seoul"), (-16, 179.99, "Pacific/Fiji"),
                            (-16, -179.99, "Pacific/Fiji"), (-16, 180, "Pacific/Fiji"), (-16, -180, "Pacific/Fiji"), (5.002, 30.002, "Europe/Vatican")):
            self.assertEqual(m.at(lat, lon), z)
        self.assertEqual(dict(m.zones)["Europe/Kyiv"], "Europe/Kiev")
        self.assertNotIn("Asia/Urumqi", dict(m.zones))

    def test_random_rows(self):
        rnd = random.Random(5)
        rows = []
        for _ in range(180 * 2):
            ends = sorted(rnd.sample(range(1, 720), rnd.randint(0, 20))) + [720]
            row = []
            for e in ends:
                row.append([rnd.choice([v for v in range(7) if not row or v != row[-1][0]]), e])
            rows.append(row)
        m = read_zones.ZoneMap(convert.encode_map(self.ids, self.subst, rows, 2))
        self.assertEqual([[e for _, e in r] for r in rows], m.ends)

    def test_broken_files(self):
        raw = convert.encode_map(self.ids, self.subst, convert.raster(self.zones, self.rank, 2), 2)
        for bad in (raw[:-1], raw + b"\0", b"X" + raw[1:], raw[:4] + b"\2" + raw[5:]):
            with self.assertRaises(ValueError):
                read_zones.ZoneMap(bad)

    def test_nautical(self):
        self.assertEqual([read_zones.nautical(x) for x in (0, 7.4, 7.6, -7.6, 180, -180, 179)],
                         ["Etc/GMT", "Etc/GMT", "Etc/GMT-1", "Etc/GMT+1", "Etc/GMT-12", "Etc/GMT+12", "Etc/GMT-12"])

    def test_difference_by_area(self):
        _, a = self.build(10)
        self.assertEqual(check_out.map_difference(a, a), 0)
        self.zones[1] = Z.Zone("Asia/Seoul", [box(10, 0, 15, 10)])
        _, b = self.build(10)
        self.assertAlmostEqual(check_out.map_difference(a, b), 50 / (200 + 7 * 5), delta=0.01)


class Substitutes(unittest.TestCase):
    def test_old_new_and_renamed(self):
        points = {"America/Denver": (-105, 40), "America/Boise": (-116, 43), "America/Phoenix": (-112, 33),
                  "America/Ciudad_Juarez": (-106.5, 31.7), "Europe/Kyiv": (30, 50), "Australia/Eucla": (128, -31)}
        s = fallback.substitutes(points, 2026, {"America/Denver", "America/Boise", "America/Phoenix"})
        self.assertEqual(s, {"America/Denver": "", "America/Boise": "", "America/Phoenix": "", "America/Ciudad_Juarez": "America/Denver",
                             "Europe/Kyiv": "Europe/Kiev", "Australia/Eucla": ""})

    def test_established_list(self):
        ids = fallback.established()
        self.assertIn("Europe/Berlin", ids)
        self.assertFalse(ids & set(fallback.RENAMED))


class Release(unittest.TestCase):
    def test_latest_release(self):
        sha = "ab" * 32
        ok = {"tag_name": "2027a", "assets": [{"name": "other.zip"}, {"name": fetch.ASSET, "digest": "sha256:" + sha}]}
        self.assertEqual(fetch.parse_latest(ok), ("2027a", sha))
        for bad in ({"tag_name": "../x", "assets": ok["assets"]}, {"tag_name": "2027a", "assets": []},
                    {"tag_name": "2027a", "assets": [{"name": fetch.ASSET, "digest": None}]}):
            with self.assertRaises(ValueError):
                fetch.parse_latest(bad)

    def test_download_checks_the_sum(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "r", "x.zip")
            with mock.patch.object(fetch, "get", lambda url: io.BytesIO(b"data")):
                with self.assertRaises(ValueError):
                    fetch.download("u", p, "0" * 64)
                self.assertEqual(os.listdir(os.path.dirname(p)), [])
                fetch.download("u", p, "3a6eb0790f39ac87c94f3856b2dd2c5d110e6811602261a9a923d3bb23adc8b7")
                self.assertTrue(os.path.exists(p))

    def test_same_input_same_files(self):
        zs, _ = world()
        airports = [("AA", *at(1, 1), {}), ("BB", *at(5, 5), {}), ("CC", *at(2, 2), {})]
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()):
            m = [convert.build(zs, airports, os.path.join(d, k), "2026f", "0" * 64, "2026-12-25T12:00Z", 10) for k in "ab"]
            self.assertEqual(m[0], m[1])
            with open(os.path.join(d, "a", convert.AIRPORT_FILE)) as f:
                self.assertEqual(f.read(), "Asia/Tokyo\t\tAA CC\nEurope/Kyiv\tEurope/Kiev\tBB\n")
            self.assertEqual(read_zones.read_airports(os.path.join(d, "a", convert.AIRPORT_FILE))["BB"], ("Europe/Kyiv", "Europe/Kiev"))
            with open(os.path.join(d, "a", convert.MAP_FILE), "rb") as f:
                self.assertEqual(len(gzip.decompress(f.read())), m[0]["files"][1]["rawBytes"])


if __name__ == "__main__":
    unittest.main()
