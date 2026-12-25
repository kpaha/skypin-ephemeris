# Time zones of airports and points: files

Three files, in the release `airports` of the mirror repository and bundled with the app
(`android/app/src/main/assets/zones/`). They hold zone **ids** of the tz database only; offsets and
summer time come from the phone's own tz data.

Data © OpenStreetMap contributors, ODbL 1.0 (via timezone-boundary-builder).

## manifest.json

    {"format": 1,
     "generated": "2026-12-25T13:29Z",        when the files were made, UTC; the later one is newer
     "source": {"name": "timezone-boundary-builder", "release": "2026f", "sha256": "..."},
     "licence": "ODbL 1.0", "attribution": "© OpenStreetMap contributors",
     "airports": 5282,                         idents in airport-zones.tsv
     "zones": 378,                             different zones there
     "mapZones": 418,                          zones in zone-map.skyz
     "files": [{"name", "kind": "airports" | "map", "bytes", "sha256", "rawBytes", "rawSha256"}]}

`raw…` is the unpacked content: two builds with the same `rawSha256` hold the same data even if
another zlib packed them differently. A reader rejects any other `format`.

## airport-zones.tsv

ASCII, one line per zone, sorted: `zone id`, tab, `substitute id` or nothing, tab, airport idents
(OurAirports `ident`) separated by spaces, sorted. An ident occurs once in the file.

The substitute is for a phone whose tz data does not know the zone id. Order of use: zone id →
substitute → (airport table only) the bundled file → the phone's own zone, said in words.

## zone-map.skyz

gzip of (little-endian):

| Bytes | What |
|---|---|
| 4 | `SKYZ` |
| 1 | format, 1 |
| 1 | `n`, cells per degree (50) |
| 2 | number of zones |
| 4 | `R`, number of runs |
| per zone | length byte + id, length byte + substitute (length 0: none); ASCII |
| 2 × 180n | runs in each row, at least 1 |
| 2 × R | zone of each run: 0 = outside every zone, else its position in the table, from 1 |
| R − 180n | high bytes of the borders |
| R − 180n | low bytes of the borders |

Rows go from the south pole north, columns from 180° W east; a cell is 1/n of a degree each way and
has the zone of its centre. A row is a sequence of runs of equal cells; the last one ends at the
antimeridian (column 360n) and has no border stored.

A border (the column after the last cell of a run) is stored as its distance from a prediction,
zigzag-coded (0, −1, 1, −2, … → 0, 1, 2, 3, …) in 16 bits: the first border in the row below that is
east of the run's beginning and lies between the same two zones; without one, the run's beginning.

Outside every zone (value 0) the nautical zone is computed: `h = floor((longitude + 7.5) / 15)`,
`Etc/GMT` for 0, else `Etc/GMT` with the sign reversed (`h = −2` → `Etc/GMT+2`).

Reference reader: `read_zones.py`. App: `android/core/sights` `ZoneMap`, `AirportZones`,
`ZonesManifest`.
