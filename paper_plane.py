#!/usr/bin/env python3
"""Paper Plane v2 — asset-rig stop-motion pipeline.

The model/art step ONLY ever generates isolated papier-mache parts (one clean
object per image, transparent or full-frame plate). It NEVER composes a scene or
a per-frame image. All composition, rigging, camera, physics and the reveal are
owned by this code and rendered deterministically to mp4.

Loop (same shape proven in 0xbeckett/stopmotion-pipeline, VIDPIP-2):
  1. assets  -> isolated parts via `beckett image ... --transparent` (tiny gen count)
  2. render  -> load parts + rig metadata, drive camera/flight/crumple/reveal in
                code, composite with Pillow, encode with ffmpeg (fast preset)
  3. assert  -> geometry + mp4 checks are the source of truth (no vision score)

Story: a little papier-mache plane keeps trying to fly and crumpling on a
tabletop until it finally catches an updraft and the world opens up.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

try:
    from PIL import Image, ImageDraw, ImageFilter
except ImportError as exc:  # pragma: no cover
    raise SystemExit("Pillow is required. Install with: python3 -m pip install -r requirements.txt") from exc

ROOT = Path(__file__).resolve().parent
ASSET_DIR = ROOT / "assets" / "parts"
OUTPUT_DIR = ROOT / "output"
FRAME_DIR = OUTPUT_DIR / "frames"
META_PATH = ASSET_DIR / "rig_metadata.json"
VIDEO_PATH = OUTPUT_DIR / "paper_plane.mp4"
VALIDATION_PATH = OUTPUT_DIR / "validation_summary.json"

# --- Isolated assets the art step must provide (one clean object each) ---------
# transparent=True  -> RGBA cutout with clean transparent background
# transparent=False -> full-frame opaque background plate
ASSET_SPEC = {
    "plane": {
        "path": "plane.png",
        "transparent": True,
        "prompt": (
            "A single small paper airplane folded from cream papier-mache newsprint, "
            "matte handmade craft texture, gentle side three-quarter view, nose pointing "
            "up-right, soft even studio lighting, isolated object on a fully transparent "
            "background, no shadow, no table, no scene, centered"
        ),
        "size": "1024x1024",
    },
    "plane_crumple": {
        "path": "plane_crumple.png",
        "transparent": True,
        "prompt": (
            "A tightly crumpled ball of cream papier-mache newsprint paper, a scrunched "
            "wad of a failed paper airplane, matte handmade craft texture, soft even studio "
            "lighting, isolated object on a fully transparent background, no shadow, no "
            "table, no scene, centered"
        ),
        "size": "1024x1024",
    },
    "table_plate": {
        "path": "table_plate.png",
        "transparent": False,
        "prompt": (
            "A handmade papier-mache diorama of a quiet wooden tabletop by a window at "
            "dusk, warm muted tones, a small confined cozy little world, soft shallow "
            "depth, painted paper backdrop of a dim room wall behind the table, everything "
            "sculpted from cream and brown paper mache, matte craft texture, wide landscape "
            "establishing shot, no text"
        ),
        "size": "1536x1024",
    },
    "sky_plate": {
        "path": "sky_plate.png",
        "transparent": False,
        "prompt": (
            "A handmade papier-mache sky filled with big soft layered paper-mache clouds, "
            "bright warm golden morning light breaking through, an expansive open airy world "
            "opening up, sculpted cotton-paper clouds and pale blue paper sky, matte craft "
            "texture, wide landscape shot, sense of freedom and release, no text"
        ),
        "size": "1536x1024",
    },
}
ISOLATED_PARTS = ("plane", "plane_crumple")  # must be transparent cutouts
PLATE_PARTS = ("table_plate", "sky_plate")   # full-frame opaque plates

# --- Deterministic render config (smoke-scale defaults; see README for full) ---
DEFAULT_WIDTH = 768      # 16:9 smoke resolution; --width 1280 for a delivery cut
DEFAULT_FPS = 24         # smooth motion; render stays well under the 600s cap
STORY_SECONDS = 45.0     # the full ~45s silent short
BASE_PLANE_FRAC = 0.16   # plane height as fraction of frame height at scale=1
TABLE_Y = 0.74           # normalised screen y of the tabletop contact line


def heartbeat(message: str) -> None:
    """Emit an immediate progress line so long renders never look idle."""
    print(f"[{time.strftime('%H:%M:%S')}] heartbeat: {message}", flush=True)


# ---------------------------------------------------------------------------
# small math helpers (all pure -> deterministic)
# ---------------------------------------------------------------------------
def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def smoothstep(t: float) -> float:
    t = clamp(t)
    return t * t * (3 - 2 * t)


def ease_in(t: float, p: float = 2.0) -> float:
    return clamp(t) ** p


def ease_out(t: float, p: float = 2.0) -> float:
    return 1 - (1 - clamp(t)) ** p


def bezier2(p0: tuple[float, float], p1: tuple[float, float], p2: tuple[float, float], t: float
            ) -> tuple[float, float]:
    """Quadratic Bezier point."""
    u = 1 - t
    x = u * u * p0[0] + 2 * u * t * p1[0] + t * t * p2[0]
    y = u * u * p0[1] + 2 * u * t * p1[1] + t * t * p2[1]
    return (x, y)


def bezier2_tangent(p0, p1, p2, t) -> tuple[float, float]:
    dx = 2 * (1 - t) * (p1[0] - p0[0]) + 2 * t * (p2[0] - p1[0])
    dy = 2 * (1 - t) * (p1[1] - p0[1]) + 2 * t * (p2[1] - p1[1])
    return (dx, dy)


# ---------------------------------------------------------------------------
# scene state (what the code decides for every frame)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class PlaneState:
    nx: float = 0.30          # normalised screen position (0..1)
    ny: float = TABLE_Y
    angle: float = 0.0        # extra rotation applied to the asset's native heading
    scale: float = 1.0        # size multiplier
    squash: float = 0.0       # vertical compression on impact (0..1)
    crumple: float = 0.0      # blend pristine plane -> crumpled wad (0..1)
    visible: bool = True


@dataclass(frozen=True)
class Camera:
    # crop window over the source plate, in normalised source coords
    u: float = 0.5            # centre u
    v: float = 0.5            # centre v
    zoom: float = 0.9         # fraction of source width shown (smaller = pushed in)


@dataclass(frozen=True)
class Scene:
    plane: PlaneState
    cam: Camera
    reveal: float = 0.0       # 0 = table world, 1 = sky world (cross-dissolve)
    fade: float = 1.0         # 1 = full image, 0 = black (open/close)


# ---------------------------------------------------------------------------
# THE DIRECTOR — pure function of time -> Scene. This is the whole "animation".
# Every camera move, the crumple physics, and the dissolve/reveal live here.
# ---------------------------------------------------------------------------
REST_X = 0.30

# The plane asset's nose points up-right at ~+30 deg (math angle, y-up) in the
# source PNG. `nose(d)` returns the PIL rotation that makes the displayed nose
# point in screen-direction `d` degrees (0=right, +90=up). This is how code aims
# the plane along its travel direction.
ASSET_NOSE_DEG = 30.0
ASSET_LEVEL_ANGLE = -12.0  # a gentle resting sit (nose slightly up-right)


def nose(display_deg: float) -> float:
    return display_deg - ASSET_NOSE_DEG


def _flight(t: float, apex: tuple[float, float], land: tuple[float, float],
            start=(REST_X, TABLE_Y - 0.02)) -> tuple[float, float, float]:
    """A hopeful launch that stalls at an apex and noses down to `land`.

    Returns (nx, ny, angle). Up-leg decelerates (ease_out), down-leg
    accelerates (ease_in) so it reads like real gravity on a light paper plane.
    """
    if t < 0.55:
        tt = ease_out(t / 0.55, 1.7)
        ctrl = (lerp(start[0], apex[0], 0.5), start[1] - (start[1] - apex[1]) * 1.15)
        x, y = bezier2(start, ctrl, apex, tt)
        dx, dy = bezier2_tangent(start, ctrl, apex, tt)
    else:
        tt = ease_in((t - 0.55) / 0.45, 2.1)
        ctrl = (lerp(apex[0], land[0], 0.5), apex[1] - (apex[1] - land[1]) * 0.15)
        x, y = bezier2(apex, ctrl, land, tt)
        dx, dy = bezier2_tangent(apex, ctrl, land, tt)
    heading = math.degrees(math.atan2(-dy, dx))  # y-down screen -> math angle
    return x, y, nose(heading)


def _crumple_settle(t: float) -> tuple[float, float]:
    """After impact: a couple of damped paper bounces. Returns (dy_offset, squash)."""
    # two small bounces decaying to rest on the table
    bounce = abs(math.sin(t * math.pi * 2.4)) * math.exp(-3.2 * t) * 0.05
    squash = max(0.0, 1.0 - t * 1.4) * 0.5  # brief flatten right at contact
    return -bounce, squash


def attempt(local: float, dur: float, apex, land, start_pristine: bool,
            prev_land_x: float = REST_X) -> PlaneState:
    """One full try: (unfold) -> wind-up -> flight -> impact -> crumple -> rest."""
    t = local / dur
    # phase boundaries in fractions of the beat
    P_UNFOLD, P_WIND, P_FLY, P_IMPACT, P_SETTLE = 0.10, 0.18, 0.62, 0.68, 0.80
    if t < P_UNFOLD:
        # last crash's wad unfolds back into a plane while sliding to the launch spot
        k = smoothstep(t / P_UNFOLD)
        crumple = 0.0 if start_pristine else (1 - k)
        return PlaneState(nx=lerp(prev_land_x, REST_X, k), ny=TABLE_Y - 0.01,
                          angle=ASSET_LEVEL_ANGLE, crumple=crumple)
    if t < P_WIND:
        k = smoothstep((t - P_UNFOLD) / (P_WIND - P_UNFOLD))
        return PlaneState(nx=REST_X - 0.01 * k, ny=TABLE_Y - 0.01 - 0.01 * k,
                          angle=nose(15 + 18 * k), scale=1.0 - 0.04 * k)
    if t < P_FLY:
        k = (t - P_WIND) / (P_FLY - P_WIND)
        nx, ny, angle = _flight(k, apex, land)
        return PlaneState(nx=nx, ny=ny, angle=angle, scale=1.0 + 0.05 * math.sin(k * math.pi))
    if t < P_IMPACT:
        # nose pitches down and buries into the table, snap begins
        k = smoothstep((t - P_FLY) / (P_IMPACT - P_FLY))
        return PlaneState(nx=land[0], ny=land[1], angle=nose(lerp(-25, -85, k)),
                          squash=0.6 * k, crumple=0.35 * k)
    if t < P_SETTLE:
        k = (t - P_IMPACT) / (P_SETTLE - P_IMPACT)
        dy, sq = _crumple_settle(k)
        return PlaneState(nx=land[0], ny=land[1] + dy, angle=0.0,
                          squash=sq, crumple=lerp(0.35, 1.0, smoothstep(k)))
    # rest as a settled wad
    return PlaneState(nx=land[0], ny=land[1], angle=0.0, crumple=1.0, scale=0.95)


def establish(local: float, dur: float) -> Scene:
    t = local / dur
    plane = PlaneState(nx=REST_X, ny=TABLE_Y - 0.01, angle=ASSET_LEVEL_ANGLE + 1.2 * math.sin(t * 5))
    # slow, gentle push-in on the little world; open from black
    cam = Camera(u=0.46, v=0.52, zoom=lerp(0.98, 0.86, smoothstep(t)))
    fade = smoothstep(clamp(t / 0.12))
    return Scene(plane=plane, cam=cam, reveal=0.0, fade=fade)


def attempt_scene(local: float, dur: float, apex, land, start_pristine: bool,
                  cam_from: Camera, cam_to: Camera, prev_land_x: float = REST_X) -> Scene:
    plane = attempt(local, dur, apex, land, start_pristine, prev_land_x)
    t = local / dur
    cam = Camera(u=lerp(cam_from.u, cam_to.u, smoothstep(t)),
                 v=lerp(cam_from.v, cam_to.v, smoothstep(t)),
                 zoom=lerp(cam_from.zoom, cam_to.zoom, smoothstep(t)))
    return Scene(plane=plane, cam=cam, reveal=0.0, fade=1.0)


def catch(local: float, dur: float, cam_from: Camera, prev_land_x: float = REST_X) -> Scene:
    """The last try finally catches an updraft: it banks, holds, and rises."""
    t = local / dur
    start = (REST_X, TABLE_Y - 0.02)
    apex = (0.52, 0.30)
    if t < 0.10:                       # unfold wad -> plane, sliding back to launch
        k = smoothstep(t / 0.10)
        plane = PlaneState(nx=lerp(prev_land_x, REST_X, k), ny=TABLE_Y - 0.01,
                           angle=ASSET_LEVEL_ANGLE, crumple=1 - k)
    elif t < 0.20:                     # wind up
        k = smoothstep((t - 0.10) / 0.10)
        plane = PlaneState(nx=REST_X, ny=TABLE_Y - 0.01 - 0.01 * k,
                           angle=nose(15 + 20 * k), scale=1.0 - 0.05 * k)
    else:                              # launch that keeps climbing (no stall)
        k = (t - 0.20) / 0.80
        kk = ease_out(k, 1.6)
        # gentle S-curve rise up and to the right, gaining confidence
        ctrl = (lerp(start[0], apex[0], 0.35), start[1] - (start[1] - apex[1]) * 0.9)
        x, y = bezier2(start, ctrl, apex, kk)
        dx, dy = bezier2_tangent(start, ctrl, apex, kk)
        heading = math.degrees(math.atan2(-dy, dx))
        angle = nose(heading) + 4 * math.sin(k * math.pi * 3)  # gentle confident wobble
        plane = PlaneState(nx=x, ny=y, angle=angle, scale=1.0 + 0.12 * kk)
    # camera tilts up and pushes in a touch, preparing the reveal
    cam = Camera(u=lerp(cam_from.u, 0.5, smoothstep(t)),
                 v=lerp(cam_from.v, 0.36, ease_in(t, 1.6)),
                 zoom=lerp(cam_from.zoom, 0.82, smoothstep(t)))
    return Scene(plane=plane, cam=cam, reveal=0.0, fade=1.0)


def reveal(local: float, dur: float) -> Scene:
    """World opens up: cross-dissolve table->sky (NO wall geometry, so no seam),
    then the plane earns the ending with a real accelerating swoop."""
    t = local / dur
    # cross-dissolve + camera tilt fully up into open sky
    rv = smoothstep(clamp(t / 0.36))
    cam = Camera(u=lerp(0.5, 0.5, t),
                 v=lerp(0.36, 0.30, smoothstep(t)),
                 zoom=lerp(0.82, 0.92, smoothstep(clamp((t - 0.3) / 0.7))))

    if t < 0.30:
        # glide out into the open sky, banking gently, still small
        k = t / 0.30
        x = lerp(0.52, 0.44, smoothstep(k))
        y = lerp(0.30, 0.34, smoothstep(k))
        plane = PlaneState(nx=x, ny=y, angle=nose(lerp(6, -4, k)),
                           scale=lerp(1.12, 1.20, k))
    elif t < 0.82:
        # THE SWOOP — accelerate along a big banking arc, surge toward camera,
        # then rocket up and off. ease_in cubic = a genuine release/acceleration.
        k = (t - 0.30) / 0.52
        kk = ease_in(k, 2.6)
        p0 = (0.44, 0.34)
        p1 = (0.30, 0.66)     # dips down and left, loading the swoop
        p2 = (1.06, -0.14)    # rockets up and off the top-right
        x, y = bezier2(p0, p1, p2, kk)
        dx, dy = bezier2_tangent(p0, p1, p2, kk)
        heading = math.degrees(math.atan2(-dy, dx))
        angle = nose(heading)
        # scale surges near the bottom of the swoop (closest to camera) then shrinks away
        surge = math.sin(clamp(kk) * math.pi)
        scale = lerp(1.20, 0.5, kk) + 1.5 * surge
        plane = PlaneState(nx=x, ny=y, angle=angle, scale=max(0.3, scale))
    else:
        # settle on the open bright sky: the plane is a tiny free speck, rising
        k = (t - 0.82) / 0.18
        x = lerp(0.62, 0.70, smoothstep(k))
        y = lerp(0.22, 0.14, smoothstep(k))
        plane = PlaneState(nx=x, ny=y, angle=nose(22),
                           scale=lerp(0.45, 0.30, smoothstep(k)))
    return Scene(plane=plane, cam=cam, reveal=rv, fade=1.0)  # hold bright to the end


# beat table: (name, seconds, builder). Times are code, not a storyboard image.
def build_timeline() -> list[tuple[str, float, Callable[[float, float], Scene]]]:
    cam_table = Camera(u=0.46, v=0.52, zoom=0.86)
    cam_wide = Camera(u=0.50, v=0.50, zoom=0.94)
    cam_left = Camera(u=0.42, v=0.50, zoom=0.90)
    cam_right = Camera(u=0.56, v=0.48, zoom=0.88)
    return [
        ("establish", 6.0, establish),
        ("attempt_1", 8.0, lambda l, d: attempt_scene(
            l, d, apex=(0.52, 0.44), land=(0.66, TABLE_Y - 0.005),
            start_pristine=True, cam_from=cam_table, cam_to=cam_wide)),
        ("attempt_2", 8.0, lambda l, d: attempt_scene(
            l, d, apex=(0.58, 0.33), land=(0.74, TABLE_Y - 0.005),
            start_pristine=False, cam_from=cam_wide, cam_to=cam_left, prev_land_x=0.66)),
        ("attempt_3", 8.0, lambda l, d: attempt_scene(
            l, d, apex=(0.62, 0.26), land=(0.80, TABLE_Y - 0.005),
            start_pristine=False, cam_from=cam_left, cam_to=cam_right, prev_land_x=0.74)),
        ("catch", 8.0, lambda l, d: catch(l, d, cam_from=cam_right, prev_land_x=0.80)),
        ("reveal", 7.0, reveal),
    ]


def scene_at(t_seconds: float, timeline) -> tuple[str, Scene]:
    acc = 0.0
    for name, dur, fn in timeline:
        if t_seconds < acc + dur or name == timeline[-1][0]:
            return name, fn(clamp(t_seconds - acc, 0.0, dur), dur)
        acc += dur
    name, dur, fn = timeline[-1]
    return name, fn(dur, dur)


# ---------------------------------------------------------------------------
# assets (the ONLY art-gen step) — isolated parts via `beckett image`
# ---------------------------------------------------------------------------
def ensure_dirs() -> None:
    ASSET_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


def generate_assets(force: bool = False) -> None:
    """Generate each isolated part ONCE via the beckett image path.

    One clean object per call (transparent cutout or full-frame plate). We never
    ask the model for a composed scene or a per-frame image. Existing assets are
    reused unless --force, so the render never depends on the network.
    """
    ensure_dirs()
    if not shutil.which("beckett"):
        raise SystemExit("`beckett` CLI not found; cannot run the isolated art-gen step")
    for name, spec in ASSET_SPEC.items():
        out = ASSET_DIR / spec["path"]
        if out.exists() and not force:
            heartbeat(f"asset {name}: reusing existing {out.relative_to(ROOT)}")
            continue
        cmd = ["beckett", "image", spec["prompt"], "--out", str(out), "--size", spec["size"]]
        if spec["transparent"]:
            cmd.append("--transparent")
        heartbeat(f"asset {name}: generating isolated part via `beckett image` ({spec['size']})")
        subprocess.run(cmd, check=True)
        heartbeat(f"asset {name}: wrote {out.relative_to(ROOT)}")
    write_metadata()


def write_metadata() -> dict[str, Any]:
    metadata = {
        "schema": "paperplane.asset-rig.v2",
        "description": "Isolated papier-mache parts only; code owns all composition.",
        "story_seconds": STORY_SECONDS,
        "isolated_parts": list(ISOLATED_PARTS),
        "plates": list(PLATE_PARTS),
        "parts": {name: {"path": spec["path"], "transparent": spec["transparent"]}
                  for name, spec in ASSET_SPEC.items()},
        "table_y": TABLE_Y,
        "base_plane_frac": BASE_PLANE_FRAC,
    }
    META_PATH.write_text(json.dumps(metadata, indent=2) + "\n")
    heartbeat(f"wrote {META_PATH.relative_to(ROOT)}")
    return metadata


def load_metadata() -> dict[str, Any]:
    if not META_PATH.exists():
        raise SystemExit(f"Missing {META_PATH}. Run: python3 paper_plane.py assets")
    return json.loads(META_PATH.read_text())


# ---------------------------------------------------------------------------
# asset loading + validation
# ---------------------------------------------------------------------------
def _trim_alpha(img: Image.Image) -> Image.Image:
    bbox = img.getchannel("A").getbbox()
    return img.crop(bbox) if bbox else img


def load_assets(width: int, height: int) -> dict[str, Image.Image]:
    imgs: dict[str, Image.Image] = {}
    for name, spec in ASSET_SPEC.items():
        path = ASSET_DIR / spec["path"]
        if not path.exists():
            raise SystemExit(f"Missing asset {path}. Run: python3 paper_plane.py assets")
        img = Image.open(path).convert("RGBA")
        if name in ISOLATED_PARTS:
            # trim transparent margin and pre-scale to a small working size (cheap rotates)
            img = _trim_alpha(img)
            target_h = int(height * BASE_PLANE_FRAC * 2.4)  # headroom for the swoop surge
            scale = target_h / img.height
            img = img.resize((max(1, int(img.width * scale)), target_h), Image.Resampling.LANCZOS)
        imgs[name] = img
    return imgs


def validate_assets(imgs: dict[str, Image.Image], raw: bool = True) -> list[str]:
    msgs: list[str] = []
    for name in ISOLATED_PARTS:
        path = ASSET_DIR / ASSET_SPEC[name]["path"]
        img = Image.open(path).convert("RGBA")
        alpha = img.getchannel("A")
        bbox = alpha.getbbox()
        if bbox is None:
            raise AssertionError(f"{name}: no opaque pixels (empty cutout)")
        w, h = img.size
        if bbox == (0, 0, w, h):
            raise AssertionError(f"{name}: fills whole frame; expected an isolated cutout w/ margin")
        corners = [alpha.getpixel(p) for p in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1))]
        if any(c > 8 for c in corners):
            raise AssertionError(f"{name}: corners must be transparent clean bg, got {corners}")
        msgs.append(f"isolated part {name}: RGBA cutout bbox={bbox} transparent_corners=ok")
    for name in PLATE_PARTS:
        path = ASSET_DIR / ASSET_SPEC[name]["path"]
        img = Image.open(path).convert("RGBA")
        if img.width <= img.height:
            raise AssertionError(f"{name}: plate should be a wide landscape plate, got {img.size}")
        msgs.append(f"plate {name}: full-frame landscape plate {img.size}")
    return msgs


def validate_timeline(fps: int) -> tuple[list[str], int, float]:
    """Assert the DIRECTOR is well-formed: full duration, crumples happen, swoop earns it."""
    timeline = build_timeline()
    total = sum(d for _, d, _ in timeline)
    if abs(total - STORY_SECONDS) > 0.01:
        raise AssertionError(f"timeline is {total}s, expected {STORY_SECONDS}s")
    total_frames = int(round(total * fps))
    msgs = [f"timeline: {len(timeline)} beats totalling {total}s -> {total_frames} frames @ {fps}fps"]

    # every attempt beat must reach a fully-crumpled wad (crumple ~1) at least once
    for name, dur, fn in timeline:
        if not name.startswith("attempt"):
            continue
        crumples = [fn(s / 100 * dur, dur).plane.crumple for s in range(101)]
        if max(crumples) < 0.98:
            raise AssertionError(f"{name}: plane never fully crumples (max={max(crumples):.2f})")
        msgs.append(f"{name}: crumple physics reaches wad (max crumple={max(crumples):.2f})")

    # the reveal must not depend on any wall: it is a temporal cross-dissolve only,
    # and the final swoop must produce a real scale surge (payoff), not a limp exit.
    rev = [reveal(s / 100 * 7.0, 7.0) for s in range(101)]
    if not any(r.reveal > 0.99 for r in rev):
        raise AssertionError("reveal never completes the table->sky dissolve")
    max_scale = max(r.plane.scale for r in rev)
    if max_scale < 2.0:
        raise AssertionError(f"final swoop too weak; peak plane scale {max_scale:.2f} (want a real surge)")
    exits = rev[-25].plane  # near the end the plane should be small/high (flown free)
    msgs.append(f"reveal: table->sky cross-dissolve completes; swoop peak scale={max_scale:.2f} (payoff)")

    # continuity: no NaN, plane roughly on-screen except during the deliberate fly-off
    for i in range(total_frames + 1):
        t = i / fps
        _, sc = scene_at(t, timeline)
        p = sc.plane
        if any(math.isnan(v) for v in (p.nx, p.ny, p.angle, p.scale)):
            raise AssertionError(f"frame {i}: NaN in plane state")
    msgs.append(f"continuity: {total_frames + 1} sampled frames finite, timeline covers full {total}s")
    return msgs, total_frames, total


# ---------------------------------------------------------------------------
# compositor (code owns every pixel of layout)
# ---------------------------------------------------------------------------
def crop_plate(plate: Image.Image, cam: Camera, width: int, height: int) -> Image.Image:
    """Crop a 16:9 window from a source plate per the virtual camera, then scale."""
    sw, sh = plate.size
    cw = clamp(cam.zoom, 0.2, 1.0) * sw
    ch = cw * height / width
    if ch > sh:
        ch = sh
        cw = ch * width / height
    cx = clamp(cam.u, 0.0, 1.0) * sw
    cy = clamp(cam.v, 0.0, 1.0) * sh
    x0 = clamp(cx - cw / 2, 0, sw - cw)
    y0 = clamp(cy - ch / 2, 0, sh - ch)
    win = plate.crop((int(x0), int(y0), int(x0 + cw), int(y0 + ch)))
    return win.resize((width, height), Image.Resampling.BILINEAR)


def make_shadow(width: int, height: int) -> Image.Image:
    """A soft contact shadow blob, drawn once and reused (code-generated)."""
    w = int(width * 0.22)
    h = max(4, int(w * 0.32))
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((0, 0, w - 1, h - 1), fill=(40, 30, 22, 130))
    return img.filter(ImageFilter.GaussianBlur(w * 0.06))


def paste_centered(dst: Image.Image, src: Image.Image, cx: float, cy: float) -> None:
    dst.alpha_composite(src, (int(round(cx - src.width / 2)), int(round(cy - src.height / 2))))


def render_plane(frame: Image.Image, plane_img: Image.Image, wad_img: Image.Image,
                 shadow: Image.Image, p: PlaneState, width: int, height: int) -> None:
    if not p.visible:
        return
    cx, cy = p.nx * width, p.ny * height

    # contact shadow when near/at the table (grounds the plane; fades with height)
    height_above = clamp((TABLE_Y - p.ny) / 0.45)
    shadow_a = (1 - height_above) * 0.9
    if shadow_a > 0.02 and p.ny > 0.45:
        sh = shadow.copy()
        sw = max(1, int(shadow.width * (0.5 + 0.6 * (1 - height_above)) * p.scale))
        shh = max(1, int(shadow.height * (0.6 + 0.5 * height_above)))
        sh = sh.resize((sw, shh), Image.Resampling.BILINEAR)
        if shadow_a < 1.0:
            a = sh.getchannel("A").point(lambda v: int(v * shadow_a))
            sh.putalpha(a)
        paste_centered(frame, sh, cx, min(TABLE_Y * height + height * 0.01, cy + height * 0.03))

    # cross-fade pristine plane <-> crumpled wad (both are isolated assets)
    def prep(src: Image.Image, ang: float, scale: float, squash: float, alpha: float):
        if alpha <= 0.003:
            return None
        w = max(1, int(src.width * scale))
        h = max(1, int(src.height * scale * (1 - 0.45 * squash)))
        im = src.resize((w, h), Image.Resampling.BILINEAR)
        im = im.rotate(ang, resample=Image.Resampling.BICUBIC, expand=True)
        if alpha < 0.999:
            im.putalpha(im.getchannel("A").point(lambda v: int(v * alpha)))
        return im

    plane_a = 1 - p.crumple
    wad_a = p.crumple
    layer = prep(plane_img, p.angle, p.scale, p.squash, plane_a)
    if layer is not None:
        paste_centered(frame, layer, cx, cy)
    wad = prep(wad_img, 0.0, max(0.85, p.scale), 0.0, wad_a)
    if wad is not None:
        paste_centered(frame, wad, cx, cy)


def draw_frame(t: float, timeline, imgs, shadow, width, height) -> Image.Image:
    name, sc = scene_at(t, timeline)
    table = crop_plate(imgs["table_plate"], sc.cam, width, height)
    if sc.reveal > 0.001:
        sky = crop_plate(imgs["sky_plate"], sc.cam, width, height)
        frame = Image.blend(table, sky, clamp(sc.reveal))
    else:
        frame = table
    render_plane(frame, imgs["plane"], imgs["plane_crumple"], shadow, sc.plane, width, height)
    if sc.fade < 0.999:
        black = Image.new("RGBA", frame.size, (12, 10, 9, 255))
        frame = Image.blend(black, frame, clamp(sc.fade))
    return frame.convert("RGB")


# ---------------------------------------------------------------------------
# encode + validate
# ---------------------------------------------------------------------------
def encode_video(fps: int, width: int, height: int) -> None:
    if not shutil.which("ffmpeg"):
        raise SystemExit("ffmpeg is required to encode mp4")
    heartbeat("encoding mp4 (libx264 -preset ultrafast, fast CPU path)")
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-framerate", str(fps), "-i", str(FRAME_DIR / "frame_%04d.png"),
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(VIDEO_PATH),
    ]
    subprocess.run(cmd, check=True)
    heartbeat(f"wrote {VIDEO_PATH.relative_to(ROOT)} ({VIDEO_PATH.stat().st_size} bytes)")


def render_clip(width: int, fps: int, start: float, end: float) -> None:
    ensure_dirs()
    height = width * 9 // 16
    load_metadata()
    imgs = load_assets(width, height)
    timeline = build_timeline()
    shadow = make_shadow(width, height)

    for m in validate_assets(imgs):
        heartbeat(f"assert ok: {m}")
    tl_msgs, total_frames, total = validate_timeline(fps)
    for m in tl_msgs:
        heartbeat(f"assert ok: {m}")

    start = clamp(start, 0.0, total)
    end = clamp(end if end > 0 else total, start, total)
    f0 = int(round(start * fps))
    f1 = int(round(end * fps))
    n = f1 - f0

    if FRAME_DIR.exists():
        shutil.rmtree(FRAME_DIR)
    FRAME_DIR.mkdir(parents=True)
    heartbeat(f"rendering {n} frames [{start:.1f}s..{end:.1f}s] at {width}x{height} @ {fps}fps (Pillow CPU)")
    t_last = time.time()
    for idx, i in enumerate(range(f0, f1)):
        t = i / fps
        frame = draw_frame(t, timeline, imgs, shadow, width, height)
        frame.save(FRAME_DIR / f"frame_{idx:04d}.png", optimize=False)
        if time.time() - t_last > 15 or idx % 20 == 0 or idx == n - 1:
            name, _ = scene_at(t, timeline)
            heartbeat(f"rendered frame {idx + 1}/{n} (t={t:5.1f}s beat={name})")
            t_last = time.time()
    encode_video(fps, width, height)
    write_validation_summary(fps, width, height, imgs, start, end, n)


def ffprobe_video() -> dict[str, Any]:
    if not VIDEO_PATH.exists():
        raise AssertionError(f"Missing rendered video {VIDEO_PATH}")
    if not shutil.which("ffprobe"):
        raise SystemExit("ffprobe is required for video validation")
    cmd = ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
           "stream=width,height,r_frame_rate,duration,nb_frames", "-of", "json", str(VIDEO_PATH)]
    stream = json.loads(subprocess.check_output(cmd, text=True))["streams"][0]
    num, den = (int(v) for v in stream["r_frame_rate"].split("/"))
    return {
        "width": int(stream["width"]),
        "height": int(stream["height"]),
        "fps": num / den,
        "duration": float(stream.get("duration", 0.0)),
        "frames": int(stream.get("nb_frames", 0)),
    }


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_validation_summary(fps, width, height, imgs, start, end, n) -> None:
    height = width * 9 // 16
    asset_msgs = validate_assets(imgs)
    tl_msgs, total_frames, total = validate_timeline(fps)
    video = ffprobe_video()
    if (video["width"], video["height"]) != (width, height):
        raise AssertionError(f"video resolution {video['width']}x{video['height']} != {width}x{height}")
    if abs(video["fps"] - fps) > 0.05:
        raise AssertionError(f"video fps {video['fps']} != {fps}")
    exp_dur = n / fps
    if abs(video["duration"] - exp_dur) > 0.3:
        raise AssertionError(f"video duration {video['duration']}s != rendered slice {exp_dur:.2f}s")
    summary = {
        "status": "pass",
        "source_of_truth": "code rig geometry + ffprobe, not a model/vision score",
        "rendered_slice_seconds": [round(start, 2), round(end, 2)],
        "full_story_seconds": total,
        "is_full_render": abs((end - start) - total) < 0.05,
        "assets": asset_msgs,
        "timeline": tl_msgs,
        "video": video | {"path": str(VIDEO_PATH.relative_to(ROOT)), "sha256": file_sha256(VIDEO_PATH)},
    }
    VALIDATION_PATH.write_text(json.dumps(summary, indent=2) + "\n")
    heartbeat(f"wrote validation summary {VALIDATION_PATH.relative_to(ROOT)}")


def run_assertions(fps: int, width: int) -> None:
    height = width * 9 // 16
    imgs = load_assets(width, height)
    for m in validate_assets(imgs):
        heartbeat(f"assert ok: {m}")
    for m in validate_timeline(fps)[0]:
        heartbeat(f"assert ok: {m}")
    heartbeat(f"assert ok: video {ffprobe_video()}")
    heartbeat("all deterministic validation assertions passed")


def clean_outputs() -> None:
    if OUTPUT_DIR.exists():
        shutil.rmtree(OUTPUT_DIR)
    heartbeat("removed output directory")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Paper Plane v2 asset-rig stop-motion pipeline")
    parser.add_argument("command", choices=("assets", "render", "assert", "all", "clean"))
    parser.add_argument("--width", type=int, default=DEFAULT_WIDTH, help="output width (16:9)")
    parser.add_argument("--fps", type=int, default=DEFAULT_FPS)
    parser.add_argument("--start", type=float, default=0.0, help="render slice start (s)")
    parser.add_argument("--end", type=float, default=0.0, help="render slice end (s); 0=full")
    parser.add_argument("--force", action="store_true", help="regenerate assets even if present")
    args = parser.parse_args(argv)

    if args.command == "assets":
        generate_assets(force=args.force)
    elif args.command == "render":
        render_clip(args.width, args.fps, args.start, args.end)
    elif args.command == "assert":
        run_assertions(args.fps, args.width)
    elif args.command == "all":
        generate_assets(force=args.force)
        render_clip(args.width, args.fps, args.start, args.end)
        run_assertions(args.fps, args.width)
    elif args.command == "clean":
        clean_outputs()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
