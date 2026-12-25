#!/usr/bin/env python3
"""python3 -I test_convert.py — unit tests on synthetic grids, no downloads needed."""
import array
import math
import os
import random
import struct
import sys
import tempfile
import unittest
import zlib

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import convert  # noqa: E402
import geotiff  # noqa: E402
import grids  # noqa: E402
import read_terrain as rt  # noqa: E402

N = rt.NODATA


class FakeGrid:
    """Grid whose cell value is f(row, col)."""

    def __init__(self, f):
        self.f = f
        self.cache = {}

    def row(self, r):
        if r not in self.cache:
            self.cache[r] = memoryview(array.array("h", [self.f(r, c) for c in range(grids.COLS)]))
        return self.cache[r]


def world_section(kind, rows, step, unit, masked, node=False):
    half = 0 if node else step // 2
    head, payload = convert.section(kind, rows, -90 * 3600 + half, -180 * 3600 + half, step, unit,
                                    masked)
    return rt.Section(rt.SECTION.unpack(head), payload)


class Encoding(unittest.TestCase):
    def check(self, rows, masked):
        out = rt.decode_grid(convert.encode_grid(rows, masked), len(rows), len(rows[0]), masked)
        self.assertEqual(list(out), [v for r in rows for v in r])

    def test_round_trip(self):
        rnd = random.Random(1)
        self.check([[rnd.randint(-430, 8850) for _ in range(37)] for _ in range(23)], False)
        self.check([[rnd.choice((N, N, rnd.randint(-430, 8850))) for _ in range(300)]
                    for _ in range(40)], True)

    def test_mask_extremes(self):
        self.check([[N] * 5, [1] * 5, [N, 2, N, 3, N], [3, N, N, N, 4]], True)
        self.check([[N] * 300, [7] * 300], True)

    def test_extreme_residuals(self):
        self.check([[-12000, 9000, -12000], [9000, -12000, 9000]], False)

    def test_nodata_needs_mask(self):
        with self.assertRaises(ValueError):
            convert.encode_grid([[1, N]], False)

    def test_corrupt(self):
        p = convert.encode_grid([[1, 2], [3, 4]], False)
        with self.assertRaises(rt.FormatError):
            rt.decode_grid(p[:-1], 2, 2, False)

    def test_file(self):
        s = convert.section(rt.LAND, [[1, N], [2, 3]], 0, 0, 60, 100, True)
        unknown = convert.section(99, [[5]], 0, 0, 60, 100, False)
        data = convert.build_file(rt.KIND_TILE, 20261225, -10, 170, [unknown, s])
        head, sections = rt.parse(data)
        self.assertEqual(head, {"kind": 2, "created": 20261225, "lat": -10, "lon": 170})
        self.assertEqual(list(sections), [rt.LAND])
        self.assertEqual(list(sections[rt.LAND].values), [1, N, 2, 3])
        for bad in (b"XXXX" + data[4:], data[:-1], data + b"\0", data[:4] + b"\0\2" + data[6:]):
            with self.assertRaises(rt.FormatError):
                rt.parse(bad)


class Interpolation(unittest.TestCase):
    STEP = 2 * 3600                              # 2° world grid, 90 × 180

    def world(self, f, masked=False):
        rows = [[f(-89 + 2 * r, -179 + 2 * c) for c in range(180)] for r in range(90)]
        return world_section(rt.LAND, rows, self.STEP, 100, masked)

    def test_exact_at_centres_and_linear_between(self):
        s = self.world(lambda lat, lon: 10 * lat)
        self.assertAlmostEqual(s.bilinear(11, 21), 110)
        for lat in (-88.5, -3.25, 0, 47.1):
            self.assertAlmostEqual(s.bilinear(lat, 33.3), 10 * lat, places=6)

    def test_antimeridian(self):
        s = self.world(lambda lat, lon: 100 if lon == 179 else 300 if lon == -179 else 0)
        self.assertAlmostEqual(s.bilinear(1, 180), 200)
        self.assertAlmostEqual(s.bilinear(1, -180), 200)
        self.assertAlmostEqual(s.bilinear(1, 179.5), 150)
        self.assertAlmostEqual(s.bilinear(1, -179.5), 250)

    def test_poles(self):
        # over the pole the neighbour is the cell on the opposite meridian
        s = self.world(lambda lat, lon: 100 if lon < 0 else 300)
        self.assertAlmostEqual(s.bilinear(90, 91), 200)
        self.assertAlmostEqual(s.bilinear(-90, 91), 200)
        self.assertAlmostEqual(s.bilinear(89.5, 91), 250)

    def test_node_grid_poles(self):
        rows = [[r] * 360 for r in range(181)]
        s = world_section(rt.GEOID, rows, 3600, 10, False, node=True)
        self.assertAlmostEqual(s.bilinear(90, 0), 18.0)
        self.assertAlmostEqual(s.bilinear(-90, 179.99), 0.0)
        self.assertAlmostEqual(s.bilinear(0.5, -180), 9.05)

    def test_mask(self):
        s = self.world(lambda lat, lon: N if lon > 0 else 100, masked=True)
        self.assertAlmostEqual(s.bilinear(1, 0, masked_as=0), 50)
        self.assertAlmostEqual(s.bilinear(1, 0), 100)
        self.assertIsNone(s.bilinear(1, 50))
        self.assertEqual(s.nearest(1, 0.5), N)


class Converting(unittest.TestCase):
    def test_land5(self):
        g = FakeGrid(lambda r, c: N if c < 5 else (r * 10 if c < 10 else (-3 if c < 12 else N)))
        mean, top = convert.land5_rows(g, [0])[0]
        self.assertEqual(list(mean[:4]), [N, 20, round(-3 * 10 / 25), N])
        self.assertEqual(list(top[:4]), [N, 40, 0, N])

    def test_depth10_error(self):
        surface = FakeGrid(lambda r, c: -(c % 7000))
        land = FakeGrid(lambda r, c: 5 if c < 10 else N)
        row = convert.depth10_rows(surface, land, [0])[0]
        self.assertEqual(row[0], N)
        for i in range(1, 2160):
            v = [(c % 7000) for c in range(i * 10, i * 10 + 10)]
            self.assertLessEqual(abs(row[i] * 100 - sum(v) / 10), 50)

    def test_geoid_error(self):
        def f(r, c):                       # smooth, periodic, centimetres
            return round(3000 * math.sin(math.radians(grids.cell_lat(r)))
                         + 2000 * math.cos(math.radians(grids.cell_lat(r)))
                         * math.cos(math.radians(grids.cell_lon(c))))
        rows = convert.geoid_nodes(FakeGrid(f), 10)
        self.assertEqual((len(rows), len(rows[0])), (19, 36))
        for i, row in enumerate(rows):
            for j, v in enumerate(row):
                lat, lon = math.radians(-90 + 10 * i), math.radians(-180 + 10 * j)
                want = 30 * math.sin(lat) + 20 * math.cos(lat) * math.cos(lon)
                self.assertLessEqual(abs(v / 10 - want), 0.07)

    def test_tile_edges(self):
        g = FakeGrid(lambda r, c: r % 100 * 100 + c % 100)
        rows = convert.tile_rows(g, 80, 170)         # pole and antimeridian
        self.assertEqual((len(rows), len(rows[0])), (602, 602))
        self.assertEqual(rows[1][1], g.row(599)[21000])
        self.assertEqual(rows[600][601], g.row(0)[0])            # east of 180°
        self.assertEqual(rows[601][1], g.row(0)[21000 - 10800])  # beyond the pole
        rows = convert.tile_rows(g, -90, -180)
        self.assertEqual(rows[0][1], g.row(10799)[10800])
        self.assertEqual(rows[1][0], g.row(10799)[21599])

    def test_terrain(self):
        """Whole path: files on disk, tile against base, continuity over a tile edge."""
        def f(r, c):
            return N if c >= 10800 + 600 else 1000 + c - 10800
        g = FakeGrid(f)
        with tempfile.TemporaryDirectory() as d:
            land = [[500] * 36 for _ in range(18)]
            depth = [[40] * 36 for _ in range(18)]
            geoid = [[-105] * 36 for _ in range(19)]
            s = 36000
            base = convert.build_file(rt.KIND_BASE, 1, -90, -180, [
                convert.section(rt.LAND, land, -85 * 3600, -175 * 3600, s, 100, True),
                convert.section(rt.DEPTH, depth, -85 * 3600, -175 * 3600, s, 10000, True),
                convert.section(rt.GEOID, geoid, -90 * 3600, -180 * 3600, s, 10, False)])
            with open(os.path.join(d, "terrain-base.bin.gz"), "wb") as o:
                o.write(convert.compress(base))
            for lon in (0, 10):
                sec = convert.section(rt.LAND, convert.tile_rows(g, 0, lon), -30, lon * 3600 - 30,
                                      60, 100, True)
                with open(os.path.join(d, rt.tile_name(0, lon)), "wb") as o:
                    o.write(convert.compress(convert.build_file(rt.KIND_TILE, 1, 0, lon, [sec])))
            t = rt.Terrain(d)
            self.assertAlmostEqual(t.elevation(5, 5), 1000 + 299.5, places=6)
            self.assertAlmostEqual(t.elevation(5, 9.99999), t.elevation(5, 10.00001), delta=2)
            self.assertAlmostEqual(t.elevation(5, 10), 1599 / 2, places=6)
            self.assertAlmostEqual(t.elevation(5, 25), 500)                   # no tile: base
            self.assertAlmostEqual(t.geoid(5, 5), -10.5)
            self.assertAlmostEqual(t.height_above_ground(5, 15, 100), 110.5)
            self.assertAlmostEqual(t.depth(5, 15), 4000)
            self.assertIsNone(t.depth(5, 5))
            self.assertAlmostEqual(rt.Terrain(d, detailed=False).elevation(5, 5), 500)

    def test_names(self):
        self.assertEqual(rt.tile_name(*rt.tile_corner(-0.1, -0.1)), "S10W010.bin.gz")
        self.assertEqual(rt.tile_name(*rt.tile_corner(90, 180)), "N80W180.bin.gz")
        self.assertEqual(rt.tile_name(*rt.tile_corner(27.9, 86.9)), "N20E080.bin.gz")


class Sources(unittest.TestCase):
    def test_predictor(self):
        rnd = random.Random(2)
        v = [struct.unpack("<f", struct.pack("<f", rnd.uniform(-11000, 8800)))[0]
             for _ in range(256)]
        for p in (1, 3):
            self.assertEqual(list(geotiff.decode_row(geotiff.encode_row(v, p), p)), v)

    def write_tiff(self, path, point, lon, lat):
        """20 × 12 cells in 16 × 16 tiles, value = 100·row + col."""
        blocks = [zlib.compress(b"".join(
            geotiff.encode_row([100 * r + c for c in range(x, x + 16)]) for r in range(16)))
            for x in (0, 16)]
        keys = (1, 1, 0, 1, 1025, 0, 1, 2 if point else 1)
        tags = [(256, 3, (20,)), (257, 3, (12,)), (258, 3, (32,)), (259, 3, (8,)), (277, 3, (1,)),
                (317, 3, (3,)), (322, 3, (16,)), (323, 3, (16,)), (324, 4, (8, 8 + len(blocks[0]))),
                (325, 4, tuple(map(len, blocks))), (339, 3, (3,)), (33550, 12, (0.5, 0.5, 0.0)),
                (33922, 12, (0.0, 0.0, 0.0, lon, lat, 0.0)), (34735, 3, keys)]
        ifd = 8 + sum(map(len, blocks))
        extra, table = b"", b""
        for tag, typ, v in tags:
            raw = struct.pack(f"<{len(v)}{geotiff._CODES[typ]}", *v)
            if len(raw) > 4:
                off = ifd + 2 + 12 * len(tags) + 4 + len(extra)
                extra += raw
                raw = struct.pack("<I", off)
            table += struct.pack("<HHI", tag, typ, len(v)) + raw.ljust(4, b"\0")
        with open(path, "wb") as f:
            f.write(b"II*\0" + struct.pack("<I", ifd) + b"".join(blocks)
                    + struct.pack("<H", len(tags)) + table + b"\0" * 4 + extra)

    def test_tiff(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.tif")
            for point, lon, lat in ((False, 10.0, 50.0), (True, 10.25, 49.75)):
                self.write_tiff(p, point, lon, lat)
                t = geotiff.Tiff(p)
                self.assertEqual((t.lon0, t.lat0), (10.25, 49.75))
                with open(p, "rb") as f:
                    rows = t.tile_row(f, 0)
                self.assertEqual([list(r) for r in rows],
                                 [[100 * r + c for c in range(20)] for r in range(12)])

    def test_rasterize(self):
        # 10..11° E, 50..51° N with a hole
        outer = [(10, 50), (10, 51), (11, 51), (11, 50)]
        hole = [(10.25, 50.25), (10.75, 50.25), (10.75, 50.75), (10.25, 50.75)]
        runs = grids.rasterize([outer, hole])
        self.assertEqual((min(runs), max(runs)), (39 * 60, 40 * 60 - 1))
        self.assertEqual(sum(b - a for s in runs.values() for a, b in s), 3600 - 900)
        self.assertEqual(runs[39 * 60], [(190 * 60, 191 * 60)])

    def test_flood_lake(self):
        height = array.array("h", [500]) * (20 * grids.COLS)
        cls = bytearray([grids.LAND]) * (20 * grids.COLS)
        old, grids.ROWS = grids.ROWS, 20
        try:
            def at(r, c):
                return r * grids.COLS + c % grids.COLS
            cells = {at(r, c) for r in range(8, 12) for c in range(-3, 3)}   # over 180°
            for i in cells | {at(9, 3), at(9, 4), at(9, 5)}:
                height[i] = -900
            height[at(10, 0)] = 600                                          # an island
            grids.flood_lake(height, cls, cells, 456)
        finally:
            grids.ROWS = old
        self.assertEqual(height[at(9, -3)], 456)
        self.assertEqual((height[at(10, 0)], cls[at(10, 0)]), (600, grids.LAND))
        self.assertEqual([height[at(9, c)] for c in (3, 4, 5)], [456, 456, -900])
        self.assertEqual(height[at(15, 0)], 500)


if __name__ == "__main__":
    unittest.main()
