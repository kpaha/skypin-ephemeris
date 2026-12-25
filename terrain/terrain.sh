#!/usr/bin/env bash
# ETOPO 2022 + Natural Earth -> SkyPin terrain files, published as assets of the GitHub release
# tagged "terrain". Format: FORMAT.md.
#
#   ./terrain.sh build [--reuse-raw DIR] [out-dir]
#        unit tests; download the sources into RAW_DIR unless they are there with the pinned
#        sha256; convert into out-dir; release gates (check_out.py). On a failed gate
#        manifest.json is removed, so publish keeps the previous release. --reuse-raw DIR (or env
#        REUSE_RAW) converts an existing raw folder without downloading anything; its cache/ is
#        used if present (delete it after changing grids.py) and created if not.
#   ./terrain.sh publish [out-dir]
#        upload the files of out-dir/manifest.json that the release does not have yet (compared by
#        sha256), check the release, then upload manifest.json, delete *.bin.gz assets no longer in
#        the manifest, upload log.txt; needs gh with GH_TOKEN, run inside the repo or with
#        GH_REPO=owner/name. An interrupted publish continues where it stopped.
#
# Env (all optional):
#   RAW_DIR          raw data folder for downloads (default work/raw; CI caches the archives in it)
#   DATA_DATE        date written into the files, YYYYMMDD (default below)
#   PREV_MANIFEST    manifest.json of the published release; "none" = no previous release. Unset:
#                    downloaded from release "terrain" with gh if gh is installed and authenticated
#   MAX_BASE_BYTES=4500000   gzip size budget of the base file
#   BUILD_OK=0       makes publish upload only log.txt
#   BATCH=30 PAUSE=  files per upload batch; seconds between batches (default 60, or 240 when more
#                    than 450 requests are needed: GitHub allows 80 a minute and 500 an hour)
#   RETRY_WAITS="60 300 900 1800"   seconds to wait before each retry of a failed batch
# Uses bash, python3 (standard library) and, for publish and the previous manifest, gh.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
TAG=terrain
# The sources never change, so the date does not either: a rebuild gives the same files and publish
# has nothing to upload. Raise it when the converter changes the data (check_out.py reminds).
DATA_DATE="${DATA_DATE:-20261225}"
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

build() {
  local raw prev=""
  mkdir -p "$OUT"
  # First of all, so that no failure below can leave an old manifest for publish. The old data
  # files are removed by convert.py.
  rm -f "${OUT:?}/manifest.json"
  TMPD="$(mktemp -d)"
  trap 'rm -rf "${TMPD:?}"' EXIT
  echo "$(ts) terrain build, data date $DATA_DATE, $(python3 --version 2>&1)"

  echo "$(ts) unit tests"
  "${PY[@]}" "$HERE/test_convert.py"

  if [ -n "$REUSE" ]; then
    [ -d "$REUSE" ] || { echo "ERROR: no folder $REUSE" >&2; exit 2; }
    raw="$(cd "$REUSE" && pwd)"
    echo "$(ts) reusing raw data in $raw, nothing downloaded"
    TERRAIN_RAW="$raw" "${PY[@]}" "$HERE/fetch.py" --check
  else
    mkdir -p "${RAW_DIR:-work/raw}"
    raw="$(cd "${RAW_DIR:-work/raw}" && pwd)"
    if ! TERRAIN_RAW="$raw" "${PY[@]}" "$HERE/fetch.py" --check; then
      echo "$(ts) download the sources into $raw"
      TERRAIN_RAW="$raw" "${PY[@]}" "$HERE/fetch.py"
    fi
  fi

  echo "$(ts) convert"
  TERRAIN_RAW="$raw" "${PY[@]}" "$HERE/convert.py" --out "$OUT" --date "$DATA_DATE"

  # Manifest of the published release: changed files need a new data date.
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
      --max-base "${MAX_BASE_BYTES:-4500000}"; then
    rm -f "${OUT:?}/manifest.json"
    exit 1
  fi
  echo "$(ts) done: $(ls "$OUT"/*.bin.gz | wc -l | tr -d ' ') files, $(du -ch "$OUT"/*.bin.gz | tail -1 | cut -f1)"
}

# Assets of the release: name, state, size, "sha256:…" (tab-separated).
remote_assets() {
  local id
  id=$(gh api "repos/{owner}/{repo}/releases/tags/$TAG" --jq .id) || return 1
  gh api --paginate "repos/{owner}/{repo}/releases/$id/assets?per_page=100" \
    --jq '.[] | [.name, .state, (.size | tostring), (.digest // "")] | @tsv'
}

# compare MODE MANIFEST ASSETS -> names, one per line
#   todo      manifest files the release does not have with the same sha256
#   replace   those of them that exist there with other content
#   bad       like todo, but an asset without a digest passes if the size is right
#   stale     *.bin.gz assets that are not in the manifest
compare() {
  "${PY[@]}" - "$@" <<'PYTHON'
import json
import sys
mode, manifest, assets = sys.argv[1:]
with open(manifest, encoding="utf-8") as f:
    m = json.load(f)
want = {e["name"]: e for e in [m["base"]] + m["tiles"]}
have = {}
with open(assets, encoding="utf-8") as f:
    for line in f:
        name, state, size, digest = line.rstrip("\n").split("\t")
        have[name] = (state, int(size), digest)
def same(n, strict):
    e = want[n]
    state, size, digest = have.get(n, ("", 0, ""))
    return state == "uploaded" and size == e["bytes"] and (
        digest == "sha256:" + e["sha256"] or (not digest and not strict))
out = {"todo": [n for n in want if not same(n, True)],
       "replace": [n for n in want if n in have and not same(n, True)],
       "bad": [n for n in want if not same(n, False)],
       "stale": [n for n in have if n.endswith(".bin.gz") and n not in want]}[mode]
sys.stdout.write("".join(n + "\n" for n in sorted(out)))
PYTHON
}

count() { wc -l < "$1" | tr -d ' '; }

upload_batch() {   # upload_batch LIST: file with one path per line
  local wait
  for wait in ${RETRY_WAITS:-60 300 900 1800} last; do
    if tr '\n' '\0' < "$1" | xargs -0 gh release upload "$TAG" --clobber; then return 0; fi
    [ "$wait" = last ] && return 1
    echo "$(ts) upload failed, again in $wait s"
    sleep "$wait"
  done
}

upload_data() {   # returns 1 on any failure: then the manifest must not be uploaded
  local requests pause b first=1
  remote_assets > "$TMPD/before" || return 1
  compare todo "$OUT/manifest.json" "$TMPD/before" > "$TMPD/todo" || return 1
  compare replace "$OUT/manifest.json" "$TMPD/before" > "$TMPD/replace" || return 1
  requests=$(( $(count "$TMPD/todo") + $(count "$TMPD/replace") ))   # replacing = delete + upload
  pause="${PAUSE:-$([ "$requests" -gt 450 ] && echo 240 || echo 60)}"
  echo "$(ts) uploading $(count "$TMPD/todo") files ($(count "$TMPD/replace") replaced), the rest is unchanged"
  if [ -s "$TMPD/todo" ]; then
    sed "s|^|$OUT/|" "$TMPD/todo" | split -l "${BATCH:-30}" - "$TMPD/batch." || return 1
    for b in "$TMPD"/batch.*; do
      [ "$first" = 1 ] || sleep "$pause"
      first=0
      upload_batch "$b" || return 1
      echo "$(ts) uploaded $(count "$b")"
    done
  fi
  remote_assets > "$TMPD/after" || return 1
  compare bad "$OUT/manifest.json" "$TMPD/after" > "$TMPD/bad" || return 1
  if [ -s "$TMPD/bad" ]; then
    echo "ERROR: $(count "$TMPD/bad") assets missing or different after the upload: $(head -5 "$TMPD/bad" | tr '\n' ' ')" >&2
    return 1
  fi
}

upload_log() {
  if [ -s "$OUT/log.txt" ]; then gh release upload "$TAG" "$OUT/log.txt" --clobber; fi
}

publish() {
  local f
  TMPD="$(mktemp -d)"
  trap 'rm -rf "${TMPD:?}"' EXIT
  if ! gh release view "$TAG" >/dev/null 2>&1; then
    gh release create "$TAG" --title "Terrain: height of the ground, ocean depth, geoid (ETOPO 2022)" --notes \
"Data for SkyPin's height above ground: one world base file (land 5′, ocean depth 10′, EGM2008 geoid 1°) and land tiles of 10° × 10° at 1′. Start from manifest.json. Format: terrain/FORMAT.md in this repository.

Data: NOAA NCEI ETOPO 2022 with the EGM2008 geoid (NGA), Natural Earth; all public domain. Attribution is not required; \"Relief: NOAA ETOPO 2022\" is nice. Not for navigation."
  fi
  if [ "${BUILD_OK:-1}" = "1" ] && [ -s "$OUT/manifest.json" ]; then
    # Data files first, manifest last, so a reader never sees a manifest that points at missing files.
    if ! upload_data; then
      echo "ERROR: the data files are not complete, manifest.json not uploaded; run publish again" >&2
      upload_log || true
      exit 1
    fi
    gh release upload "$TAG" "$OUT/manifest.json" --clobber
    compare stale "$OUT/manifest.json" "$TMPD/after" > "$TMPD/stale"
    while IFS= read -r f; do
      echo "delete stale $f"
      gh release delete-asset "$TAG" "$f" --yes < /dev/null
    done < "$TMPD/stale"
  else
    echo "build failed or no manifest: keeping the previous terrain files"
  fi
  upload_log
  echo "published"
}

case "$cmd" in
  build) build ;;
  publish) publish ;;
  *) usage ;;
esac
