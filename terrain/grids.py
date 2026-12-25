"""Global 1′ grids for the converter, decoded once into raw/cache/ (standard library only).

    surface.i16   ETOPO 2022 surface, metres, rounded; as published (lake floors, sea floor)
    geoid.i16     EGM2008 geoid height above WGS 84, centimetres
    class.u8      per cell: 0 ocean, 1 land, 2 lake whose level was put in place of its floor
    land.i16      height of what is under the plane: land, ice top, lake surface; ocean = NODATA

All files are native-endian, row-major, 10800 rows × 21600 columns, row 0 = 90..89°59′ N,
column 0 = 180..179°59′ W, values at cell centres.
"""
import array
import math
import mmap
import multiprocessing as mp
import os
import struct
import zipfile

from geotiff import Tiff

ROWS, COLS = 10800, 21600
NODATA = -32768
OCEAN, LAND, LAKE = 0, 1, 2
# Natural Earth land with a height below this, joined to the ocean through cells like itself, is
# a coastline mismatch (steep coast, fjord), not land. The lowest real coastal polders are -7 m.
COAST_MISMATCH_M = -10


def cell_lat(row):
    return 90 - (row + 0.5) / 60


def cell_lon(col):
    return -180 + (col + 0.5) / 60


# ---- decoding ---------------------------------------------------------------------------------
def _decode(args):
    src, dst, ty, scale = args
    t = Tiff(src)
    low, high = math.inf, -math.inf
    with open(src, "rb") as f, open(dst, "r+b") as o:
        o.seek(ty * t.tile_h * COLS * 2)
        for row in t.tile_row(f, ty):
            low, high = min(low, min(row)), max(high, max(row))
            array.array("h", [round(v * scale) for v in row]).tofile(o)
    return low, high


def decode(src, dst, scale, lowest, highest):
    """GeoTIFF -> int16 file; the value range is checked (nodata -99999 would fail it)."""
    t = Tiff(src)
    if (t.width, t.height) != (COLS, ROWS) or abs(t.lon0 - cell_lon(0)) > 1e-6 \
            or abs(t.lat0 - cell_lat(0)) > 1e-6:
        raise ValueError(f"{src}: unexpected grid {t.width}x{t.height} at {t.lat0}, {t.lon0}")
    tmp = dst + ".tmp"
    with open(tmp, "wb") as f:
        f.truncate(ROWS * COLS * 2)
    with mp.Pool() as pool:
        ranges = pool.map(_decode, [(src, tmp, ty, scale) for ty in range(t.tiles_y)], 1)
    low, high = min(r[0] for r in ranges), max(r[1] for r in ranges)
    if low < lowest or high > highest:
        raise ValueError(f"{src}: values {low}..{high} outside {lowest}..{highest}")
    os.replace(tmp, dst)
    return low, high


class Grid:
    """Memory-mapped int16 grid."""

    def __init__(self, path):
        self.file = open(path, "rb")
        self.map = mmap.mmap(self.file.fileno(), 0, access=mmap.ACCESS_READ)
        self.data = memoryview(self.map).cast("h")

    def row(self, r):
        return self.data[r * COLS:(r + 1) * COLS]


# ---- Natural Earth polygons ---------------------------------------------------------------------
def read_polygons(zip_path):
    """[(name, rings)] of a Natural Earth polygon layer, straight from the zip."""
    with zipfile.ZipFile(zip_path) as z:
        names = z.namelist()
        shp = z.read(next(n for n in names if n.endswith(".shp")))
        dbf = z.read(next(n for n in names if n.endswith(".dbf")))
    count, head, size = struct.unpack("<IHH", dbf[4:12])
    pos, off, field = 1, 32, None
    while dbf[off] != 0x0D:
        if dbf[off:off + 11].split(b"\0")[0].lower() == b"name":
            field = (pos, dbf[off + 16])
        pos += dbf[off + 16]
        off += 32
    out, off = [], 100
    for i in range(count):
        length = struct.unpack(">i", shp[off + 4:off + 8])[0] * 2
        rec = shp[off + 8:off + 8 + length]
        off += 8 + length
        kind = struct.unpack("<i", rec[:4])[0]
        if kind not in (5, 15, 25):
            continue
        parts, points = struct.unpack("<ii", rec[36:44])
        starts = list(struct.unpack(f"<{parts}i", rec[44:44 + 4 * parts])) + [points]
        base = 44 + 4 * parts
        xy = struct.unpack(f"<{2 * points}d", rec[base:base + 16 * points])
        pts = list(zip(xy[0::2], xy[1::2]))
        name = ""
        if field:
            r = head + i * size + field[0]
            name = dbf[r:r + field[1]].decode("utf-8", "replace").strip(" \0")
        out.append((name, [pts[starts[k]:starts[k + 1]] for k in range(parts)]))
    return out


def rasterize(rings):
    """Cells whose centre is inside the rings (even-odd): {row: [(col0, col1), ...]}, col1
    exclusive."""
    cross = {}
    for ring in rings:
        x1, y1 = ring[-1]
        for x2, y2 in ring:
            if y1 != y2:
                (xa, ya), (xb, yb) = ((x1, y1), (x2, y2)) if y1 > y2 else ((x2, y2), (x1, y1))
                # rows with yb < centre latitude <= ya
                r = math.ceil((90 - ya) * 60 - 0.5)
                while r < ROWS and cell_lat(r) > yb:
                    if r >= 0 and cell_lat(r) <= ya:
                        x = xa + (xb - xa) * (cell_lat(r) - ya) / (yb - ya)
                        cross.setdefault(r, []).append(x)
                    r += 1
            x1, y1 = x2, y2
    runs = {}
    for r, xs in cross.items():
        xs.sort()
        spans = []
        for a, b in zip(xs[0::2], xs[1::2]):
            c0 = max(0, math.ceil((a + 180) * 60 - 0.5))
            c1 = min(COLS, math.ceil((b + 180) * 60 - 0.5))
            if c1 > c0:
                spans.append((c0, c1))
        if spans:
            runs[r] = spans
    return runs


# ---- ocean, land, lake surfaces -------------------------------------------------------------------
# ETOPO "surface" holds the lake FLOOR of exactly these waters (checked over all 1200 Natural Earth
# lakes of 20 cells and more); every other big lake is flat at its water level. Level = usual water
# level, whole metres above the EGM2008 geoid. Names as in Natural Earth ne_10m_lakes.
# Checked 2026-12-25 (README, "Water levels"). Gauge = mean of 1918-2025, IGLD 1985, coordinated
# network, Canadian Hydrographic Service; alt. = satellite altimetry referred to EGM2008, mean of
# 1992-2026, NASA/USDA G-REALM (earth.gsfc.nasa.gov/gwm):
#   Superior 183.41 (alt. 182.95), Michigan-Huron 176.45 (alt. 176.43 / 176.12),
#   St. Clair 175.05 (no alt.), Erie 174.18 (alt. 174.33), Ontario 74.77 (alt. 74.79).
#   Baikal: 456-457 allowed in average years (Russian government decree 481 of 2025-04-11, Pacific
#   height system); alt. 456.38. Other sources are lower: DAHITI 455.43, Copernicus DEM 455.0.
LAKE_LEVELS = {
    "Lake Superior": 183, "Whitefish Bay": 183,
    "Lake Michigan": 176, "Lake Huron": 176, "Georgian Bay": 176, "North Channel": 176,
    "Lake Saint Clair": 175, "Lake Erie": 174, "Lake Ontario": 75,
    "Lake Baikal": 456,
}
# The Caspian is a hole in Natural Earth's land, not a lake: non-land cells in this box.
CASPIAN_BOX = (36.0, 48.0, 46.0, 55.5)      # south, north, west, east
# Falling by up to 0.3 m a year, check again in a few years. EGM2008: -28.61 in 2025, -28.62 in
# 2026 (G-REALM, as above). Baltic 1977 system: -29.41 (Kazhydromet, deep-water part, end of 2025).
CASPIAN_LEVEL = -29


def neighbours(i):
    """The eight cells around a cell index (antimeridian wrapped, clipped at the poles)."""
    r, c = divmod(i, COLS)
    for rr in (r - 1, r, r + 1):
        if 0 <= rr < ROWS:
            for cc in (c - 1, c, c + 1):
                if rr != r or cc != c:
                    yield rr * COLS + cc % COLS


def flood_lake(height, cls, cells, level):
    """Put the water level in place of the floor in the lake and up to 2 cells outside its outline
    (the outline is coarser than the data). Higher cells (islands, shore) stay."""
    changed = 0
    todo = cells
    seen = set(cells)
    for ring in range(3):
        wet = []
        for i in todo:
            if height[i] <= level and (ring == 0 or cls[i] == LAND):
                height[i] = level
                cls[i] = LAKE
                changed += 1
                wet.append(i)
        todo = {n for i in wet for n in neighbours(i)} - seen
        seen |= todo
    return changed


def build_land(height, land_polygons, lake_polygons, report=lambda *a: None):
    """height: array('h') of the whole grid (changed in place to land.i16) -> class bytearray."""
    cls = bytearray(ROWS * COLS)
    for _, rings in land_polygons:
        for r, spans in rasterize(rings).items():
            for a, b in spans:
                cls[r * COLS + a:r * COLS + b] = bytes([LAND]) * (b - a)

    # Caspian Sea
    south, north, west, east = CASPIAN_BOX
    cells = {r * COLS + c
             for r in range(round((90 - north) * 60), round((90 - south) * 60))
             for c in range(round((west + 180) * 60), round((east + 180) * 60))
             if cls[r * COLS + c] == OCEAN}
    report("Caspian Sea", CASPIAN_LEVEL, flood_lake(height, cls, cells, CASPIAN_LEVEL))
    for i in cells:                         # islands and shoals: land, never ocean
        if cls[i] == OCEAN:
            cls[i] = LAND

    # Lakes with a floor instead of a surface
    lagoons = lagoon_cells = 0
    for name, rings in lake_polygons:
        cells = {r * COLS + c for r, spans in rasterize(rings).items()
                 for a, b in spans for c in range(a, b)}
        if not cells:
            continue
        level = LAKE_LEVELS.get(name)
        if level is not None:
            report(name, level, flood_lake(height, cls, cells, level))
        elif sum(height[i] < COAST_MISMATCH_M for i in cells) * 5 >= len(cells):
            # Coastal lagoon with interpolated "bathymetry" (Lagoa Mirim -346 m): its shore is at
            # sea level. Real depressions (Dead Sea, Salton Sea) have a low shore and are kept.
            shore = sorted(height[n] for n in {n for i in cells for n in neighbours(i)} - cells
                           if cls[n] == LAND)
            if shore and -9 <= shore[len(shore) // 4] <= 10:
                lagoons += 1
                lagoon_cells += flood_lake(height, cls, cells, 0)
    report("coastal lagoons", lagoons, lagoon_cells)

    # Anything above the water outside Natural Earth's land: small islands, ice shelves
    raised = 0
    for i in range(ROWS):
        base = i * COLS
        if cls.count(OCEAN, base, base + COLS):
            for c, h in enumerate(height[base:base + COLS], base):
                if h > 0 and cls[c] == OCEAN:
                    cls[c] = LAND
                    raised += 1
    report("land outside Natural Earth", "", raised)

    # Natural Earth land that is really sea floor next to the ocean
    low = {i for i in range(ROWS * COLS) if height[i] < COAST_MISMATCH_M and cls[i] == LAND}
    todo = [i for i in low if any(cls[n] == OCEAN for n in neighbours(i))]
    sunk = 0
    while todo:
        i = todo.pop()
        if cls[i] == LAND:
            cls[i] = OCEAN
            sunk += 1
            todo.extend(n for n in neighbours(i) if n in low and cls[n] == LAND)
    report("sea floor inside Natural Earth land", "", sunk)

    for r in range(ROWS):
        base = r * COLS
        if cls.count(OCEAN, base, base + COLS):
            height[base:base + COLS] = array.array(
                "h", [h if k else NODATA
                      for h, k in zip(height[base:base + COLS], cls[base:base + COLS])])
    return cls


def prepare(raw, cache, log):
    """Build the cache files that do not exist yet."""
    os.makedirs(cache, exist_ok=True)
    etopo = os.path.join(raw, "etopo2022", "60s", "ETOPO_2022_v1_60s_N90W180_%s.tif")
    ne = os.path.join(raw, "naturalearth", "5.1.2", "ne_10m_%s.zip")
    path = {n: os.path.join(cache, n) for n in ("surface.i16", "geoid.i16", "land.i16", "class.u8")}
    if not os.path.exists(path["surface.i16"]):
        log("surface range", decode(etopo % "surface", path["surface.i16"], 1, -11100, 8900))
    if not os.path.exists(path["geoid.i16"]):
        log("geoid range", decode(etopo % "geoid", path["geoid.i16"], 100, -110, 90))
    if not (os.path.exists(path["land.i16"]) and os.path.exists(path["class.u8"])):
        height = array.array("h")
        with open(path["surface.i16"], "rb") as f:
            height.fromfile(f, ROWS * COLS)
        cls = build_land(height, read_polygons(ne % "land"), read_polygons(ne % "lakes"),
                         lambda *a: log("  ", *a))
        with open(path["class.u8"], "wb") as f:
            f.write(cls)
        with open(path["land.i16"], "wb") as f:
            height.tofile(f)
    return path
