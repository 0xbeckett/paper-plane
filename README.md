# Paper Plane

A silent ~45s papier-mâché short, driven entirely in ThreeJS. A little paper
airplane keeps trying to fly and keeps crumpling on a tabletop — until it finally
catches, and the camera flies up and out of the intimate scene to reveal a whole
papier-mâché world as the plane swoops across it.

No dialogue, no text, no music (silent). Semi-realistic handmade-paper aesthetic.

## How it's built

The craft principle: **generate the art once, animate it forever in code.** No
per-frame image generation. A small set of cohesive papier-mâché image assets is
generated a single time, then used as textures/sprites on simple ThreeJS geometry
so the camera, motion, timing and the pull-out reveal are all under programmatic
control.

```
assets/            pre-generated papier-mâché art (generated ONCE, reused)
  plane-side.png   folded paper airplane, side profile (transparent)  — the hero
  plane-ball.png   crumpled paper ball (transparent)                  — each crash
  ground.png       warm kraft-paper tabletop
  backdrop.png     cozy lit paper room wall (the intimate scene)
  landscape.png    wide papier-mâché countryside (the reveal)
  sky.png          sculpted-paper clouds + warm horizon
scripts/
  gen-assets.sh    (re)generate the asset set via `beckett image`
  film.mjs         the whole film: scene, camera keyframes, motion, headless render
  render.sh        chunked render + ffmpeg -> mp4 (fast preset, heartbeats)
```

### The beats (`scripts/film.mjs`)

| time      | beat                                                                    |
|-----------|-------------------------------------------------------------------------|
| 0 – 25s   | five failed launches — ballistic hops with growing flutter, each crumpling to a ball on touchdown |
| 25 – 33s  | the turn: one more launch fakes a dip, then catches and climbs true     |
| 33 – 45s  | the wall & tabletop dissolve as the camera cranes up, revealing the wide world; the plane swoops across |

### Rendering

Headless WebGL via [`headless-gl`](https://github.com/stackgl/headless-gl) under
`xvfb-run` (ANGLE), frames encoded to PNG with `sharp`, muxed to mp4 with ffmpeg.

```bash
scripts/render.sh 1280 720 30 paper-plane.mp4     # W H FPS OUT
```

Renders in three bounded chunks (frames are globally indexed so they concatenate),
each printing a heartbeat every ~2.5s so a long render never trips a worker's
no-activity alarm. Output is a silent H.264 mp4, yuv420p, `+faststart`, kept small
enough for a Discord upload.

### Regenerating art

```bash
scripts/gen-assets.sh    # cohesive set, one style, warm earthy palette
```

To iterate on the film (longer cut, a sound pass, retimed beats) edit
`scripts/film.mjs` — the keyframe tables and per-beat functions are at the top of
each section — and re-run `scripts/render.sh`. The art does not need regenerating.
