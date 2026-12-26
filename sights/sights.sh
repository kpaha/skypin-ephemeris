#!/usr/bin/env bash
# Natural Earth + Wikidata -> SkyPin sights files, published as assets of the GitHub release
# tagged "sights". Format: FORMAT.md.
#
#   ./sights.sh build [--reuse-raw DIR] [out-dir]
#        unit tests; download Natural Earth (pinned version) and Wikidata into RAW_DIR; convert
#        into out-dir; release gates (check_out.py). On a failed gate manifest.json is removed,
#        so publish keeps the previous release. --reuse-raw DIR (or env REUSE_RAW) converts an
#        existing raw folder (layout of raw/, README) without downloading anything.
#   ./sights.sh publish [out-dir]
#        upload the files named in out-dir/manifest.json, then manifest.json, delete *.bin.gz
#        assets no longer in the manifest, upload stats.json and log.txt; needs gh with
#        GH_TOKEN, run inside the repo or with GH_REPO=owner/name
#
# Env (all optional):
#   RAW_DIR          raw data folder for downloads (default work/raw; CI caches it)
#   NE_VERSION       Natural Earth version (default: fetch_ne.py DEFAULT_VERSION)
#   WD_DATE          Wikidata run folder name; default: the latest folder of the current UTC month
#                    in RAW_DIR/wikidata (resumes an interrupted run), else today (UTC)
#   PREV_MANIFEST    manifest.json of the published release for the object-count gate; "none" = no
#                    previous release. Unset: downloaded from release "sights" with gh if gh is
#                    installed and authenticated, else the floor applies
#   MIN_RATIO=0.8    objects must be >= MIN_RATIO x the previous release ...
#   MIN_OBJECTS=25000  ... or >= MIN_OBJECTS when there is no previous release
#   MAX_BASE_BYTES=6000000  MAX_NAMES_BYTES=3000000  MAX_SHAPES_BYTES=3500000   gzip size budget (PLAN §19: 3–6 MB, 2–3 MB)
#   BUILD_OK=0       makes publish upload only log.txt
# Uses bash, python3 (standard library) and, for publish and the previous manifest, gh.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
TAG=sights
PY=(python3 -I -B)   # -B: no __pycache__ next to the scripts

usage() { echo "usage: $0 build [--reuse-raw DIR] [out-dir] | publish [out-dir]" >&2; exit 2; }
cmd="${1:-}"; [ $# -gt 0 ] && shift
REUSE="${REUSE_RAW:-}"; OUT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --reuse-raw) [ $# -ge 2 ] || usage; REUSE="$2"; shift 2 ;;
    --reuse-raw=*) REUSE="${1#*=}"; shift ;;
    -*) usage ;;
    *) [ -z "$OUT" ] || usage; OUT="$1"; shift ;;
  esac
done
OUT="${OUT:-out}"

ts() { date -u +%FT%TZ; }
manifest_get() {   # manifest_get FILE EXPR  (EXPR in python, m = the manifest)
  "${PY[@]}" -c 'import json,sys; m=json.load(open(sys.argv[1])); print(eval(sys.argv[2]))' "$1" "$2"
}

build() {
  local raw ne wd prev
  mkdir -p "$OUT"
  TMPD="$(mktemp -d)"
  trap 'rm -rf "$TMPD"' EXIT
  echo "$(ts) sights build, $(python3 --version 2>&1)"

  echo "$(ts) unit tests"
  "${PY[@]}" "$HERE/test_convert.py"

  ne="${NE_VERSION:-$("${PY[@]}" -c 'import sys; sys.path.insert(0, sys.argv[1]); import fetch_ne; print(fetch_ne.DEFAULT_VERSION)' "$HERE")}"
  if [ -n "$REUSE" ]; then
    [ -d "$REUSE/naturalearth/$ne" ] && [ -d "$REUSE/wikidata" ] || {
      echo "ERROR: $REUSE has no naturalearth/$ne or wikidata folder" >&2; exit 2; }
    raw="$(cd "$REUSE" && pwd)"
    wd="${WD_DATE:-$(ls "$raw/wikidata" | grep -E '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' | sort | tail -1 || true)}"
    [ -n "$wd" ] || { echo "ERROR: no Wikidata run in $raw/wikidata" >&2; exit 2; }
    echo "$(ts) reusing raw data in $raw (Natural Earth $ne, Wikidata $wd), nothing downloaded"
  else
    raw="${RAW_DIR:-work/raw}"
    mkdir -p "$raw/wikidata"
    raw="$(cd "$raw" && pwd)"
    wd="${WD_DATE:-$(ls "$raw/wikidata" | grep -E "^$(date -u +%Y-%m)-[0-9]{2}$" | sort | tail -1 || true)}"
    wd="${wd:-$(date -u +%F)}"
    echo "$(ts) download Natural Earth $ne into $raw"
    SIGHTS_RAW="$raw" "${PY[@]}" "$HERE/fetch_ne.py" --version "$ne"
    echo "$(ts) download Wikidata, run $wd (finished answers in the folder are kept)"
    SIGHTS_RAW="$raw" "${PY[@]}" "$HERE/fetch_wikidata.py" --date "$wd"
  fi
  # A layer missing from the CDN would make convert.py silently drop a whole kind of object.
  local missing
  missing=$(manifest_get "$raw/MANIFEST.json" "' '.join(m.get('naturalearth', {}).get('$ne', {}).get('missing', []))" 2>/dev/null || true)
  if [ -n "$missing" ]; then
    echo "ERROR: Natural Earth $ne layers missing: $missing" >&2; exit 1
  fi

  echo "$(ts) convert"
  rm -f "$OUT"/*.bin.gz "$OUT/manifest.json" "$OUT/stats.json" "$OUT/report-objects.tsv.gz"
  SIGHTS_RAW="$raw" "${PY[@]}" "$HERE/convert.py" --ne "$ne" --wd "$wd" --out "$OUT" \
    --date "$(date -u +%F)"

  # Previous release's manifest for the object-count gate.
  prev=""
  if [ -n "${PREV_MANIFEST:-}" ]; then
    [ "$PREV_MANIFEST" = none ] || prev="$PREV_MANIFEST"
  elif command -v gh >/dev/null 2>&1 && { [ -n "${GH_TOKEN:-}" ] || gh auth status >/dev/null 2>&1; }; then
    if gh release download "$TAG" --pattern manifest.json --dir "$TMPD" >/dev/null 2>&1; then
      prev="$TMPD/manifest.json"
    else
      echo "no previous release \"$TAG\" reachable"
    fi
  fi
  echo "$(ts) release gates (previous manifest: ${prev:-none})"
  if ! "${PY[@]}" "$HERE/check_out.py" "$OUT" ${prev:+--prev "$prev"} \
      --min-ratio "${MIN_RATIO:-0.8}" --floor "${MIN_OBJECTS:-25000}" \
      --max-base "${MAX_BASE_BYTES:-6000000}" --max-names "${MAX_NAMES_BYTES:-3000000}" \
      --max-shapes "${MAX_SHAPES_BYTES:-3500000}"; then
    rm -f "$OUT/manifest.json"
    exit 1
  fi
  echo "$(ts) done: $(manifest_get "$OUT/manifest.json" 'm["objects"]') objects," \
       "$(ls "$OUT"/*.bin.gz | wc -l | tr -d ' ') files, $(du -ch "$OUT"/*.bin.gz | tail -1 | cut -f1)," \
       "Natural Earth $ne, Wikidata $wd"
}

publish() {
  if ! gh release view "$TAG" >/dev/null 2>&1; then
    gh release create "$TAG" --title "Sights: what is visible from the window (Natural Earth + Wikidata)" --notes \
"Monthly conversion for SkyPin's \"what is visible from the window\": one world base file (objects, 1° point grid, country/region/sea polygons), one names file per app language and the outlines of the objects. Start from manifest.json. Format: sights/FORMAT.md in this repository.

Data: Natural Earth (public domain) and Wikidata (CC0). Attribution is not required; the app shows \"Data: Wikidata, Natural Earth\"."
  fi
  if [ "${BUILD_OK:-1}" = "1" ] && [ -s "$OUT/manifest.json" ]; then
    local new old stale
    new=$(manifest_get "$OUT/manifest.json" '"\n".join(f["name"] for f in m["files"] + [m["shapes"]])')
    echo "uploading $(echo "$new" | wc -l | tr -d ' ') files"
    # Data files first, manifest last, so a reader never sees a manifest that points at missing files.
    echo "$new" | sed "s|^|$OUT/|" | xargs -n 50 gh release upload "$TAG" --clobber
    gh release upload "$TAG" "$OUT/manifest.json" --clobber
    old=$(gh release view "$TAG" --json assets -q '.assets[].name')
    stale=$(comm -23 <(echo "$old" | grep '\.bin\.gz$' | sort) <(echo "$new" | sort) || true)
    for f in $stale; do echo "delete stale $f"; gh release delete-asset "$TAG" "$f" --yes; done
    if [ -s "$OUT/stats.json" ]; then gh release upload "$TAG" "$OUT/stats.json" --clobber; fi
  else
    echo "build failed or no manifest: keeping the previous sights files"
  fi
  if [ -s "$OUT/log.txt" ]; then gh release upload "$TAG" "$OUT/log.txt" --clobber; fi
  echo "published"
}

case "$cmd" in
  build) build ;;
  publish) publish ;;
  *) usage ;;
esac
