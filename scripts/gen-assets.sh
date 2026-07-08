#!/usr/bin/env bash
# Generate the cohesive papier-mâché asset SET once, up front.
# All assets share one style so they read as one world. Reused as ThreeJS
# textures/sprites — never regenerated per frame.
set -u
cd "$(dirname "$0")/.."
OUT="$PWD/assets"
mkdir -p "$OUT"

STYLE="Semi-realistic papier-mache miniature art. Handmade paper texture, soft matte finish, visible paper fibers and gentle creases, warm tactile studio lighting, soft natural shadows. Muted earthy palette: kraft paper browns, warm cream, sage green, dusty sky blue, soft terracotta. NOT claymation, NOT glossy plastic, NOT flat cartoon vector. No text, no words, no letters, no logos, no watermark, no signature."

gen() { # name  size  extraflags  prompt
  local name="$1"; local size="$2"; local extra="$3"; local prompt="$4"
  echo "[gen] START $name ($size) $(date +%T)"
  beckett image "$prompt $STYLE" --size "$size" $extra --out "$OUT/$name.png" \
    && echo "[gen] DONE  $name $(date +%T)" \
    || echo "[gen] FAIL  $name $(date +%T)"
}

gen plane-side 1024x1024 --transparent \
"A single folded paper airplane, classic dart fold, shown in exact side profile with the nose pointing to the right and wings crisply folded. Made of handmade cream-colored paper with subtle papier-mache texture and soft fold shadows. Centered and isolated on a fully transparent background." &

gen plane-ball 1024x1024 --transparent \
"A crumpled ball of cream paper, tightly scrunched with many creases and deep folds, handmade papier-mache texture, soft self-shadows, isolated on a fully transparent background." &

gen ground 1536x1024 "" \
"A warm empty tabletop surface of soft speckled kraft paper, viewed from a gentle low angle so it recedes toward the back, evenly and softly lit, clean and minimal, warm cream and light-brown tones, tactile handmade paper grain across the whole surface." &

wait
gen backdrop 1536x1024 "" \
"A soft, cozy, out-of-focus interior wall as a background: warm cream and tan paper wall with gentle diffuse window light coming from the left, intimate, minimal and empty, blurred shallow depth of field, papier-mache craft aesthetic." &

gen landscape 1536x1024 "" \
"A wide handmade papier-mache miniature landscape seen from slightly above: rolling green paper hills, a few tiny textured paper trees, a small cluster of little paper cottages in the distance, a soft winding paper path, a low gentle horizon line about one third up the frame, warm late-afternoon sunlight, every surface made of tactile folded and molded paper." &

gen sky 1536x1024 "" \
"A gentle sky made of papier-mache: soft cotton-paper cumulus clouds sculpted from textured white paper, floating on a warm dusty-blue paper gradient, a soft warm sunlight glow near the bottom horizon, tactile handmade paper texture throughout." &

wait
echo "[gen] ALL COMPLETE $(date +%T)"
ls -la "$OUT"
