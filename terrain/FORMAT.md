# SkyPin terrain files, version 1

Height of the ground (land, ice top, lake surface), ocean depth and geoid, for "height above
ground", "height above sea" and the horizon. One world **base file**, detailed land **tiles** of
10° × 10°, and `manifest.json`. Files are gzip-compressed. Inside, header integers are
**big-endian** (Java `ByteBuffer` default); values are stored as separate byte planes. Coordinates
are WGS 84 degrees; heights are metres above the EGM2008 geoid (mean sea level).

Reference implementation: `convert.py` (writer), `read_terrain.py` (reader), `test_convert.py`.

| File | Content |
|---|---|
| `terrain-base.bin.gz` | LAND at 5′ (4320 × 2160), DEPTH at 10′ (2160 × 1080), GEOID at 1° (360 × 181) |
| `<N\|S><lat:2><E\|W><lon:3>.bin.gz` | LAND at 1′, 602 × 602; named by the south-west corner: `N50E000` = 50–60° N, 0–10° E; none south of 60° S |
| `manifest.json` | sizes, sha256, tile list |

All files lie in one folder, without subfolders (release assets have none). A 10° square without a
tile has no land, except south of 60° S, where there is only the base file.

## File header (32 bytes)

| Offset | Type | Field | Meaning |
|---:|---|---|---|
| 0 | 4 B | magic | ASCII `SKYT` |
| 4 | u16 | version | `1` |
| 6 | u16 | kind | 1 base, 2 tile |
| 8 | u32 | created | data date `YYYYMMDD`, `generated` in the manifest |
| 12 | u16 | sectionCount | |
| 14 | i16 | lat | south-west corner, whole degrees (base: -90) |
| 16 | i16 | lon | (base: -180) |
| 18 | u32 | size | size of the whole decompressed file |
| 22 | 10 B | reserved | 0 |

Then `sectionCount` section headers, then the payloads in the same order without gaps. A reader
rejects another magic, version, kind or a size mismatch, and skips sections of unknown type.

## Section header (32 bytes)

| Offset | Type | Field | Meaning |
|---:|---|---|---|
| 0 | u16 | type | 1 LAND, 2 DEPTH, 3 GEOID |
| 2 | u16 | flags | bit 0: masked (the payload starts with run lengths) |
| 4 | u16 | rows | row 0 is the **southernmost** |
| 6 | u16 | cols | column 0 is the westernmost |
| 8 | i32 | south | latitude of the centre of row 0, arc seconds |
| 12 | i32 | west | longitude of the centre of column 0, arc seconds |
| 16 | u16 | step | cell size, arc seconds (300, 600, 3600; tile 60) |
| 18 | u16 | unit | centimetres per unit of the stored value (LAND 100, DEPTH 10000, GEOID 10) |
| 20 | u32 | bytes | payload size |
| 24 | 8 B | reserved | 0 |

- **LAND**: metres. Base: mean of the 25 1′ cells, ocean counted as 0. Masked out = ocean (base:
  only cells with no land at all, so a base cell with a small island is land).
- **DEPTH**: 100 m units, positive down, mean over the ocean cells inside. Masked out = no ocean.
- **GEOID**: height of the EGM2008 geoid above the WGS 84 ellipsoid, 0.1 m units, not masked.
  Values are at whole degrees; rows 0 and 180 are the poles.

LAND and DEPTH cells are centred (`south` = -90° + step/2). A tile carries **one extra cell on
every side** (row 0 is 0.5′ south of the tile, row 1 the first inside), so interpolation never
needs the neighbouring tile. Beyond a pole the extra row is the last row shifted by 180°.

## Payload

    if masked: for every row, run lengths as LEB128 varints, alternating ocean, land, ocean …,
               starting with ocean (may be 0), until they add up to cols
    n bytes:   low bytes of the coded values, all valid cells row by row
    n bytes:   high bytes of the same

`n` = number of valid cells; the payload ends exactly there. Coded value = zigzag of the residual
`d = v − p`: `z = d ≥ 0 ? 2d : −2d − 1` (u16), back `d = (z >> 1) ^ −(z & 1)`. Prediction from the
left `L`, upper (previous row) `U` and upper-left `UL` neighbours, masked and missing cells = 0:

    UL ≥ max(L, U) → p = min(L, U);   UL ≤ min(L, U) → p = max(L, U);   else p = L + U − UL

## Reading a value

Bilinear between the four surrounding cell centres, `y = (lat·3600 − south) / step`,
`x = (lon·3600 − west) / step`. World grids (`cols·step` = 360°) wrap over the antimeridian;
row −1 or `rows` is the outermost row at `col + cols/2` (over the pole).

- `elevation` — LAND of the tile if present, else of the base; masked cells count as **0** (sea
  surface). Land below sea level stays negative; do not clamp with `max(…, 0)`.
- `is_ocean` — the nearest LAND cell is masked out.
- `depth` — only where `is_ocean`: DEPTH from the valid neighbours, their weights scaled up to 1.
- `geoid` — GEOID.
- `height_above_sea = h − geoid`, `height_above_ground = h − geoid − elevation`, where `h` is the
  height above the ellipsoid (what GNSS measures).

## Accuracy

Against ETOPO's own 1′ cells (2026-12-25). A 1′ cell is itself a mean over ≈ 1.85 km: summits are
lower than on a map (Everest 8157 m in the source).

| 5′ LAND, relief within 10′ | land share | RMS | p95 | p99 |
|---|---:|---:|---:|---:|
| plain, < 100 m | 48 % | 8 m | 18 m | 29 m |
| hills, 100–500 m | 34 % | 41 m | 89 m | 148 m |
| mountains, 500–1500 m | 16 % | 147 m | 308 m | 452 m |
| high mountains, > 1500 m | 2.5 % | 316 m | 630 m | 850 m |
| all land | | 81 m | 168 m | 367 m |

GEOID at 1°: RMS 0.52 m, p99 2.3 m, maximum 15 m (Mauna Loa, Hawaii). Tiles: rounding only, ±0.5 m.
DEPTH smooths trenches: Challenger Deep reads 9.3 km, 10.5 km in the 1′ source cell.

## manifest.json

`format`, `generated`, `licence`, `attribution`, `source`, `tileDegrees`; `base`: `name`, `land5`
(`mean` or `max`), `rawBytes`, `bytes`, `sha256`, `sections`; `tileCount`, `tileBytes`; `tiles`: list
of `name` (file name, next to the manifest), `lat`, `lon`, `land` (share of land cells), `min`, `max` (metres), `rawBytes`,
`bytes`, `sha256`. `bytes` and `sha256` describe the gzip file as downloaded.
