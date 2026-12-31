#!/usr/bin/env bash
# Copyright (C) 2026 0xtrsn
# SPDX-License-Identifier: GPL-3.0-or-later
# scanbook.sh - scan a stack (in as many loads as needed) into one PDF
#
#   ./scanbook.sh manual                      auto-crop each page
#   W=140 H=297 ./scanbook.sh manual          fixed page size in mm (as fed)
#   ROTATE=1 ./scanbook.sh manual             landscape pages fed sideways
#   ROTATE=-1 ./scanbook.sh manual            same, if they come out upside down
#
#   FACEDOWN=1 ./scanbook.sh manual           stack loaded face down (default: face up)
#   FORMAT=jpg ./scanbook.sh manual           images only, no PDF (or png, lossless)
#   H=460 ./scanbook.sh manual                auto-crop sheets up to 460 mm (18 in) long
#   MODE=bw ./scanbook.sh manual              color (default), gray, or bw
#   SIDES=1 ./scanbook.sh manual              one side only (default: 2)
#
#   BUTTON=1 ./scanbook.sh manual             scanner's button starts each load
#   ONCE=1 ./scanbook.sh manual               one load, no questions
#
# scanbook-gui.py is a window that runs this script with BUTTON=1.
#
# Lives in Scanbook/bin. Each scan goes to Scanbook/library/NAME/
#   NAME.pdf   the finished book
#   pages/     one image per side
#
# Needs: sudo apt install sane-utils img2pdf qpdf
set -euo pipefail

# Print the name of each ScanSnap, one per line.
find_scanners() {
  local conf found parse="s/^device .\(fujitsu:[^']*\)'.*/\1/p"
  # Fast try: a private SANE config that loads only the Fujitsu driver, so it
  # doesn't wait on webcams and network printers.
  conf="$(mktemp -d)"
  echo fujitsu > "$conf/dll.conf"
  cp /etc/sane.d/fujitsu.conf "$conf/" 2>/dev/null || true
  found="$(SANE_CONFIG_DIR="$conf" scanimage -L 2>/dev/null | sed -n "$parse" || true)"
  rm -rf "$conf"
  # Slow try: the normal search of every driver.
  if [[ -z "$found" ]]; then found="$(scanimage -L 2>/dev/null | sed -n "$parse" || true)"; fi
  if [[ -n "$found" ]]; then echo "$found"; fi
}

if [[ "${1:-}" == --list ]]; then find_scanners; exit 0; fi

name="${1:?usage: scanbook.sh NAME (or --list to show scanners)}"
DPI="${DPI:-300}"
W="${W:-}"
H="${H:-}"
ROTATE="${ROTATE:-0}"
ONCE="${ONCE:-}"
BUTTON="${BUTTON:-}"
FACEDOWN="${FACEDOWN:-}"
FORMAT="${FORMAT:-pdf}"
MODE="${MODE:-color}"
SIDES="${SIDES:-2}"
case "$FORMAT" in
  pdf|jpg) ext=jpg; sane_format=jpeg ;;
  png)     ext=png; sane_format=png ;;
  *) echo "FORMAT must be pdf, jpg or png." >&2; exit 1 ;;
esac
case "$MODE" in
  color) sane_mode=Color ;;
  gray)  sane_mode=Gray ;;
  bw)    sane_mode=Lineart
         # True black and white is 1 bit per pixel, which JPG can't store.
         if [[ "$FORMAT" == jpg ]]; then echo "Black and white can't be JPG; saving PNG."; FORMAT=png; fi
         ext=png; sane_format=png ;;
  *) echo "MODE must be color, gray or bw." >&2; exit 1 ;;
esac
case "$SIDES" in
  2) source="ADF Duplex" ;;
  # A face-up sheet has its printed side toward the scanner's back sensor.
  1) if [[ -n "$FACEDOWN" ]]; then source="ADF Front"; else source="ADF Back"; fi ;;
  *) echo "SIDES must be 1 or 2." >&2; exit 1 ;;
esac
STALL="${STALL:-60}"   # seconds without a new side before giving up on a load

[[ "$name" == */* || "$name" == .* ]] && { echo "NAME can't contain / or start with a dot." >&2; exit 1; }

# Find Scanbook/ from this script's own location, so the folder can be moved.
base="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
book="$base/library/$name"
dir="$book/pages"
out="$book/$name.pdf"

[[ -e "$book" ]] && { echo "$book already exists; pick another name or delete it." >&2; exit 1; }
# Pick the ScanSnap explicitly: with no -d, scanimage may grab a webcam or
# network printer instead. Set DEV=... to override.
# Only one Scanbook may use the scanner at a time; two would block each other.
exec 9>"${XDG_RUNTIME_DIR:-/tmp}/scanbook-$UID.lock"
if ! flock -n 9; then
  echo "Another Scanbook scan is still open. Finish it, or run: pkill -f scanbook.sh" >&2
  exit 1
fi

DEV="${DEV:-}"
if [[ -z "$DEV" ]]; then
  echo "Looking for the scanner..."
  DEV="$(find_scanners | sed -n 1p)"
fi
[[ -n "$DEV" ]] || { echo "No Fujitsu scanner found. Check the lid is open and USB is connected." >&2; exit 1; }
echo "Using $DEV"

mkdir -p "$dir"

opts=(-d "$DEV" --source "$source" --mode "$sane_mode" --resolution "$DPI")
if [[ -n "$W" && -n "$H" ]]; then
  opts+=(--page-width "$W" --page-height "$H" -x "$W" -y "$H")
else
  opts+=(--page-height "${H:-355}" -y "${H:-355}" --swcrop=yes)
fi
if [[ -n "$H" ]] && (( ${H%.*} > 355 )); then
  # Long sheets: hold the page in the scanner's memory, and when cropping
  # automatically, stop at the end of the paper.
  opts+=(--buffermode=On)
  if [[ -z "$W" ]]; then opts+=(--ald=yes); fi
fi
if [[ -n "$W" && -n "$H" ]]; then size="exactly $W x $H mm"; else size="auto-crop, up to ${H:-355} mm long"; fi
echo "Settings: $source, $sane_mode, $DPI dpi, $size"

count() { find "$dir" -name "p*.$ext" | wc -l; }

# Read the button. 0 = pressed, 1 = not pressed, 2 = couldn't reach the scanner.
pressed() {
  local state
  state="$(scanimage -d "$DEV" -A 2>/dev/null 9>&-)" || true
  if [[ "$state" != *'--scan[=(yes|no)]'* ]]; then return 2; fi
  [[ "$state" == *'--scan[=(yes|no)] [yes]'* ]]
}

# Wait for the next load. Returns 1 when the user is done.
next_load() {
  local a="" rc misses=0
  if [[ -n "$BUTTON" ]]; then
    echo "Load sheets and hold the scanner button (or press Enter). Type d and Enter when done."
    while true; do
      rc=0; pressed || rc=$?
      if (( rc == 0 )); then return 0; fi
      if (( rc == 2 )); then misses=$((misses + 1)); else misses=0; fi
      if (( misses == 5 )); then
        echo "Can't read the scanner's button. Is the lid open, and is another program using the scanner?"
      fi
      rc=0; read -r -t 0.3 a || rc=$?
      if (( rc == 0 )); then
        if [[ "$a" == d ]]; then return 1; fi
        return 0   # plain Enter also starts a load
      fi
      # Above 128 means read just timed out. Anything else means our input is
      # gone (the window was killed), so finish instead of running forever.
      if (( rc <= 128 )); then return 1; fi
    done
  fi
  read -rp "Load more and press Enter, or type d when done: " a
  [[ "$a" != d ]]
}

# Scan until the feeder is empty. Auto-crop in the driver can spin forever,
# so stop scanimage if no new side arrives for $STALL seconds.
pid=""
trap '[[ -z "$pid" ]] || kill "$pid" 2>/dev/null || true; rmdir "$dir" "$book" 2>/dev/null || true' EXIT
trap 'exit 130' INT TERM
run_scan() {
  local seen idle=0 n
  seen="$(count)"
  scanimage "${opts[@]}" --format="$sane_format" \
    --batch="$dir/p%04d.$ext" --batch-start=$((seen + 1)) 2>"$errs" 9>&- &
  pid=$!
  while kill -0 "$pid" 2>/dev/null; do
    sleep 1
    n="$(count)"
    if (( n > seen )); then seen=$n; idle=0; echo "  $n sides so far"; else idle=$((idle + 1)); fi
    if (( idle >= STALL )); then
      echo "WARNING: scanner stalled; stopping this load. Check the last sheet." >&2
      kill "$pid" 2>/dev/null || true; sleep 2; kill -9 "$pid" 2>/dev/null || true
      break
    fi
  done
  # scanimage can report an error just because the feeder ran empty,
  # so judge success by whether pages arrived.
  wait "$pid" 2>/dev/null || true
  pid=""
}

scan_load() {
  local try errs
  errs="$(mktemp)"
  for try in 1 2 3 4 5; do
    run_scan
    # The scanner can refuse to open for a moment, e.g. right after a button check.
    grep -q '^scanimage: open of device' "$errs" || break
    if (( try < 5 )); then echo "Scanner is busy; trying again..."; sleep 2; fi
  done
  grep '^scanimage:' "$errs" || true
  if (( try == 5 )) && grep -q 'open of device' "$errs"; then
    echo "Couldn't open the scanner. Close its lid, wait 5 seconds, open it, then start again."
  fi
  rm -f "$errs"
  rm -f "$dir"/*.part
}

# The feeder takes the bottom sheet first and reads its underside first. With a
# face-up stack that is the last page, so the whole load arrives backwards.
# Reverse sides $1..$2 to put it right.
reverse_load() {
  local i f
  for ((i = $1; i <= $2; i++)); do
    printf -v f 'p%04d' "$i"; mv "$dir/$f.$ext" "$dir/tmp-$f.$ext"
  done
  for ((i = $1; i <= $2; i++)); do
    printf -v f 'p%04d' "$i"
    mv "$dir/tmp-$f.$ext" "$dir/$(printf 'p%04d' $(($1 + $2 - i))).$ext"
  done
}

if [[ -n "$BUTTON" ]]; then next_load || { rmdir "$dir" "$book"; exit 0; }; fi
while true; do
  before="$(count)"
  echo "Scanning..."
  scan_load
  now="$(count)"
  if [[ -z "$FACEDOWN" ]]; then reverse_load $((before + 1)) "$now"; fi
  echo "Got $((now - before)) sides this load, $now total."
  if (( SIDES == 2 && now % 2 )); then echo "WARNING: odd number of sides; a sheet was probably cut short."; fi
  if [[ -n "$ONCE" ]]; then break; fi
  next_load || break
done

(( $(count) )) || { echo "Nothing scanned." >&2; rmdir "$dir" "$book"; exit 1; }

if [[ "$FORMAT" != pdf ]]; then
  if [[ "$ROTATE" != 0 ]]; then echo "Note: ROTATE only applies to PDFs."; fi
  echo "Saved $(count) images in $dir"
  exit 0
fi

img2pdf "$dir"/p*."$ext" -o "$book/raw.pdf"
even=90; if [[ "$SIDES" == 1 ]]; then even=-90; fi
case "$ROTATE" in
  1)  qpdf "$book/raw.pdf" "$out" --rotate=-90:1-z:odd --rotate=$(printf %+d "$even"):1-z:even ;;
  -1) qpdf "$book/raw.pdf" "$out" --rotate=+90:1-z:odd --rotate=$(printf %+d $((-even))):1-z:even ;;
  *)  cp "$book/raw.pdf" "$out" ;;
esac
rm "$book/raw.pdf"
echo "Saved $out"
echo "Page images are in $dir; delete them once you're happy."
