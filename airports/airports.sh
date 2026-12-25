#!/usr/bin/env bash
# timezone-boundary-builder + airports.csv -> time zones of the airports and of any point, published
# as assets of the GitHub release tagged "airports". Format: FORMAT.md.
#
#   ./airports.sh build [out-dir]
#        unit tests; download the newest release of the polygons into RAW_DIR; convert into out-dir;
#        release gates (check_out.py) against the published files. On a failed gate manifest.json is
#        removed, so publish keeps the previous release.
#   ./airports.sh publish [out-dir]
#        if the content differs from the published one: upload the two files, then manifest.json;
#        always log.txt. Needs gh with GH_TOKEN, run inside the repo or with GH_REPO=owner/name.
#
# Env (all optional):
#   RAW_DIR         folder for the download (default work/raw; CI caches it)
#   TZ_LATEST=1     0 = the pinned release of fetch.py instead of the newest
#   PREV_DIR        folder with the published airport-zones.tsv, zone-map.skyz and manifest.json;
#                   "none" = no comparison (first release, another cell size). Unset: downloaded from
#                   release "airports" with gh if gh is installed and authenticated
#   MAX_AIRPORTS_CHANGED=0.01  MAX_MAP_CHANGED=0.02   shares that may differ from the published files
#   BUILD_OK=0      makes publish upload only log.txt
# Uses bash, python3 (standard library) and, for publish and the previous files, gh.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
TAG=airports
PY=(python3 -I -B)   # -B: no __pycache__ next to the scripts

usage() { echo "usage: $0 build [out-dir] | publish [out-dir]" >&2; exit 2; }
[ $# -ge 1 ] && [ $# -le 2 ] || usage
cmd="$1"
OUT="${2:-out}"
TMPD="$(mktemp -d)"
trap 'rm -rf "${TMPD:?}"' EXIT

ts() { date -u +%FT%TZ; }

# The published files into $TMPD/prev; 1 = there is no release yet. Anything else that fails ends the run.
fetch_previous() {
  if ! gh release view "$TAG" >/dev/null 2>"$TMPD/err"; then
    grep -qi "not found" "$TMPD/err" && return 1
    cat "$TMPD/err" >&2; exit 1
  fi
  gh release download "$TAG" --pattern manifest.json --dir "$TMPD/prev" 2>"$TMPD/err" || {
    grep -qi "no assets" "$TMPD/err" && return 1       # created, nothing published yet
    cat "$TMPD/err" >&2; exit 1; }
  gh release download "$TAG" --pattern airport-zones.tsv --pattern zone-map.skyz --dir "$TMPD/prev" || exit 1
}

build() {
  local latest=(--latest) got release zones prev=""
  mkdir -p "$OUT"
  echo "$(ts) airports build, $(python3 --version 2>&1)"
  echo "$(ts) unit tests"
  "${PY[@]}" "$HERE/test_convert.py"
  [ "${TZ_LATEST:-1}" = 1 ] || latest=()
  got=$("${PY[@]}" "$HERE/fetch.py" ${latest[@]+"${latest[@]}"} --raw "${RAW_DIR:-work/raw}")
  release="${got%% *}"; zones="${got#* }"
  echo "$(ts) convert, polygons $release"
  rm -f "$OUT/airport-zones.tsv" "$OUT/zone-map.skyz" "$OUT/manifest.json"
  "${PY[@]}" "$HERE/convert.py" --zones "$zones" --release "$release" --out "$OUT"
  if [ -n "${PREV_DIR:-}" ]; then
    [ "$PREV_DIR" = none ] || prev="$PREV_DIR"
  elif command -v gh >/dev/null 2>&1 && { [ -n "${GH_TOKEN:-}" ] || gh auth status >/dev/null 2>&1; }; then
    if fetch_previous; then prev="$TMPD/prev"; else echo "no previous release \"$TAG\""; fi
  fi
  echo "$(ts) release gates (previous files: ${prev:-none})"
  if ! "${PY[@]}" "$HERE/check_out.py" "$OUT" ${prev:+--prev "$prev"} \
      --max-airports-changed "${MAX_AIRPORTS_CHANGED:-0.01}" --max-map-changed "${MAX_MAP_CHANGED:-0.02}"; then
    rm -f "$OUT/manifest.json"
    exit 1
  fi
  echo "$(ts) done"
}

# 0 = both manifests describe the same content (however it was packed, whenever it was built)
same_content() {
  "${PY[@]}" -c 'import json,sys
a, b = ([json.load(open(p))["format"]] + [(e["name"], e["rawSha256"]) for e in json.load(open(p))["files"]] for p in sys.argv[1:])
sys.exit(a != b)' "$1" "$2"
}

publish() {
  if [ "${BUILD_OK:-1}" != 1 ] || [ ! -s "$OUT/manifest.json" ]; then
    echo "build failed or no manifest: keeping the previous files"
  elif fetch_previous && same_content "$TMPD/prev/manifest.json" "$OUT/manifest.json"; then
    echo "same content as the published release: nothing to publish"
  else
    gh release view "$TAG" >/dev/null 2>&1 || gh release create "$TAG" --title "Airports: time zones" --notes \
"For SkyPin: the time zone of every airport the app knows, and a map of the zones for any point. Start from manifest.json. Format: airports/FORMAT.md in this repository.

Data: © OpenStreetMap contributors, via timezone-boundary-builder; Open Database License (ODbL) 1.0, https://opendatacommons.org/licenses/odbl/1-0/. The two files are under the same licence. Airport identifiers: OurAirports (public domain)."
    # Data files first, manifest last: until then a reader rejects the new files by their sha256.
    gh release upload "$TAG" "$OUT/airport-zones.tsv" "$OUT/zone-map.skyz" --clobber
    gh release upload "$TAG" "$OUT/manifest.json" --clobber
    echo "published"
  fi
  if [ -s "$OUT/log.txt" ] && gh release view "$TAG" >/dev/null 2>&1; then
    gh release upload "$TAG" "$OUT/log.txt" --clobber
  fi
}

case "$cmd" in
  build) build ;;
  publish) publish ;;
  *) usage ;;
esac
