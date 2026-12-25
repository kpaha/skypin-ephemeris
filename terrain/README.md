# Terrain mirror (ETOPO 2022 → height above ground)

Data for "Реальная высота над землёй и рельеф под нами" in `android/PLAN.md`: download the sources,
convert them into the phone format (`FORMAT.md`), check and publish the result (see "Release").

## Sources and licences

All public domain, no obligations. Attribution is not required; "Relief: NOAA ETOPO 2022" is nice.

| Source | What | File |
|---|---|---|
| [NOAA NCEI ETOPO 2022](https://www.ncei.noaa.gov/products/etopo-global-relief-model) v1, 60″ | surface elevation: land, **ice top**, sea floor (not the "bed" variant) | `ETOPO_2022_v1_60s_N90W180_surface.tif`, 465 969 062 B |
| the same | EGM2008 geoid height (NGA) on the same grid; ETOPO heights refer to it | `ETOPO_2022_v1_60s_N90W180_geoid.tif`, 426 406 081 B |
| [Natural Earth](https://www.naturalearthdata.com) 5.1.2 | land and lake polygons 10m | `ne_10m_land.zip`, `ne_10m_lakes.zip`, 5.6 MB |

ETOPO has no ocean mask, and the sign of the height is not one (Netherlands, Dead Sea, Caspian
lowland): that is what Natural Earth is for.

## Run

    python3 -I fetch.py --list     # names and exact sizes
    python3 -I fetch.py            # ≈ 900 MB into raw/, resumes after a break
    python3 -I fetch.py --check    # offline: are the four files the pinned ones (sha256)
    python3 -I test_convert.py
    python3 -I convert.py          # raw/cache/ (1.5 GB) and raw/out/ (53 MB)
    python3 -I measure.py          # sizes, errors, spot checks
    python3 -I read_terrain.py raw/out 47.45 8.56 11000

Python 3 standard library only, no numpy, also on a CI runner. On a 10-core Mac: download ≈ 20 min
(NOAA gives ≈ 1.2 MB/s), convert 70 s (4.5 CPU minutes), measure 60 s. The output is reproducible
for one `--date` on the same Python and zlib. `raw/` is never committed. Env `TERRAIN_RAW` points
the scripts at another raw folder.

## Files

- `fetch.py` — downloads, checks against pinned sha256, `raw/MANIFEST.json` with URL, size, sha256.
- `geotiff.py` — reader for exactly the GeoTIFF flavour of ETOPO (float32, deflate, predictor 3).
- `grids.py` — decodes to 1′ grids in `raw/cache/`; ocean / land / lake classification.
  **After changing it, delete `raw/cache/`.**
- `convert.py` — base file, tiles, manifest. `--land5 max` stores the highest 1′ cell instead of
  the mean.
- `read_terrain.py` — reference reader. `measure.py` — quality report. `test_convert.py` — tests.
- `terrain.sh` — `build` / `publish`; `check_out.py` — release gates (below).
- `.github/workflows/terrain.yml` — source copy of the workflow of the mirror repository.
- `make_golden.py` — synthetic world and reference answers for the tests of `android/core/terrain`.

## Water

- Ocean = not Natural Earth land and ETOPO ≤ 0. Anything higher is land (small islands, ice
  shelves). Natural Earth land below −10 m that joins the ocean is a coastline mismatch → ocean.
- ETOPO holds the lake **floor** of the Great Lakes, Lake St. Clair, Baikal and the Caspian; the
  converter puts the usual water level there (`LAKE_LEVELS`, `CASPIAN_LEVEL` in `grids.py`, see
  "Water levels"). Other big lakes are already at their surface level (checked: Ladoga, Victoria,
  Tanganyika, Great Slave, Issyk-Kul, Dead Sea). Their depth is not in the files.
- Seven coastal lagoons with invented depths (Lagoa Mirim −346 m) are set to 0.

### Water levels

Checked 2026-12-25. The files need metres above EGM2008, rounded to 1 m. Gauges use other datums, so
satellite altimetry referred to EGM2008 is the second source.

| Water | In the files | Gauges, own datum | Altimetry, EGM2008 (1992–2026 mean) |
|---|---:|---|---|
| Superior | 183 | 183.41 (1918–2025; 2025: 183.30) | 182.95 |
| Michigan–Huron | 176 | 176.45 (2025: 176.27) | Michigan 176.43, Huron 176.12 |
| St. Clair | 175 | 175.05 (2025: 175.05) | none |
| Erie | 174 | 174.18 (2025: 174.22) | 174.33 |
| Ontario | 75 | 74.77 (2025: 74.71) | 74.79 |
| Baikal | 456 | 456–457 allowed in average years | 456.38 |
| Caspian | −29 | −29.41 (end of 2025) | −28.61 (2025), −28.62 (2026) |

- Great Lakes gauges: Canadian Hydrographic Service,
  [historical monthly means, coordinated network](https://www.tides.gc.ca/en/monthly-historical-great-lakes-means),
  IGLD 1985; our mean of the yearly means.
- Baikal: Russian government decree 481 of 2025-04-11 for 2025–2027, Pacific height system (extremes
  455.54–457.85); numbers from the
  [press](https://www.pnp.ru/economics/baykalu-razreshili-ekstremalnyy-podem.html), not from the text
  of the decree.
- Caspian: [Kazhydromet bulletin 1, 2025-12-31](https://kazhydromet.kz/uploads/files_calendar/9684/file/6964d653130b7byul-zimn-1.pdf),
  deep-water part, Baltic 1977 system.
- Altimetry: NASA/USDA G-REALM, [earth.gsfc.nasa.gov/gwm](https://earth.gsfc.nasa.gov/gwm), lakes
  000337, 000335, 000336, 000333, 000334, 000316, 000270, column "EGM2008"; mean of yearly means.

Does the datum matter at 1 m? The gauge and altimetry values differ by up to 0.5 m on the Great
Lakes and by 0.8 m on the Caspian, but every pair above rounds to the same metre. The lakes
themselves move more than that: ±0.5–0.8 m between years.

The sources disagree about Baikal: [DAHITI](https://dahiti.dgfi.tum.de/37/) (TU Munich, altimetry,
geoid EIGEN-6C4) has a mean of 455.43 and the Copernicus DEM (EGM2008) a flat 455.0. 456 stays: it
agrees with G-REALM and the decree, and ETOPO's own shore cells are mostly 456–457. It may be 1 m high.

The Caspian fell by 0.1–0.3 m a year from 2020 to 2025; it will need −30 some day.

## Release (GitHub Actions)

Published in the repository `kpaha/skypin-ephemeris` (scripts under `terrain/`, workflow in
`.github/workflows/terrain.yml`; this directory is the source copy, as for `../sights-mirror`). The
files are the assets of the release tagged `terrain`:

    https://github.com/kpaha/skypin-ephemeris/releases/download/terrain/manifest.json
    https://github.com/kpaha/skypin-ephemeris/releases/download/terrain/terrain-base.bin.gz
    https://github.com/kpaha/skypin-ephemeris/releases/download/terrain/N50E000.bin.gz

Release assets have no folders, so the tiles lie next to the base file and `name` in the manifest is
the last part of the URL. Read the manifest first, check `sha256`. `log.txt` (last run's log) is in
the same release and is not listed in the manifest. 384 assets; GitHub allows 1000 per release.

`terrain.sh build [--reuse-raw DIR] [out]`:

1. unit tests;
2. sources into `RAW_DIR` (default `work/raw`), skipped if all four are there with the pinned sha256;
   `--reuse-raw DIR` (env `REUSE_RAW`) never downloads;
3. `convert.py` into `out` with the fixed date `DATA_DATE` (top of `terrain.sh`), so that a rebuild
   gives the same files. **Raise it when a converter change alters the data**;
4. release gates, `check_out.py`; on any failure `out/manifest.json` is deleted, the build exits 1
   and `publish` keeps the previous release:
   - manifest complete, format version, tile names match their corners, no tile south of 60° S;
   - every file on disk with the listed size, sha256 and `rawBytes`, nothing else in the folder;
   - `read_terrain.py` decodes every file; header, grid, land share, min and max as in the manifest;
   - a tile exactly for each 10° square where the base file has land;
   - base ≤ 4.5 MB (`MAX_BASE_BYTES`), 375–387 tiles, 42–46 MB of tiles;
   - spot checks with tolerances: EHAM, KDEN, SLLP, Dead Sea, Greenland ice top, the lakes above,
     Mariana Trench, open ocean and North Sea read as sea, three geoid points;
   - files differ from the published release (`PREV_MANIFEST`: a file, or `none`; by default
     downloaded with `gh`) only with a new `DATA_DATE`.

`terrain.sh publish [out]` (needs `gh` with `GH_TOKEN`): creates release `terrain` if needed, uploads
only the files whose sha256 differs from the asset's, in batches of 30 with a pause of 60 s (240 s if
more than 450 requests are needed; GitHub allows 80 content requests a minute and 500 an hour), retries a failed
batch, compares the release with the manifest, and only then uploads `manifest.json`, deletes
`*.bin.gz` assets that are not in it and uploads `log.txt`. After an interruption run it again: it
continues. With `BUILD_OK=0` or without a manifest only `log.txt` is replaced. While files are being
**replaced**, the old manifest is still up and the sha256 of files already replaced does not match
it: a client should then fetch the manifest again later.

Local dry run (no network, nothing published):

    PREV_MANIFEST=none ./terrain.sh build --reuse-raw raw /tmp/terrain-out

Workflow: `workflow_dispatch` and pushes to `main` that change `terrain/`; no schedule, the sources
do not change. No secrets: `GITHUB_TOKEN` with `contents: write`. The source archives are cached
(key: hash of `fetch.py`), also when a gate fails. Needs about 3.5 GB of the runner's 14 GB disk.

Deploying the source copy into the mirror repository (by hand, from a clone of
`kpaha/skypin-ephemeris`):

    rsync -a --delete --exclude raw/ --exclude work/ --exclude out/ --exclude .github/ \
          --exclude __pycache__/ --exclude .gitignore <skypin>/backend/terrain-mirror/ terrain/
    mkdir -p .github/workflows
    cp <skypin>/backend/terrain-mirror/.github/workflows/terrain.yml .github/workflows/terrain.yml
    printf 'work/\nout/\n' > terrain/.gitignore
    git add terrain .github/workflows/terrain.yml && git commit -m "Terrain: release" && git push

The push starts the first run; then check the release `terrain` and its `log.txt`. A change of the
workflow file alone does not start a run (Actions → Run workflow).

### Licence

NOAA NCEI ETOPO 2022 with the EGM2008 geoid (NGA) and Natural Earth: public domain. Attribution is not
required; the app may show "Relief: NOAA ETOPO 2022", and `manifest.json` carries "public domain" in
`licence`. The water levels are single numbers from the sources above. Not for navigation.
