# Sights mirror (Natural Earth + Wikidata → "what is visible from the window")

Stage 1 of the plan in `android/PLAN.md` §19: download the raw source data, describe it, convert
it into the phone format (`FORMAT.md`) and check the result with a reference visibility model on
simulated routes. The same scripts run monthly in GitHub Actions, like `../cells-mirror`
(see "Monthly release" below).

## Sources and licences

Only sources without obligations are used.

| Source | What | Licence | How |
|---|---|---|---|
| [Natural Earth](https://www.naturalearthdata.com) 5.1.2 (latest release, 2022-05-13) | country / map-unit / region polygons, populated places, marine polygons, physical regions, elevation points, lakes, rivers, glaciers, playas, reefs, ice shelves | public domain | official CDN, versioned path `https://naciscdn.org/naturalearth/5.1.2/<scale>/<category>/<layer>.zip` (same files as the `v5.1.2` tag of `nvkelso/natural-earth-vector`) |
| [Wikidata](https://www.wikidata.org) | items by type: QID, coordinates (P625), matched class, numbers (population, elevation, prominence, area, length, height, diameter…), sitelinks count, country (P17), labels and descriptions | CC0 | SPARQL, `https://query.wikidata.org/sparql`, one query per type |

Not used, on purpose: Wikidata geoshapes (P3896) and Commons map data (often derived from
OpenStreetMap, ODbL), Wikipedia text (CC BY-SA), OpenStreetMap, GeoNames, WDPA, the official
UNESCO list, Smithsonian GVP, Overture, OpenTripMap. UNESCO sites come only from Wikidata's own
statements (P1435 = Q9259, P757).

Attribution is not required; the app will still say "Data: Wikidata, Natural Earth".

HTTP requests use the generic User-Agent `sights-data-prototype/0.1 (offline research script)`.

## Files

- `common.py` — HTTP with retries and backoff (honours `Retry-After`), sha256, `raw/MANIFEST.json`.
  Env `SIGHTS_RAW` points all scripts (and `convert.py`) at another raw folder than `raw/`.
- `fetch_ne.py` — downloads the Natural Earth layers listed in `LAYERS` (10m, some 50m).
- `fetch_wikidata.py` — Wikidata in three steps: `classes` (subclass tree of each type with
  instance counts), `items` (one query per type), `labels` (labels + descriptions by QID batch).
  The list of types, their root classes and excluded subtrees is `TYPES` at the top.
- `queries/<type>.rq` — the SPARQL query of each type, readable; placeholders `{{CLASSES}}`
  (resolved subclass list) and `{{PART}}` (extra filter when split). Thresholds are in the
  queries (`FILTER` in the `%items` subquery). `_classes.rq`, `_classes_nocount.rq`,
  `_labels.rq` are the helper queries.
- `inventory.py` — reads the raw files in place and writes `raw/INVENTORY.md` (counts, attribute
  coverage and quantiles, label coverage per language, NE ↔ Wikidata join).
- `convert.py` — raw data → `raw/out/` (base file, 18 names files, outlines, `manifest.json`, `stats.json`,
  `report-objects.tsv.gz` for eyeballing). All type codes, thresholds, junk lists and sampling
  steps are the tables at the top ("TABLES"). `stats.json` → `ne_same_name_apart` lists the shapes
  that carried the QID of a feature elsewhere and what became of them, `polders_cut` the lakes
  whose "island" was joined to the land.
- `shapes.py` — outlines of the objects for the object card's map → `sights-shapes.bin.gz`
  (simplified for the card's size, cut shapes joined at the antimeridian even when the halves were
  drawn a little apart, coastlines for islands
  that exist only as a Wikidata point); writer and reference reader.
- `geo.py` — shapefile/dbf reader (straight from the zip), spherical helpers, area/length,
  contour/interior/line sampling, Douglas-Peucker, varints.
- `read_sights.py` — reference reader and visibility model (window sector, depression, night,
  ranking, "soon"); the reference for the Kotlin core.
- `simulate.py` — flies great-circle routes through the model and writes timelines and the
  "which side" summary to `raw/out/sim-*.txt`.
- `make_golden.py` — golden test data for the Kotlin (and later Swift) core: a small synthetic
  world written by `convert.py` plus the outputs of `read_sights.py` / `simulate.py` on a set of
  queries → `android/core/sights/src/test/resources/golden/` (deterministic).
- `test_convert.py` — unit tests on synthetic data (sampling, encodings, file layout, reader,
  visibility geometry).
- `FORMAT.md` — byte layout, type codes, scales, names files, manifest, the visibility model.
- `sights.sh` — `build` / `publish` for the monthly release (below).
- `check_out.py` — release gates on a converted folder (below); exit 1 lists every failed check.
- `.github/workflows/sights.yml` — source copy of the workflow of the mirror repository.

Python 3 standard library only. Run scripts with `python3 -I` (downloaded data never lands next
to the scripts; archives are read in place, not unpacked).

## Running

    python3 -I fetch_ne.py                     # 31 archives, ~50 MB, about a minute
    python3 -I fetch_wikidata.py               # classes + items + labels, see below
    python3 -I fetch_wikidata.py --types river,lake --steps items
    python3 -I fetch_wikidata.py --date 2026-12-24 --steps labels   # resume a run
    python3 -I inventory.py                    # writes raw/INVENTORY.md

Convert and check (≈ 100 s, most of it the outlines, and ≈ 10 s on a laptop, a few hundred MB of RAM):

    python3 -I convert.py                      # raw/ -> raw/out/ (latest Wikidata run)
    python3 -I convert.py --wd 2026-12-24 --ne 5.1.2 --out raw/out-test
    python3 -I test_convert.py                 # unit tests
    python3 -I make_golden.py                  # golden files for android/core/sights tests
    python3 -I simulate.py                     # AMS→LHR, FRA→JFK day and night
    python3 -I simulate.py --route FRA-JFK --time 2026-06-15T10:00 --every 5 --lang ru
    python3 -I simulate.py --route AMS-LHR --time 2026-06-15T10:00 --every 2 --skip 40
                                               # default skip: min(150 km, 15 % of the route)
    python3 -I read_sights.py raw/out --at 51.9 2.5 --track 250 --lang de   # one position

The fetch scripts are re-runnable: finished files are skipped, `--force` downloads again. A Wikidata
run lives in `raw/wikidata/<date>/` (UTC date of the start); pass `--date` to resume it.

## Being polite to the Wikidata Query Service

- One request at a time, 2 s pause between requests (`--pause`).
- 429: waits for `Retry-After` (at least 60 s). 5xx and network errors: exponential backoff,
  5 tries.
- A query that hits the 60 s server limit is not repeated as is: its QID range is bisected
  (`FILTER` on the numeric part of the QID) and both halves are fetched; recursion stops at 4096
  QIDs. Big types (`presplit=True` in `TYPES`: mountain, lake, island, valley, river, dam,
  bridge) start from five QID ranges (`PRESPLIT`) instead of the whole range; `settlement` is
  fetched in population ranges (scanning all population values is the slow part). A cut-off
  streamed answer (incomplete read) is treated like a timeout. Every split is logged in `raw/MANIFEST.json` → `wikidata.<date>.splits`.
- Quantities are taken from best-rank statements, normalised to SI units
  (`psn:` / `wikibase:quantityNormalized`), so feet, miles, hectares are already converted.

## Raw layout (not in git: `backend/sights-mirror/raw/` is in `.git/info/exclude`)

    raw/
      out/                                  convert.py / simulate.py output (see above)
      MANIFEST.json                         every file: source URL or query name, date, bytes,
                                            sha256, rows; NE missing layers; WD splits/failures
      INVENTORY.md                          output of inventory.py
      wikidata-*.log                        stderr of local runs (not written by the scripts)
      naturalearth/5.1.2/ne_10m_*.zip       archives as downloaded
      wikidata/<date>/classes-<type>.json.gz            subclass tree + instance counts
      wikidata/<date>/<type>[-<part>][-q<lo>-<hi>].json.gz  SPARQL JSON, one row per item
      wikidata/<date>/labels-Q<first>-Q<last>.tsv.gz   SPARQL TSV, one row per label/description

Item rows: `item`, `sitelinks`, `classes` (matched classes; for `settlement` and `unesco` all
P31 values), `coords` (all P625 as WKT, `|`-joined; non-Earth globes keep their globe IRI),
`countries` (P17), then one `P…s` column per numeric property (`|`-joined values). The same
item may appear in two part files (e.g. a settlement with population values in two ranges) or
in two types (e.g. a lake that is also a reservoir); deduplicate by QID.

Labels use TSV to keep the size down: literals carry their language tag (`"Mont Blanc"@fr`).
Languages: en ru de es fr it pt pt-br pl tr uk ar hi id ja ko kk kk-cyrl vi zh zh-hans zh-cn
and `mul` (the language-independent default label).

## Monthly release (GitHub Actions)

Published in the repository `kpaha/skypin-ephemeris` (scripts under `sights/`, workflow in
`.github/workflows/sights.yml`; this directory is the source copy, as for `../cells-mirror`).
The files are the assets of the release tagged `sights`:

    https://github.com/kpaha/skypin-ephemeris/releases/download/sights/manifest.json
    https://github.com/kpaha/skypin-ephemeris/releases/download/sights/<name>

Read the manifest first (FORMAT.md, "manifest.json"), download `sights-base.bin.gz` and the
`names-<lang>.bin.gz` the app needs, check `sha256`; a names file belongs to the base file of the
same manifest. `log.txt` (last run's log) and `stats.json` (counts per type, name coverage, sizes)
are in the same release and are not listed in the manifest.

`sights.sh build [--reuse-raw DIR] [out]`:

1. unit tests (`test_convert.py`);
2. Natural Earth at the pinned version (`fetch_ne.py` `DEFAULT_VERSION`, env `NE_VERSION`) and
   Wikidata (`fetch_wikidata.py`) into `RAW_DIR` (default `work/raw`); the Wikidata run folder is
   the latest one of the current UTC month there (an interrupted run resumes) or today; a query
   that still fails after the splits fails the build. `--reuse-raw DIR` (env `REUSE_RAW`)
   converts an existing raw folder instead and downloads nothing;
3. `convert.py` into `out`;
4. release gates, `check_out.py` — on any failure `out/manifest.json` is deleted, the build exits
   1 and `publish` keeps the previous release:
   - manifest: format version, the 18 languages in order, exactly one base file and one
     `names-<lang>.bin.gz` per language; every file on disk with the listed size and sha256,
     valid gzip of the listed `raw_bytes`;
   - the reference reader (`read_sights.Sights`) loads the base and every names file (magic,
     version, record sizes, offsets, grid, names count = object count); header counts = manifest;
   - size budget (PLAN §19): base ≤ 6 MB gzip (`MAX_BASE_BYTES`), each names file ≤ 3 MB
     (`MAX_NAMES_BYTES`), outlines ≤ 3.5 MB (`MAX_SHAPES_BYTES`);
   - outlines (`shapes` in the manifest): size and sha256, the reader accepts them for this very
     base file, every shape decodes, France, the Nile and Lake Baikal have one;
   - objects ≥ 80 % (`MIN_RATIO`) of the published release's `objects`; the previous manifest is
     downloaded with `gh` from release `sights` of the current repository (env `PREV_MANIFEST`:
     a file, or `none`); without a previous release ≥ 25 000 (`MIN_OBJECTS`);
   - smoke test: Paris lies under France; something is visible from 10.5 km over the southern
     North Sea (AMS → LHR) by day.

`sights.sh publish [out]` (needs `gh` with `GH_TOKEN`): creates release `sights` if needed,
uploads the files named in the manifest, then `manifest.json` (a reader never sees a manifest
that points at missing files), deletes `*.bin.gz` assets no longer in the manifest, uploads
`stats.json` and `log.txt`. With `BUILD_OK=0` or without a manifest only `log.txt` is replaced.

Local dry run on the downloaded data (no network, nothing published):

    PREV_MANIFEST=none ./sights.sh build --reuse-raw raw /tmp/sights-out

Workflow: monthly on the 3rd (UTC, two cron entries; a scheduled run stops early when the release
already holds this month's build), `workflow_dispatch`, and pushes to `main` that change
`sights/` or the workflow; job limit 240 min, build step 200 min (a fresh Wikidata run is about
45 min). No secrets: `GITHUB_TOKEN` with `contents: write` is enough. Caches: the Natural Earth
archives (key: hash of `fetch_ne.py`) and this month's Wikidata answers (key: month + hash of
`fetch_wikidata.py`, `common.py`, `queries/`), so a failed or timed-out run, or a push that only
changes the converter, resumes instead of querying WDQS again; changed queries or a new month start
a fresh run. The User-Agent stays the generic one of `common.py`. Scheduled workflows of a public
repository are disabled after 60 days without repository activity (see `../ephemeris-mirror`);
`workflow_dispatch` still works then.

Deploying the source copy into the mirror repository (by hand, from a clone of
`kpaha/skypin-ephemeris`):

    rsync -a --delete --exclude raw/ --exclude work/ --exclude out/ --exclude .github/ \
          --exclude __pycache__/ --exclude .gitignore <skypin>/backend/sights-mirror/ sights/
    mkdir -p .github/workflows
    cp <skypin>/backend/sights-mirror/.github/workflows/sights.yml .github/workflows/sights.yml
    printf 'work/\nout/\n' > sights/.gitignore
    git add sights .github/workflows/sights.yml && git commit -m "Sights: monthly release" && git push

The push starts the first run (about an hour); then check the release `sights` and its `log.txt`.

### Licence

Natural Earth: public domain. Wikidata: CC0. Attribution is not required; the app shows
"Data: Wikidata, Natural Earth", and `manifest.json` carries
"Natural Earth: public domain; Wikidata: CC0" in `licence`.

### Known data errors, to correct in the converter

- Rivers: Natural Earth lines with one QID or one name are joined however far apart they are; about
  75 rivers have parts more than 100 km away, mostly other rivers of the same name (Colorado of
  Argentina, Q270627, with the one of Arizona and Utah; Red, White, Black, Churchill…). Polygons are
  already told apart (`JOIN_*` in `convert.py`); for lines real gaps (Yenisey, Congo) need care.
- Ranges put together from several polygons have their area (km²) where the length (km) belongs:
  Western Ghats (Q4527), Transantarctic Mountains (Q319671), Cordillera Blanca (Q804330).
- "Alkaline" lakes of Natural Earth stay salt lakes when Wikidata does not say that they are fresh.
  Probably fresh, to be checked: Lagoa Mirim (Q876280), Har Nuur (Q1445991), Airag Lake (Q2426550),
  Lake Chamo (Q1060962), Lake Abaya (Q304933), Lake Hammar (Q2668029), Malheur Lake (Q3215037). The
  other way round, some lakes that Wikidata calls salt are "lake" (North Aral Sea, Q3358037).
- The outline of the IJsselmeer (Q4121) includes the Markermeer: one polygon in Natural Earth.
- The Chukotka Mountains (Q1112796) end in a straight line at 180°: Natural Earth has no eastern part.
