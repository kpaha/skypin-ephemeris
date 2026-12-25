#!/usr/bin/env python3
"""Reference reader of the SkyPin terrain files (FORMAT.md). Python 3 standard library only.

    python3 -I read_terrain.py <folder> <lat> <lon> [ellipsoidal height, m]

    t = Terrain("raw/out")
    t.elevation(lat, lon)      metres above mean sea level (EGM2008) of what is under the plane:
                               land, ice top, lake surface; 0 over the ocean
    t.is_ocean(lat, lon)
    t.depth(lat, lon)          ocean depth, metres (100 m steps in the data), None over land
    t.geoid(lat, lon)          EGM2008 geoid above the WGS 84 ellipsoid, metres
    t.height_above_ground(lat, lon, h)   h = height above the ellipsoid (what GNSS gives)
    t.height_above_sea(lat, lon, h)

Detailed tiles are used where the folder has them, the base file elsewhere (or detailed=False).
"""
import array
import gzip
import math
import os
import struct
import sys

MAGIC = b"SKYT"
VERSION = 1
KIND_BASE, KIND_TILE = 1, 2
LAND, DEPTH, GEOID = 1, 2, 3        # section types
NODATA = -32768
HEADER = struct.Struct(">4sHHIHhhI10x")          # 32 bytes
SECTION = struct.Struct(">HHHHiiHHII4x")        # 32 bytes, see FORMAT.md
FLAG_MASK = 1
WORLD = 360 * 3600                               # arc seconds


class FormatError(ValueError):
    pass


def median_predict(left, up, up_left):
    """LOCO-I / JPEG-LS median edge predictor."""
    if up_left >= max(left, up):
        return min(left, up)
    if up_left <= min(left, up):
        return max(left, up)
    return left + up - up_left


def decode_grid(payload, rows, cols, masked):
    """Section payload -> array('h') of rows × cols, NODATA where masked out."""
    out = array.array("h", [NODATA]) * (rows * cols)
    pos = 0
    spans = []
    if masked:
        for r in range(rows):
            c, valid, row = 0, False, []
            while c < cols:
                n = shift = 0
                while True:
                    b = payload[pos]
                    pos += 1
                    n |= (b & 127) << shift
                    shift += 7
                    if b < 128:
                        break
                if valid:
                    row.append((c, c + n))
                c += n
                valid = not valid
            if c != cols:
                raise FormatError("bad run lengths")
            spans.append(row)
    else:
        spans = [[(0, cols)]] * rows
    count = sum(b - a for row in spans for a, b in row)
    if len(payload) != pos + 2 * count:
        raise FormatError("bad payload size")
    low, high = pos, pos + count
    up = [0] * cols                 # previous row, masked cells as 0
    i = 0
    for r in range(rows):
        cur = [0] * cols
        base = r * cols
        for a, b in spans[r]:
            left = cur[a - 1] if a else 0
            for c in range(a, b):
                z = payload[low + i] | payload[high + i] << 8
                i += 1
                v = median_predict(left, up[c], up[c - 1] if c else 0) + ((z >> 1) ^ -(z & 1))
                cur[c] = out[base + c] = left = v
        up = cur
    return out


class Section:
    """One grid. Row 0 is the southernmost, column 0 the westernmost; values at cell centres."""

    def __init__(self, head, payload):
        (self.type, flags, self.rows, self.cols, self.south, self.west, self.step, self.unit,
         size, _) = head
        self.masked = bool(flags & FLAG_MASK)
        self.scale = self.unit / 100                      # unit is in centimetres
        self.values = decode_grid(payload, self.rows, self.cols, self.masked)
        self.wraps = self.cols * self.step == WORLD

    def cell(self, r, c):
        """Raw value; over a pole or the antimeridian for a world grid, clamped for a tile."""
        if self.wraps:
            if r < 0:
                r, c = -1 - r, c + self.cols // 2
            elif r >= self.rows:
                r, c = 2 * self.rows - 1 - r, c + self.cols // 2
            c %= self.cols
        else:
            r = min(max(r, 0), self.rows - 1)
            c = min(max(c, 0), self.cols - 1)
        return self.values[r * self.cols + c]

    def _position(self, lat, lon):
        """Fractional row and column."""
        x = lon * 3600 - self.west
        if self.wraps:
            x %= WORLD
        return (lat * 3600 - self.south) / self.step, x / self.step

    def nearest(self, lat, lon):
        y, x = self._position(lat, lon)
        return self.cell(math.floor(y + 0.5), math.floor(x + 0.5))

    def bilinear(self, lat, lon, masked_as=None):
        """Interpolated value in metres. Masked cells count as `masked_as`, or are left out (the
        weights of the others are scaled up; None if all four are masked)."""
        y, x = self._position(lat, lon)
        r, c = math.floor(y), math.floor(x)
        fy, fx = y - r, x - c
        total = weight = 0.0
        for dr, dc, w in ((0, 0, (1 - fy) * (1 - fx)), (0, 1, (1 - fy) * fx),
                          (1, 0, fy * (1 - fx)), (1, 1, fy * fx)):
            if w == 0:
                continue
            v = self.cell(r + dr, c + dc)
            if v == NODATA:
                if masked_as is None:
                    continue
                v = masked_as
            total += w * v
            weight += w
        return total / weight * self.scale if weight else None


def parse(data):
    """Decompressed file -> (header dict, {section type: Section}). Unknown sections skipped."""
    if len(data) < HEADER.size:
        raise FormatError("short file")
    magic, version, kind, created, count, lat, lon, size = HEADER.unpack_from(data)
    if magic != MAGIC or version != VERSION or kind not in (KIND_BASE, KIND_TILE):
        raise FormatError("not a terrain file of this version")
    if size != len(data):
        raise FormatError("size mismatch")
    pos = HEADER.size + count * SECTION.size
    sections = {}
    for i in range(count):
        head = SECTION.unpack_from(data, HEADER.size + i * SECTION.size)
        if head[0] in (LAND, DEPTH, GEOID):
            sections[head[0]] = Section(head, data[pos:pos + head[8]])
        pos += head[8]
    if pos != size:
        raise FormatError("size mismatch")
    return {"kind": kind, "created": created, "lat": lat, "lon": lon}, sections


def load(path):
    with gzip.open(path, "rb") as f:
        return parse(f.read())


def normalize(lat, lon):
    if not (-90 <= lat <= 90):
        raise ValueError("latitude")
    return lat, (lon + 180) % 360 - 180


def tile_corner(lat, lon):
    lat, lon = normalize(lat, lon)
    return min(math.floor(lat / 10) * 10, 80), math.floor(lon / 10) * 10


def tile_name(lat, lon):
    """File name of the tile with this south-west corner."""
    return (f"{'S' if lat < 0 else 'N'}{abs(lat):02d}"
            f"{'W' if lon < 0 else 'E'}{abs(lon):03d}.bin.gz")


class Terrain:
    def __init__(self, folder, detailed=True):
        self.folder = folder
        self.detailed = detailed
        self.base = load(os.path.join(folder, "terrain-base.bin.gz"))[1]
        self.tiles = {}

    def _land(self, lat, lon):
        if self.detailed:
            name = tile_name(*tile_corner(lat, lon))
            if name not in self.tiles:
                path = os.path.join(self.folder, name)
                self.tiles[name] = load(path)[1][LAND] if os.path.exists(path) else None
            if self.tiles[name]:
                return self.tiles[name]
        return self.base[LAND]

    def is_ocean(self, lat, lon):
        lat, lon = normalize(lat, lon)
        return self._land(lat, lon).nearest(lat, lon) == NODATA

    def elevation(self, lat, lon):
        lat, lon = normalize(lat, lon)
        return self._land(lat, lon).bilinear(lat, lon, masked_as=0)

    def geoid(self, lat, lon):
        lat, lon = normalize(lat, lon)
        return self.base[GEOID].bilinear(lat, lon)

    def depth(self, lat, lon):
        lat, lon = normalize(lat, lon)
        return self.base[DEPTH].bilinear(lat, lon) if self.is_ocean(lat, lon) else None

    def height_above_sea(self, lat, lon, ellipsoidal_height):
        return ellipsoidal_height - self.geoid(lat, lon)

    def height_above_ground(self, lat, lon, ellipsoidal_height):
        # The ocean surface is already 0 in elevation(); land below sea level stays negative.
        return self.height_above_sea(lat, lon, ellipsoidal_height) - self.elevation(lat, lon)


def main():
    if len(sys.argv) not in (4, 5):
        raise SystemExit(__doc__)
    lat, lon = float(sys.argv[2]), float(sys.argv[3])
    for detailed in (False, True):
        t = Terrain(sys.argv[1], detailed)
        d = t.depth(lat, lon)
        line = (f"{'tiles' if detailed else 'base '}: elevation {t.elevation(lat, lon):.0f} m, "
                f"geoid {t.geoid(lat, lon):.1f} m, "
                + (f"ocean, depth {d:.0f} m" if d is not None else "land"))
        if len(sys.argv) == 5:
            line += f", above ground {t.height_above_ground(lat, lon, float(sys.argv[4])):.0f} m"
        print(line)


if __name__ == "__main__":
    main()
