# SkyPin sights files, version 2

Version 2 (2026-12-25) against 1: 8-byte points (offsets inside the 1° cell), OBJECTS byte 5 is
`flags2` (unnamed object, approximate QID), a QIDS section (Wikidata QID per object) at the end of
the base file, names files version 2 (explicit "no name"). Readers of version 1 reject version 2.

"What is visible from the window" (android/PLAN.md §19). One world **base file** plus one
**names file** per app language, and `manifest.json`. Files are served gzip-compressed; the phone
decompresses them once and reads them with mmap. All integers are **big-endian** (Java
`ByteBuffer` default). Coordinates are WGS 84 degrees.

Sources: Natural Earth (public domain) for every shape, Wikidata (CC0) for names, descriptions,
sitelinks, numbers and the coordinates of point objects. Nothing else.

Reference implementation: `convert.py` (writer), `read_sights.py` (reader and visibility model),
`shapes.py` (writer and reader of the outlines), `test_convert.py` (tests).

## Files

| File | Content |
|---|---|
| `sights-base.bin.gz` | header, OBJECTS, GRID, POINTS, POLYGONS, QIDS |
| `names-<lang>.bin.gz` | label and short description of every object, one file per language: `en ru de es fr it pt-BR pl tr uk ar hi id ja ko kk vi zh-CN` (`id` = Indonesian, Android's legacy `in`) |
| `sights-shapes.bin.gz` | outlines of the objects for the object card's map ("Shapes file" below); optional for the visibility model |
| `manifest.json` | versions, counts, file sizes and sha256 |

Objects are addressed by their index (0-based) in OBJECTS; names files hold one entry per
object in the same order. A names file belongs to exactly one base file (same object count; check
the manifest's `generated` date when updating).

## Base file

### Header (64 bytes)

| Offset | Type | Field | Meaning |
|---:|---|---|---|
| 0 | 4 B | magic | ASCII `SKYS` |
| 4 | u16 | version | `2` |
| 6 | u16 | objectBytes | `10` |
| 8 | u16 | pointBytes | `8` |
| 10 | u16 | flags | 0 |
| 12 | u32 | objectCount | |
| 16 | u32 | pointCount | |
| 20 | u32 | objectsOffset | byte offset of OBJECTS (= 64) |
| 24 | u32 | gridOffset | byte offset of GRID (= 64 + 10·objectCount) |
| 28 | u32 | pointsOffset | byte offset of POINTS (= gridOffset + 4·64801) |
| 32 | u32 | polygonsOffset | byte offset of POLYGONS (= pointsOffset + 8·pointCount) |
| 36 | u32 | polygonsBytes | size of POLYGONS |
| 40 | u32 | created | conversion date as `YYYYMMDD` |
| 44 | u32 | polygonCount | number of polygons in POLYGONS |
| 48 | u32 | qidsOffset | byte offset of QIDS (= polygonsOffset + polygonsBytes); qidsOffset + 4·objectCount = file size |
| 52 | 12 B | reserved | 0 |

A reader rejects other magic, version, record sizes or a size mismatch.

### OBJECTS (10 bytes each)

| Offset | Type | Field | Meaning |
|---:|---|---|---|
| 0 | u8 | type | type code (table below); **unknown codes: skip the object** |
| 1 | u8 | flags | bit 0 night-visible (city lights) · 1 UNESCO World Heritage · 2 area (contour/interior points) · 3 line (river) · 4 national capital · 5 has a polygon in POLYGONS · 6 upright (summit, waterfall, dam: no foreshortening) · 7 size is a default guess |
| 2 | u8 | prominence | `round(64·log10(1 + sitelinks))`; for Natural Earth features without a Wikidata item, sitelinks are taken from NE `scalerank` (0→300, 1→200, 2→120, 3→80, 4→50, 5→30, 6→20, 7→12, 8→8, 9→5, 10→3, 11→2, ≥12→1), for physical features at most 30, glaciers and ice shelves 20 |
| 3 | u8 | radius | visible radius `50 m · 2^(v/16)`, 0 = unknown. Point objects: the disk the model uses (cities from population, summits from prominence, areas from area); sampled objects: equivalent radius √(area/π), lines: half the length (informational) |
| 4 | u8 | step | sampling step of contour/interior/line points in 0.25 km units (0 = single point); each such point stands for ±step/2 |
| 5 | u8 | flags2 | bit 0 **unnamed**: the object has no name in any language (large Natural Earth ice fields); the app labels it with the type name ("Glacier") · bit 1 **approximate QID**: the QID in QIDS was matched by name and position (or by a glacier point inside the ice field), not given by Natural Earth or Wikidata itself; do not show a Wikipedia article for it without care · other bits 0 |
| 6 | u16 | value | main number, log-coded (below), unit by type |
| 8 | u16 | value2 | second number, log-coded, unit by type |

**Log code (value, value2):** 0 = unknown; otherwise bit 15 = negative, bits 0–14 =
`1 + round(2048·log10(1 + |x|))`. Decode `|x| = 10^((v & 0x7FFF) − 1)/2048) − 1`. Relative error
≤ 0.06 %; range up to 10^16.

### Type codes

Stable: never renumbered, new codes only appended. Names of types are app strings, not data.

| Code | Key | What | value | value2 |
|---:|---|---|---|---|
| 1 | country | country (polygon only) | – | – |
| 2 | region | admin-1: state, province (polygon only) | – | – |
| 3 | ocean | ocean (polygon only) | area km² | – |
| 4 | sea | sea | area km² | elevation m |
| 5 | bay | bay, gulf, fjord, lagoon, inlet, estuary | area km² | – |
| 6 | strait | strait, channel, sound | length km | – |
| 10 | city | city, town (night-visible) | population | area km² |
| 20 | mountain | mountain, peak, hill, spot elevation | elevation m | prominence m |
| 21 | volcano | volcano | elevation m | prominence m |
| 22 | range | mountain range, highland | length km | elevation m |
| 24 | plateau | plateau, mesa | area km² | elevation m |
| 25 | plain | plain, lowland, basin, depression, tundra | area km² | elevation m |
| 26 | valley | valley | length km | elevation m |
| 27 | canyon | canyon, gorge | length km | depth m |
| 28 | desert | desert, erg | area km² | elevation m |
| 29 | glacier | glacier, ice cap, ice sheet, ice shelf | area km² | elevation m |
| 30 | island | island | area km² | elevation m |
| 31 | island_group | island group, archipelago | area km² | – |
| 32 | peninsula | peninsula | area km² | – |
| 33 | cape | cape, headland | – | elevation m |
| 34 | lake | lake | area km² | elevation m |
| 35 | reservoir | reservoir | area km² | elevation m |
| 36 | salt_lake | salt lake, salt flat, playa, dry lake | area km² | elevation m |
| 37 | river | river | length km | basin km² |
| 38 | waterfall | waterfall | height m | elevation m |
| 40 | dam | dam | height m | length km |
| 41 | bridge | bridge | length km | main span m |
| 42 | mine | open-pit mine, quarry | area km² | – |
| 43 | crater | impact crater | diameter km | – |
| 44 | national_park | national park | area km² | – |
| 45 | heritage | UNESCO World Heritage site (no other type fits) | area km² | – |
| 46 | region_natural | natural region: coast, isthmus, foothills, named area | area km² | – |
| 47 | delta | river delta | area km² | – |
| 48 | wetland | wetland | area km² | – |
| 49 | canal | canal | length km | – |

Areas of objects with a Natural Earth shape are measured on the shape; lengths of rivers are
Wikidata's P2043 when present, else the NE line length.

### GRID (64 801 × u32)

The world in 1° cells, row-major from the south-west: `cell = (floor(lat) + 90)·360 +
(floor(lon) + 180)`, latitude 90 → row 179, longitude 180 → column 359. Entry `cell` is the index
of the first point of that cell in POINTS, entry `cell + 1` the end (exclusive); entry 64 800 =
pointCount. Points of a cell are contiguous.

### POINTS (8 bytes each)

| Offset | Type | Field | Meaning |
|---:|---|---|---|
| 0 | u16 | latOffset | latitude above the cell's southern edge in 1/65536° (≈ 1.7 m) |
| 2 | u16 | lonOffset | longitude east of the cell's western edge in 1/65536° |
| 4 | u24 | object | index into OBJECTS (< 2^24) |
| 7 | u8 | kind | bits 0–1: 0 single, 1 contour, 2 interior, 3 line; bit 7: anchor (the object's label point, one per object); other bits 0 |

The cell comes from the GRID index (a point is read only through its cell):
`lat = floor-lat of the cell + latOffset / 65536`, `lon = floor-lon of the cell + lonOffset /
65536`, where for `cell = row·360 + col` the floor-lat is `row − 90` and the floor-lon `col − 180`.
Offsets are rounded and clamped to 0…65535 (latitude 90 and longitude 180 fall into the last row /
column). Sorted by cell, then object index. Every object with points has exactly one anchor.

How objects become points:

- **Single:** cities, summits, waterfalls, dams, bridges, capes, Wikidata items without a NE shape,
  and NE areas smaller than 10 km across. The model treats them as disks of `radius`.
- **Area** (lakes, islands, deserts, ranges, seas…): contour points every `step` along all rings
  (rings smaller than step²/4 skipped) plus interior grid points (even-odd fill) so that being
  over the middle still finds the object. `step = clamp(√area / 8, 4, 25) km`; interior step
  `max(1.5·step, √(area / 300))`, at most 50 km.
- **Mega areas** (≥ 50 000 km²: Great Britain, Sahara, Greenland ice sheet, North Sea…): no
  interior points; flag 5 and a polygon in POLYGONS ("under us"). Contour points only where the
  edge is a visible line (islands, peninsulas, glaciers, deserts, seas, bays, straits, lakes); other
  mega regions (plains, ranges, island groups, natural regions) are polygon-only.
- **Line** (rivers, canals): points every `clamp(length / 24, 5, 25) km` along all parts.

Cities: the disk radius comes from the city's **own** population (Wikidata P1082 of the city item,
else NE `pop_min`, else NE `pop_max`; never the metro population):
`√(pop / density / π)` with density `2500·max(1, pop/100 000)^0.15` per km², clamped to 1–40 km
(London 8.8 M → 24 km, Paris 2.1 M → 13 km, 50 000 → 2.5 km). The metro population only decides
whether a NE place is selected (≥ 50 000, or ≥ 20 000 with ≥ 40 sitelinks, or a capital).

What is one object (converter rules, no effect on the layout): differently named objects are merged
when type, footprint and name agree. The whole proper name of one (without "National Park",
"Lake", "Mount"…) must be among the labels of the other; one shared word is not enough, except
between a Natural Earth shape without an item and a Wikidata point of the same type, where the
shape takes the point's QID (approximate). A protected area merges with an island only when it is
named after it (Siberut National Park), not when it lies on it (Laurisilva of Madeira). Small
Wikidata islands and peninsulas (< 20 km² or of unknown area, < 60 sitelinks) inside a city disk
are left out, and an item labelled "… National Park" never becomes an island or a glacier.

Natural Earth polygons with one QID or one name are one object only when they lie close together (up
to 50 km apart, big shapes up to half the sum of their sizes; 25 km when each has an item of its own
or one alone has the item's area). Otherwise the one at the item's position keeps the QID; the other is
an object of its own, with the item that lies inside it (approximate QID) or without one. A Natural
Earth "Alkaline Lake" is a `lake`, not a `salt_lake`, when Wikidata calls it fresh. Land that Natural
Earth draws as an island in a lake, but that only narrow channels cut off from the shore (Flevoland),
is not part of the lake, nor are the channels.

### POLYGONS

    u32 count
    count × directory entry (24 bytes):
        u32 object index · i32 latMin · i32 lonMin · i32 latMax · i32 lonMax (1e-5°) · u32 dataOffset
    data: per polygon at its dataOffset (relative to the end of the directory):
        varint ringCount, then per ring: varint vertexCount, then vertexCount × (zigzag-varint dx,
        zigzag-varint dy) in units of 1e-3°, deltas from the previous vertex (the first vertex of
        the first ring from 0, later rings continue from the last vertex of the previous ring)

varint = LEB128 (7 bits per byte, low first); zigzag `(v << 1) ^ (v >> 63)`. Rings are open (the
last vertex is not repeated). Point-in-polygon uses the even-odd rule over all rings (holes
included). Polygons: countries (NE admin-0 10m, simplified 2 km), admin-1 regions and UK map units (10m, 3 km),
oceans/seas/bays/straits (NE marine 10m, 2 km), mega areas (3 km); rings < 10 km² dropped.
Simplification is per polygon, so neighbouring borders may gap or overlap by a few km.

Admin-1 is kept only where it is a meaningful level: all admin-1 units of a country are dropped
when the country's median unit is below 500 km² (United Kingdom: 232 units, median 288 km² —
London boroughs, metropolitan districts; Slovenia, Latvia, North Macedonia, Kosovo, Malta and small
island states). Whole countries only, so "under us" never shows a patchwork; there the country is
the finest level, unless Natural Earth divides it into at least two map units (`admin_0_map_units`)
with a median of at least 500 km²: those become its `region` objects. Today that is the United
Kingdom only: England, Scotland, Wales, Northern Ireland. Countries that keep their admin-1
(Belgium: provinces) get no map units.

"Under us" = every object whose polygon contains the position (country, region, sea or ocean,
mega area); those objects are left out of the "visible from the window" lists at that moment.
The app smooths it with hysteresis (below).

### QIDS (objectCount × u32)

The numeric part of each object's Wikidata QID (`Q84` → 84), 0 = none, in OBJECTS order. Used to
fetch Wikipedia intros / lead photos before the flight; readers that do not need it skip the
section. Reliability is in `flags2` bit 1: clear = the QID is Natural Earth's own `wikidataid` or the
Wikidata item the object comes from; set = matched by the converter (same English label inside the
NE polygon / within 30 km of the NE point, a Wikidata glacier inside a NE ice field, or a same-name or same-type
Wikidata point merged into a NE shape).

## Names files

| Offset | Type | Field |
|---:|---|---|
| 0 | 4 B | magic `SKYN` |
| 4 | u16 | version `2` |
| 6 | u16 | reserved 0 |
| 8 | u32 | count (= objectCount of the base file) |
| 12 | 8 B | language tag, ASCII, zero-padded (`en`, `pt-BR`, `zh-CN`…) |
| 20 | count × u16 | byte length of each entry |
| … | UTF-8 | entries back to back: `label`, optionally followed by U+001F and the description |

The reader builds the offsets by a prefix sum of the lengths (one pass at open).

- An empty label in a non-English file means "no own label": use the English file. A label
  equal to the English one is also stored empty (saves space).
- **No name:** an object with `flags2` bit 0 (unnamed) has an empty entry in every file,
  English included; the app shows the type name ("Glacier") and no description. This is the only
  case of an empty English label: for every other object the English label is English, else the
  Wikidata `mul` label, else the Natural Earth name, else any label of our languages
  ("local/international"). A reader must check `flags2` rather than infer "no name" from an empty
  entry.
- Descriptions: Wikidata only, cut to 120 characters; missing = none (do not fall back to English
  descriptions in another language's UI unless the app decides so).
- Wikidata language chains: pt-BR → `pt-br`, `pt`; zh-CN → `zh-cn`, `zh-hans`, `zh`; kk → `kk`,
  `kk-cyrl`, then **Russian** (Wikidata `ru`, then NE `name_ru`) — stored in the kk file, label
  and description; others as is. Natural Earth `name_xx` fills label gaps (no Kazakh in NE).
  English is the last fallback (the reader's).

## Shapes file

`sights-shapes.bin`, version 1 (2026-12-26): the real outline of every object that has one, for a
small map that shows the **whole object**. The base file cannot give it: its contour and line points
are unordered samples, its polygons are simplified for "under us" by a fixed 2–3 km. Everything is
Natural Earth 10m, simplified for a card of 360 × 200 dp (312 × 152 dp for the object): at most
0.5 dp off (0.65 dp with rounding), whatever the object's size. Zoomed in further it looks coarse.

A shapes file belongs to exactly one base file: compare `baseCrc32`. Objects without an entry (cities,
summits, bridges…, small features Natural Earth does not have) are shown as a point at their anchor.

### Header (40 bytes, big-endian)

| Offset | Type | Field | Meaning |
|---:|---|---|---|
| 0 | 4 B | magic | ASCII `SKYO` |
| 4 | u16 | version | `1` |
| 6 | u16 | entryBytes | `24` |
| 8 | u32 | created | `YYYYMMDD`, as in the base file |
| 12 | u32 | objectCount | objectCount of the base file |
| 16 | u32 | baseCrc32 | CRC-32 (zlib) of the raw base file; also the CRC field at the end of `sights-base.bin.gz` |
| 20 | u32 | shapeCount | |
| 24 | u32 | directoryOffset | `40` |
| 28 | u32 | dataOffset | = 40 + 24·shapeCount |
| 32 | u32 | dataBytes | dataOffset + dataBytes = file size |
| 36 | u32 | reserved | 0 |

A reader rejects other magic, version, entry size, a size mismatch or another base file.

### Directory (24 bytes each, sorted by object: binary search)

`u32 object · i32 latMin · i32 lonMin · i32 latMax · i32 lonMax (1e-5°) · u32 offset` (into the data).

The box is the **frame** to show, not always the box of all parts: for countries, regions and island
groups far-off parts are outside it (France without Guiana), unless less than half of the area
would be inside (Kiribati). `lonMin` is within ±180; `lonMax` may be **above 180** for a shape across
the antimeridian, and so may vertex longitudes (up to 540): the shape is continuous, never cut at
±180 there. A frame can be a few metres small; the reader sets a minimum size or maximum zoom.

### Data, per shape

    u8 unitExp                      vertices are in units of 1e-5° · 2^unitExp
    varint partCount                ≥ 1
    per part:
        varint h                    kind = h & 3, vertexCount = h >> 2
        vertexCount × (zigzag-varint dx, zigzag-varint dy)      dx = longitude, dy = latitude

Deltas run through the whole shape: the first vertex from 0, every other one from the previous,
also into the next part. varint / zigzag as in POLYGONS.

| kind | Part |
|---:|---|
| 0 | line (rivers, canals), ≥ 2 vertices |
| 1 | outer ring, ≥ 3 vertices, open (the first vertex is not repeated) |
| 2 | hole of the outer ring before it, ≥ 3 vertices, open |
| 3 | reserved: skip the part |

A shape has either lines or rings, the largest first. Ring direction carries no meaning.
Islands smaller than 1.5 dp are thinned to one per 4 dp and may be boxes: draw rings with a stroke,
so that they stay visible.

Where the shapes come from: the object's own Natural Earth feature; for islands, island groups and
ice caps of the hand-drawn regions layer the coastline (`ne_10m_land`, `ne_10m_minor_islands`) or ice
(`ne_10m_glaciated_areas`) inside it, when the areas agree; for Wikidata-only islands, lakes,
reservoirs, salt lakes and glaciers the nameless polygon under the point (or, for a known area,
within 2 km of it) whose area is 0.4–2.5 × the item's (no area known: a polygon up to 5 000 km²).

## manifest.json

```json
{
 "format": 2,
 "generated": "2026-12-25",
 "licence": "Natural Earth: public domain; Wikidata: CC0",
 "sources": {"naturalearth": "5.1.2", "wikidata": "2026-12-24"},
 "objects": 29735, "points": 270231, "polygons": 4416,
 "languages": ["en", "ru", "…"],
 "shapes": {"name": "sights-shapes.bin.gz", "format": 1, "count": 10911, "bytes": 2069000, "raw_bytes": 2390000, "sha256": "…"},
 "files": [
  {"name": "sights-base.bin.gz", "kind": "base", "bytes": 2749475, "raw_bytes": 4048430, "sha256": "…"},
  {"name": "names-ru.bin.gz", "kind": "names", "lang": "ru", "bytes": 307470, "raw_bytes": 1431265, "sha256": "…"}
 ]
}
```

The shapes file has its own key and must **not** be listed in `files`: readers from before it
reject a manifest whose `files` contain a name they do not know. They ignore unknown top-level
keys, so `format` stays 2. A reader without `shapes` in the manifest works without outlines.

`bytes`/`sha256` describe the gzip file as downloaded, `raw_bytes` the decompressed size.

## Visibility model (reference: `read_sights.py`)

Inputs: position, altitude h above sea level, ground track, ground speed, UTC time, window side.

- Range: min(√(2Rh), 150 km haze); for summits, + √(2R·elevation). Candidates: points of the grid
  cells within range.
- Per point: distance, bearing, relative bearing to the track, depression below the local
  horizontal with Earth curvature (`atan2((R+h) − (R+e)·cos θ, (R+e)·sin θ)`).
- Window: relative bearing 30–150° on the passenger's side (right) or 210–330° (left);
  depression 2–60°.
- Single points are disks of `radius`: the part of the disk inside the window sector and the
  depression band gives the angular extent (azimuth width × depression span; summits: width ×
  their own angular height). Inside the disk (over a city) the object surrounds the aircraft and
  is seen on both sides. Sampled objects: azimuth and depression span of the visible points plus
  the footprint of the nearest point (±step/2, foreshortened by sin(depression) unless upright).
  Angular size = √(azimuth extent × depression extent); listed from 0.3°.
- Night: sun elevation at the object below −6° → only night-visible objects (cities).
- Cities by day: not listed when the near edge of the disk is further than 100 km (a grey patch
  without contrast); at night (lights) the 150 km haze limit applies.
- Score = (0.5 + prominence/64) × √(angular size) × Gaussian closeness to the window centre
  (90° off the track, 15° down; σ 50° and 20°) × type weight: oceans, seas, bays and straits
  × 0.35 (flat and featureless; without it a sea near a coast fills the list), others × 1. Top 5 per side "now"; "soon": the position
  projected along the great circle 1…30 min ahead, objects not visible now (nor under us) that
  appear 5…30 min ahead, top 5 per side by score at first appearance, with the minutes.
- "Under us" hysteresis (`UnderTracker`): the shown set of polygons (country, region, sea,
  mega area together) changes to the current point-in-polygon answer only when the change is clear:
  the raw answer has differed from the shown one without a break over 25 km of flight, or the
  aircraft is at least 5 km from the edge of every polygon that enters or leaves. Independent of
  the fix rate; the first fix is taken as is. Flying along a coast or across a bay no longer flips
  the answer (Labrador Sea ↔ Newfoundland).
