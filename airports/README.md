# Airports mirror (time zones of airports and of any point)

Which time zone an airport is in, so that «Вылет» takes the time on the ticket as it is, and a small
map of the zones for the local time at any position. Files and formats: `FORMAT.md`.

## Sources and licences

| Source | What | Licence |
|---|---|---|
| [timezone-boundary-builder](https://github.com/evansiroky/timezone-boundary-builder) release 2026f, `timezones.geojson.zip` (52,008,272 bytes) | polygons of all 419 zones of the tz database, coastal waters included | data © OpenStreetMap contributors, **ODbL 1.0** |
| `android/core/data/src/main/assets/airports/airports.csv` (OurAirports) | the airports the app knows and their positions | public domain |

The two files made from the polygons are a database derived from OpenStreetMap: they are published
under ODbL 1.0 too, and the app names "© OpenStreetMap contributors" for them (About → Licences).

**Rules are not ours.** Offsets and summer time come from Android's tz data (updated with the system
or Google Play). Here is only "which zone": that changes when a place joins another zone, a zone is
split or renamed, or airports are added.

## Run

    python3 -I fetch.py                 # the pinned release into raw/ (52 MB, sha256 pinned)
    python3 -I fetch.py --latest        # the newest one, checked against GitHub's own sha256
    python3 -I test_convert.py
    python3 -I convert.py --zones raw/2026f/timezones.geojson.zip --release 2026f
    python3 -I check_out.py raw/out
    python3 -I measure.py --zones raw/2026f/timezones.geojson.zip raw/out

Python 3 standard library only. The conversion takes 6 s and 0.55 GB on a laptop. The output is
reproducible for one `--generated`; the packed map also depends on zlib, its content does not. Never
commit `raw/`.

New files for the app: `convert.py … --out ../../android/app/src/main/assets/zones`, `check_out.py`
on that folder, then `make_golden.py` (reference answers for the Kotlin tests). Do this whenever
`airports.csv` changes — a unit test fails if an airport has no zone.

## Files

- `fetch.py` — download, pinned or newest. `zones.py` — polygon reader, exact point-in-polygon.
- `fallback.py`, `established.txt` — substitutes for ids an older phone does not know.
- `convert.py` — the three files. `read_zones.py` — reference reader.
- `measure.py` — error of the map. `make_golden.py` — test data for Kotlin. `test_convert.py` — tests.
- `check_out.py` — release gates. `airports.sh` — `build` / `publish`.
- `.github/workflows/airports.yml` — source copy of the workflow of the mirror repository.

## Rules

- **Overlapping polygons**: the zone with the larger area counts (equal areas: the later id). One
  geometric rule for airports and map, and it needs no list of cases. 2026f: 25 airports.
- **Airport outside every polygon**: the zone with the nearest border within 50 km, written to the
  log; further away the build fails. 2026f: none, coastal waters are part of the polygons.
- **`OVERRIDES`** in `convert.py`: airports on a border that keep the other side's time. One: Gold
  Coast (YBCG), its reference point is in New South Wales, its clocks are Queensland's.
- **Substitutes**: `established.txt` holds the ids every supported phone knows (tzdata 2017b, Android
  8.0). A zone not in it gets its old name if it was renamed (`RENAMED`), else the closest
  established zone with the same offsets on every day of three years. 2026f: Ciudad_Juarez → Boise,
  Coyhaique → Argentina/Rio_Gallegos, Nuuk → Godthab, Qostanay → Aqtobe, Kyiv → Kiev, Kanton →
  Enderbury. A new id must **not** be added to `established.txt`.

## Precision of the map

200,382 random points on land (Natural Earth), 2026f; distance of the wrong ones from the border:

| Cell | File | Unpacked | Wrong | Median | 95 % | Max | Airports wrong |
|---|---:|---:|---:|---:|---:|---:|---:|
| 0.05° (5.6 km) | 64 KB | 0.42 MB | 0.29 % | 0.72 km | 2.1 km | 3.3 km | 11 |
| 0.04° (4.4 km) | 78 KB | 0.53 MB | 0.25 % | 0.51 km | 1.7 km | 14.8 km ¹ | 8 |
| 0.025° (2.8 km) | 117 KB | 0.85 MB | 0.17 % | 0.33 km | 1.0 km | 1.5 km | 6 |
| **0.02° (2.2 km)** | **144 KB** | **1.07 MB** | **0.13 %** | **0.26 km** | **0.9 km** | **1.3 km** | **3** |

¹ one point in an overlap, measured to the far border of the zone that lost it.

0.02° is used. Every zone is in the map except Asia/Urumqi, which lies wholly inside a larger one; a
zone smaller than a cell (Vatican) keeps one cell. Airports are looked up in their own exact table.

## Monthly release (GitHub Actions)

Published in `kpaha/skypin-ephemeris` (scripts under `airports/`), release tag `airports`:

    https://github.com/kpaha/skypin-ephemeris/releases/download/airports/manifest.json

`airports.sh build`: unit tests → newest polygons → `convert.py` → `check_out.py` against the
published files. `airports.sh publish`: uploads only if the content (`rawSha256`) differs from the
published one, data first, manifest last; `log.txt` always.

Gates (`check_out.py`): sizes and sums; every airport of `airports.csv` has a zone; every id is known
to the runner's tz database (so the workflow updates `tzdata` first) and has a substitute if new;
34 known airports, among them pairs across borders, and 14 points of the map; no airport's clock is
more than 3.5 h from the Sun's; map and table agree for 99.5 % of the airports. Against the published
release: **at most 1 % of the airports (52) with another zone, at most 2 % of the map's area
different**. A real larger change (a big country moves) is checked by eye in `log.txt` and released by
running the workflow by hand with higher limits; another cell size needs `ignore_previous`.

Workflow: monthly on the 5th, `workflow_dispatch`, pushes to `airports/`. No secrets.

The app looks at the manifest about once a month on any network, silently; a missing release (404) is
harmless. It takes files that are newer than its own (`generated`) after checking sha256 and content.

Deploying the source copy into the mirror repository (by hand, from a clone of
`kpaha/skypin-ephemeris`):

    rsync -a --delete --exclude raw/ --exclude work/ --exclude out/ --exclude .github/ \
          --exclude __pycache__/ --exclude .gitignore --exclude make_golden.py \
          <skypin>/backend/airports-mirror/ airports/
    cp <skypin>/android/core/data/src/main/assets/airports/airports.csv airports/airports.csv
    mkdir -p .github/workflows
    cp <skypin>/backend/airports-mirror/.github/workflows/airports.yml .github/workflows/airports.yml
    printf 'work/\nout/\nraw/\n' > airports/.gitignore
    git add airports .github/workflows/airports.yml && git commit -m "Airports: time zones" && git push

The push starts the first run (about a minute); then check the release `airports` and its `log.txt`.
Copy `airports.csv` again whenever the app's one changes.
