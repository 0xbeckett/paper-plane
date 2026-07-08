# Paper Plane v2 — asset-rig stop-motion

A ~45-second silent papier-mache short. A little folded-newsprint plane keeps
trying to fly and crumpling on a cozy tabletop by a window — again, and again,
and again — until it finally catches an updraft and the world opens up into open
paper-mache sky.

This is a **remake of the original Paper Plane** (`0xbeckett/paper-plane`) on the
**asset-rig loop** proven in `0xbeckett/stopmotion-pipeline` (VIDPIP-2). The model
only ever generates **isolated papier-mache parts**; **code** does all
composition, rigging, camera, physics and the deterministic render.

## The loop

```
1. assets   art-gen ONLY: one clean isolated papier-mache object per call
            (`beckett image ... --transparent`). Tiny gen count (4 assets).
            The model NEVER composes a scene or a per-frame image.

2. render   code loads the parts, drives every camera move, the flight/crumple
            physics and the dissolve/reveal, composites with Pillow, and encodes
            an mp4 with ffmpeg (fast CPU preset, heartbeat every frame).

3. assert   geometry + ffprobe checks are the source of truth (no vision score).
```

### 1. Isolated assets (the only art-gen step)

Four parts, each generated **once** as a single clean object — never a composed
scene, never a frame of the film:

| asset | kind | role |
|-------|------|------|
| `assets/parts/plane.png` | transparent RGBA cutout | the pristine paper plane |
| `assets/parts/plane_crumple.png` | transparent RGBA cutout | the crumpled wad after a crash |
| `assets/parts/table_plate.png` | full-frame plate | the confined little tabletop world |
| `assets/parts/sky_plate.png` | full-frame plate | the open sky the world reveals |

They are produced with `beckett image "<isolated-object prompt>" --transparent`
(prompts live in `ASSET_SPEC` in `paper_plane.py`). Re-running `assets` reuses
existing files, so the render never depends on the network; `--force`
regenerates. `assert` proves the cutouts really are isolated (transparent
corners, don't fill the frame) and the plates are full-frame landscape.

### 2. Code owns all motion (the model never composes a frame)

Everything you see move is a pure function of time in `paper_plane.py`:

- **Camera** — a virtual camera crops/pushes/tilts a window out of each source
  plate (`crop_plate`). The slow push-in on the desk, the tilt up into the sky —
  all code.
- **Flight** — each launch is a two-segment Bézier arc that decelerates on the
  way up and accelerates on the way down, so it reads like gravity on a light
  paper plane. The plane's nose is aimed along its travel direction (`nose()`).
- **Crumple physics** — on impact the plane pitches nose-down, squashes, and
  cross-fades from the pristine cutout into the crumpled-wad cutout, which does a
  couple of damped paper bounces and settles (`attempt`, `_crumple_settle`). Each
  new try unfolds the wad back into a plane.
- **Contact shadow** — a soft code-generated blob grounds the plane on the desk
  and fades as it climbs.
- **The reveal** — a temporal **cross-dissolve** from the table plate to the sky
  plate while the camera tilts up (`draw_frame` + `reveal`).

The whole film is one beat table (`build_timeline`): `establish → attempt_1 →
attempt_2 → attempt_3 → catch → reveal`, 45s total.

### 3. Deterministic render + assertions

`render` composites every frame with Pillow and encodes with
`ffmpeg -c:v libx264 -preset ultrafast -crf 26 -pix_fmt yuv420p`. It prints a
heartbeat for every frame and every step, so a long silent render never trips the
no-activity alarm. `assert` re-checks asset isolation, the timeline invariants
(every attempt fully crumples; the reveal completes its dissolve; the final swoop
produces a real scale surge) and the mp4's resolution/fps/duration via `ffprobe`,
and writes `output/validation_summary.json`. **Pass/fail code is the source of
truth — no model or vision score.**

## What improved vs the v1 cut

The v1 short was half-baked and leaned on image generation, with two visible
flaws called out on the cut. Both are fixed here, structurally:

1. **The ugly seam wall in the reveal is gone.** v1 revealed the wider world with
   wall geometry that left a hard seam eating the frame. v2 has *no wall at all*:
   the reveal is a pure **temporal cross-dissolve** between two isolated plates
   (`table_plate → sky_plate`) with a camera tilt. There is no geometry that can
   seam, so nothing eats the frame. (Asserted: the dissolve reaches `reveal≈1`.)
2. **The final swoop now earns the ending.** v1's last swoop was limp. v2's swoop
   is a big banking Bézier with a genuine **ease-in (cubic) acceleration** and a
   **scale surge** as the plane rushes toward camera against the god-rays, then
   rockets up and off — leaving it a tiny free speck in open sky. (Asserted: peak
   plane scale ≥ 2.0, i.e. a real payoff, not a drift-off.)

And structurally: v1 leaned on per-frame/scene generation; v2 generates only 4
isolated parts and lets code compose deterministically — cheaper, reproducible,
and directable frame-by-frame.

## Run it end to end

```bash
python3 -m pip install -r requirements.txt   # Pillow; needs ffmpeg + ffprobe on PATH
make all            # assets (reused if present) + render + assert
# or step by step:
make assets         # isolated art-gen via `beckett image` (writes rig_metadata.json)
make render         # deterministic composite + mp4
make assert         # geometry + ffprobe validation
```

Outputs:

- `output/paper_plane.mp4` — the short
- `output/validation_summary.json` — pass/fail report + mp4 sha256

## Render scale, heartbeats and the guardrail

Heavy silent renders can trip the worker no-activity alarm and the 600s cap. This
pipeline stays safe by design:

- **Fast encoder preset** (`libx264 -preset ultrafast`) and a small working
  resolution.
- **A heartbeat every frame** plus a wall-clock heartbeat at least every ~15s.
- **Smoke-scale defaults** (`768x432 @ 24fps`) render the **full 45s** in well
  under two minutes on CPU — comfortably inside one worker pass.

If you need a heavier delivery cut, bump quality:

```bash
python3 paper_plane.py render --width 1280 --fps 24      # 720p full cut  (make full)
```

If a given machine can't finish the full cut in one pass, render and validate a
**representative slice** instead (the renderer supports `--start`/`--end` in
seconds) and produce the full cut offline:

```bash
python3 paper_plane.py render --start 30 --end 45        # just the catch + reveal
```

`validation_summary.json` records `rendered_slice_seconds`, `full_story_seconds`
and `is_full_render` so it's always clear whether a full cut or a slice was
validated.
