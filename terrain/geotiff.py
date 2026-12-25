"""Minimal GeoTIFF reader for the ETOPO 2022 grids. Python 3 standard library only.

Supports exactly what NOAA publishes: little-endian classic TIFF, one band of float32, deflate
tiles, floating-point predictor (3) or none (1). Anything else raises ValueError.

A 60″ grid is 21600 × 10800 cells, row 0 at the north pole, column 0 at 180° W. The surface file is
PixelIsArea with its corner at (-180, 90); the geoid file is PixelIsPoint with its tie point at
(-179.99167, 89.99167). Both mean the same cell centres; `Tiff.lon0/lat0` is the centre of cell
(0, 0) with that difference taken into account.
"""
import array
import itertools
import struct
import sys
import zlib

_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 12: 8}
_CODES = {1: "B", 3: "H", 4: "I", 12: "d"}


class Tiff:
    def __init__(self, path):
        self.path = path
        with open(path, "rb") as f:
            head = f.read(8)
            if head[:4] != b"II*\0":
                raise ValueError(f"{path}: not a little-endian classic TIFF")
            f.seek(struct.unpack("<I", head[4:])[0])
            n = struct.unpack("<H", f.read(2))[0]
            entries = [struct.unpack("<HHI4s", f.read(12)) for _ in range(n)]
            tags = {}
            for tag, typ, count, raw in entries:
                size = _SIZES.get(typ, 0) * count
                if not size:
                    continue
                if size > 4:
                    f.seek(struct.unpack("<I", raw)[0])
                    raw = f.read(size)
                tags[tag] = raw[:size] if typ == 2 else \
                    struct.unpack(f"<{count}{_CODES[typ]}", raw[:size])
        self.width, self.height = tags[256][0], tags[257][0]
        self.tile_w, self.tile_h = tags[322][0], tags[323][0]
        self.offsets, self.counts = tags[324], tags[325]
        self.predictor = tags.get(317, (1,))[0]
        got = (tags[258][0], tags[339][0], tags[259][0], tags.get(277, (1,))[0])
        if got != (32, 3, 8, 1) or self.predictor not in (1, 3):
            raise ValueError(f"{path}: unsupported layout {got}, predictor {self.predictor}")
        self.step = tags[33550][0]
        keys = tags[34735]
        point = any(keys[i] == 1025 and keys[i + 3] == 2 for i in range(4, len(keys), 4))
        half = 0.0 if point else self.step / 2
        self.lon0 = tags[33922][3] + half
        self.lat0 = tags[33922][4] - half
        self.tiles_x = -(-self.width // self.tile_w)
        self.tiles_y = -(-self.height // self.tile_h)

    def tile_row(self, f, ty):
        """Decoded rows of one row of tiles: list of array('f') of `width` values."""
        rows = [array.array("f") for _ in range(min(self.tile_h, self.height - ty * self.tile_h))]
        for tx in range(self.tiles_x):
            i = ty * self.tiles_x + tx
            f.seek(self.offsets[i])
            data = zlib.decompress(f.read(self.counts[i]))
            use = min(self.tile_w, self.width - tx * self.tile_w)
            stride = self.tile_w * 4
            for r, out in enumerate(rows):
                out.extend(decode_row(data[r * stride:(r + 1) * stride], self.predictor)[:use])
        return rows


def decode_row(raw, predictor):
    """One tile row -> array('f'). Predictor 3: running byte sum over the row, then the four byte
    planes (most significant first) interleaved back into floats."""
    if predictor == 3:
        n = len(raw) // 4
        s = bytes([x & 255 for x in itertools.accumulate(raw)])
        out = bytearray(len(raw))
        for b in range(4):                      # plane 0 = most significant byte
            out[3 - b::4] = s[b * n:(b + 1) * n]
        raw = bytes(out)
    a = array.array("f")
    a.frombytes(raw)
    if sys.byteorder == "big":
        a.byteswap()
    return a


def encode_row(values, predictor=3):
    """Inverse of decode_row (tests only)."""
    raw = struct.pack(f"<{len(values)}f", *values)
    if predictor != 3:
        return raw
    s = b"".join(raw[3 - b::4] for b in range(4))
    return bytes([s[0]] + [(s[i] - s[i - 1]) & 255 for i in range(1, len(s))])
