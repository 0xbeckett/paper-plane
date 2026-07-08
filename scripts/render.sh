#!/usr/bin/env bash
# Full render pipeline: ThreeJS frame sequence -> mp4.
# Renders in bounded chunks (each heartbeats every ~2.5s via film.mjs) so the
# worker no-activity alarm never trips, then muxes to an mp4 with a FAST preset.
#
#   scripts/render.sh [W] [H] [FPS] [OUT.mp4]
set -eu
cd "$(dirname "$0")/.."

W="${1:-1280}"; H="${2:-720}"; FPS="${3:-30}"; OUT="${4:-paper-plane.mp4}"
XVFB=(xvfb-run -a -s "-screen 0 1280x720x24")

echo "[render] === Paper Plane full render ${W}x${H} @ ${FPS}fps -> ${OUT} ==="
rm -f frames/*.png

# bounded chunks (seconds). Each is its own node process; frames are globally
# indexed so they concatenate seamlessly.
for range in "0 15" "15 30" "30 45"; do
  set -- $range
  echo "[render] --- chunk ${1}s .. ${2}s $(date +%T) ---"
  "${XVFB[@]}" node scripts/film.mjs --start "$1" --end "$2" --fps "$FPS" --w "$W" --h "$H" --outdir frames
done

COUNT=$(ls frames/*.png | wc -l)
echo "[render] rendered ${COUNT} frames $(date +%T)"

# encode: fast preset, warm vignette, yuv420p for universal playback, faststart.
echo "[render] encoding mp4 $(date +%T)"
ffmpeg -y -framerate "$FPS" -pattern_type glob -i 'frames/*.png' \
  -vf "vignette=PI/5,format=yuv420p" \
  -c:v libx264 -preset veryfast -crf 23 -movflags +faststart "$OUT" 2>&1 | tail -3

SZ=$(stat -c%s "$OUT")
echo "[render] DONE ${OUT} bytes=${SZ} ($(numfmt --to=iec "$SZ")) $(date +%T)"
ffprobe -v error -show_entries format=duration -of default=noprint_wrappers=1:nokey=1 "$OUT" | xargs -I{} echo "[render] duration={}s"
