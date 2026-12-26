#!/usr/bin/env bash
# adsb.lol day archives + VRS standing data -> route and times by flight number. Format: FORMAT.md.
#
#   ./flights.sh days
#        for each of the last 28 days without a day list in the release "flights-days", newest first:
#        download the archive (2.8 GB), observe.py, upload the list (about 1 MB), delete the archive.
#        At most MAX_DAYS lists and MAX_MINUTES per run; what is left is done by the next run. Lists
#        older than 35 days are deleted.
#   ./flights.sh build [out-dir]
#        unit tests; the newest route table; all day lists; build.py; release gates (check_out.py)
#        against the branch "flights". On a failed gate out-dir/v1 is removed, so publish keeps the
#        previous edition.
#   ./flights.sh publish [out-dir]
#        out-dir/v1, FORMAT.md and a README as the only commit of the branch "flights" (force-push of
#        that branch), if the content differs.
#
# days and build need gh with GH_TOKEN, publish needs a git checkout that may push; run inside the repo.
# Env (all optional):
#   WORK_DIR=work       downloads and day lists
#   DAYS_DIR            folder with day lists: build uses it and downloads none
#   STANDING            .tar.gz or folder of the route table: build downloads none
#   PREV_DIR            v1 folder of the previous edition; "none" = no comparison. Unset: the branch "flights"
#   MAX_DAYS=14  MAX_MINUTES=240  JOBS=4
#   MIN_RATIO=0.9  MAX_CHANGED=0.1    limits against the previous edition
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
TAG=flights-days
BRANCH=flights
PY=(python3 -I -B)      # -B: no __pycache__ next to the scripts
WORK="${WORK_DIR:-work}"

usage() { echo "usage: $0 days | build [out-dir] | publish [out-dir]" >&2; exit 2; }
[ $# -ge 1 ] && [ $# -le 2 ] || usage
cmd="$1"
OUT="${2:-out}"
TMPD="$(mktemp -d)"
trap 'rm -rf "${TMPD:?}"' EXIT

ts() { date -u +%FT%TZ; }

# Names of the lists in the release, one per line; no release yet: nothing. Any other error ends the run.
have_days() {
  if ! gh release view "$TAG" --json assets -q '.assets[].name' >"$TMPD/assets" 2>"$TMPD/err"; then
    grep -qi "not found" "$TMPD/err" || { cat "$TMPD/err" >&2; exit 1; }
    : >"$TMPD/assets"
  fi
  grep -E '^[0-9]{4}-[0-9]{2}-[0-9]{2}\.tsv\.gz$' "$TMPD/assets" | sort || true
}

# The dates from $1 to $2 days before today (UTC), newest first.
dates() {
  "${PY[@]}" -c 'import datetime, sys
now = datetime.datetime.now(datetime.timezone.utc).date()
for i in range(int(sys.argv[1]), int(sys.argv[2]) + 1): print(now - datetime.timedelta(days=i))' "$1" "$2"
}

standing() {
  if [ -n "${STANDING:-}" ]; then echo "$STANDING"; else "${PY[@]}" "$HERE/fetch.py" standing --dir "$WORK/raw"; fi
}

days() {
  local table day rc made=0 failed=0 began=$SECONDS parts=() oldest
  mkdir -p "$WORK/raw" "$WORK/new"
  have_days >"$TMPD/have"
  echo "$(ts) $(wc -l <"$TMPD/have" | tr -d ' ') day lists in the release"
  gh release view "$TAG" >/dev/null 2>&1 || gh release create "$TAG" --latest=false --title "Flights: day lists" --notes \
"For SkyPin, intermediate data: the flights of airlines seen on each of the last 28 days (callsign, airports, take-off and landing), made from the daily archives of adsb.lol. No aircraft addresses or registrations. Format: flights/observe.py. The files for the app are on the branch \"$BRANCH\".

Data: adsb.lol contributors, Open Database License (ODbL) 1.0, https://opendatacommons.org/licenses/odbl/1-0/. These lists are under the same licence."
  table="$(standing)"
  while read -r day <&3; do
    grep -qx "$day.tsv.gz" "$TMPD/have" && continue
    if [ "$made" -ge "${MAX_DAYS:-14}" ] || [ $((SECONDS - began)) -ge $((${MAX_MINUTES:-240} * 60)) ]; then
      echo "$(ts) limit reached, the rest is for the next run"; break
    fi
    echo "$(ts) $day"
    rc=0
    "${PY[@]}" "$HERE/fetch.py" day "$day" --dir "$WORK/raw" >"$TMPD/parts" || rc=$?
    if [ "$rc" = 0 ]; then
      parts=()
      while read -r p; do parts+=("$p"); done <"$TMPD/parts"
      nice "${PY[@]}" "$HERE/observe.py" --day "$day" --standing "$table" --jobs "${JOBS:-4}" \
        --out "$WORK/new/$day.tsv.gz" "${parts[@]}" || rc=$?
      if [ "$rc" = 0 ]; then
        gh release upload "$TAG" "$WORK/new/$day.tsv.gz" --clobber
        made=$((made + 1))
      fi
    fi
    # Without the archive's day the others are still of use; the next run tries again.
    [ "$rc" = 0 ] || echo "$(ts) $day: no list (exit code $rc)"
    [ "$rc" = 0 ] || [ "$rc" = 3 ] || failed=$((failed + 1))
    if [ "$failed" -ge 3 ]; then echo "$(ts) three days failed: stopping"; rm -f "$WORK"/raw/v*.tar*; exit 1; fi
    rm -f "$WORK"/raw/v*.tar* "$WORK/new/$day.tsv.gz"
    sleep 5
  done 3< <(dates 1 28)
  oldest="$(dates 35 35)"
  while read -r f <&3; do
    if [[ "${f%.tsv.gz}" < "$oldest" ]]; then echo "delete $f"; gh release delete-asset "$TAG" "$f" --yes; fi
  done 3<"$TMPD/have"
  echo "$(ts) $made new day lists"
}

# The published edition into $TMPD/prev; 1 = there is no branch yet.
fetch_previous() {
  local rc=0
  git ls-remote --exit-code origin "refs/heads/$BRANCH" >/dev/null || rc=$?
  [ "$rc" != 2 ] || return 1
  [ "$rc" = 0 ] || exit 1
  mkdir -p "$TMPD/prev"
  # "|| exit": set -e does not count inside a condition
  git fetch -q --depth 1 origin "refs/heads/$BRANCH" || exit 1
  git -C "$(git rev-parse --show-toplevel)" archive FETCH_HEAD v1 | tar -xf - -C "$TMPD/prev" || exit 1
}

build() {
  local table lists prev=""
  mkdir -p "$OUT" "$WORK/raw"
  rm -rf "${OUT:?}/v1"
  echo "$(ts) flights build, $(python3 --version 2>&1)"
  echo "$(ts) unit tests"
  "${PY[@]}" "$HERE/test_flights.py"
  table="$(standing)"
  lists="${DAYS_DIR:-}"
  if [ -z "$lists" ]; then
    lists="$WORK/days"
    rm -rf "${lists:?}"; mkdir -p "$lists"
    [ -z "$(have_days)" ] || gh release download "$TAG" --pattern '*.tsv.gz' --dir "$lists"
  fi
  if [ ! -s "$HERE/airport-zones.tsv" ] && [ ! -d "$HERE/../../android" ]; then
    gh release download airports --pattern airport-zones.tsv --dir "$HERE"
  fi
  echo "$(ts) build from $(find "$lists" -name '*.tsv.gz' | wc -l | tr -d ' ') day lists"
  "${PY[@]}" "$HERE/build.py" --standing "$table" --days "$lists" --out "$OUT"
  if [ -n "${PREV_DIR:-}" ]; then
    [ "$PREV_DIR" = none ] || prev="$PREV_DIR"
  elif fetch_previous; then
    prev="$TMPD/prev/v1"
  fi
  echo "$(ts) release gates (previous edition: ${prev:-none})"
  if ! "${PY[@]}" "$HERE/check_out.py" "$OUT/v1" ${prev:+--prev "$prev"} \
      --min-ratio "${MIN_RATIO:-0.9}" --max-changed "${MAX_CHANGED:-0.1}"; then
    rm -rf "${OUT:?}/v1"
    exit 1
  fi
  echo "$(ts) done"
}

# One commit without a parent, made next to the checkout's own index and files.
publish() {
  local tree commit old
  [ -s "$OUT/v1/airlines.tsv" ] || { echo "no files: keeping the previous edition"; return 0; }
  mkdir -p "$TMPD/tree"
  cp -R "$OUT/v1" "$HERE/FORMAT.md" "$TMPD/tree/"
  cat >"$TMPD/tree/README.md" <<'EOF'
# Routes and usual times by flight number

For the app SkyPin; made by `flights/` on the main branch, format: `FORMAT.md`. This branch is
replaced as a whole with every edition and has no history.

- Observed flights and times: [adsb.lol](https://adsb.lol) contributors, daily archives, Open Database License 1.0.
- Routes: [Virtual Radar Server standing data](https://github.com/vradarserver/standing-data), CC0 1.0.

These files are a derived database, under the [Open Database License 1.0](https://opendatacommons.org/licenses/odbl/1-0/).
No warranty: not for navigation or operational use.
EOF
  tree="$(export GIT_DIR GIT_INDEX_FILE="$TMPD/index"; GIT_DIR="$(git rev-parse --absolute-git-dir)"
    cd "$TMPD/tree" && git --work-tree=. add -A -f . && git write-tree)"
  old="$(git ls-remote origin "refs/heads/$BRANCH" | cut -f1)"
  if [ -n "$old" ] && git fetch -q --depth 1 origin "refs/heads/$BRANCH" && [ "$(git rev-parse 'FETCH_HEAD^{tree}')" = "$tree" ]; then
    echo "same content as the published edition: nothing to publish"; return 0
  fi
  commit="$(git -c user.name=flights-build -c user.email=flights-build@users.noreply.github.com \
    commit-tree "$tree" -m "Flights: $(sed -n 's/^# Observed until //p' "$OUT/v1/airlines.tsv")")"
  git push --quiet --force origin "$commit:refs/heads/$BRANCH"
  echo "published $commit"
}

case "$cmd" in
  days) days ;;
  build) build ;;
  publish) publish ;;
  *) usage ;;
esac
