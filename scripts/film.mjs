// ─────────────────────────────────────────────────────────────────────────────
// "Paper Plane" — a silent papier-mâché short, driven entirely in ThreeJS.
//
// All art is pre-generated ONCE (assets/*.png) and reused here as textures on
// simple geometry. Nothing is regenerated per frame; the film is 100% code:
// camera, motion, timing and the pull-out reveal are all animated below.
//
// Renders headless (gl + xvfb) to a PNG frame sequence. Supports chunked /
// smoke renders so a long render can stay inside a worker window and heartbeat.
//
//   node scripts/film.mjs --start 0 --end 45 --fps 30 --w 1280 --h 720 \
//        --outdir frames --scale 1
//
// Frames are named by GLOBAL frame index so independent chunks concatenate.
// ─────────────────────────────────────────────────────────────────────────────
import createGL from 'gl';
import * as THREE from 'three';
import sharp from 'sharp';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, '..');

// ── args ────────────────────────────────────────────────────────────────────
const A = Object.fromEntries(process.argv.slice(2).reduce((acc, cur, i, arr) => {
  if (cur.startsWith('--')) acc.push([cur.slice(2), arr[i + 1]]);
  return acc;
}, []));
const FPS    = +(A.fps ?? 30);
const START  = +(A.start ?? 0);
const END    = +(A.end ?? 45);
const W      = +(A.w ?? 1280);
const H      = +(A.h ?? 720);
const OUTDIR = path.resolve(ROOT, A.outdir ?? 'frames');
const DUR    = 45;                       // total film length (s)

fs.mkdirSync(OUTDIR, { recursive: true });

// ── math helpers ──────────────────────────────────────────────────────────────
const clamp = (x, a, b) => Math.min(b, Math.max(a, x));
const lerp  = (a, b, t) => a + (b - a) * t;
const smooth = t => { t = clamp(t, 0, 1); return t * t * (3 - 2 * t); };
const smootherstep = t => { t = clamp(t, 0, 1); return t * t * t * (t * (t * 6 - 15) + 10); };
// remap x in [a,b] -> [0,1]
const seg = (x, a, b) => clamp((x - a) / (b - a), 0, 1);
const easeOut = t => 1 - Math.pow(1 - clamp(t, 0, 1), 3);
const easeIn  = t => Math.pow(clamp(t, 0, 1), 3);
const easeInOut = t => (t = clamp(t, 0, 1)) < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;

// ── renderer / gl ─────────────────────────────────────────────────────────────
const gl = createGL(W, H, { preserveDrawingBuffer: true });
if (!gl) { console.error('FATAL: no GL context (run under xvfb-run)'); process.exit(1); }
const canvas = { width: W, height: H, addEventListener() {}, removeEventListener() {} };
const renderer = new THREE.WebGLRenderer({ context: gl, canvas, antialias: true });
renderer.setSize(W, H, false);
renderer.outputColorSpace = THREE.SRGBColorSpace;

const scene = new THREE.Scene();
// a whisper of warm haze for far depth only — kept well beyond every object so
// it never washes out the landscape/sky on the reveal.
scene.fog = new THREE.Fog(0xE8D6BC, 160, 400);

const camera = new THREE.PerspectiveCamera(42, W / H, 0.1, 400);

// ── texture loading ───────────────────────────────────────────────────────────
// Textures are decoded asynchronously (via sharp) into THREE.DataTexture before
// the scene is built. Missing assets fall back to a flat colour so smoke tests
// can run before every asset has finished generating.
async function decodePng(p) {
  const img = sharp(p).ensureAlpha().raw();
  const { data, info } = await img.toBuffer({ resolveWithObject: true });
  return { data: new Uint8Array(data), width: info.width, height: info.height };
}
async function loadTexAsync(name, fallbackColor) {
  const p = path.join(ROOT, 'assets', name);
  if (fs.existsSync(p)) {
    const { data, width, height } = await decodePng(p);
    const tex = new THREE.DataTexture(data, width, height, THREE.RGBAFormat);
    tex.colorSpace = THREE.SRGBColorSpace;
    tex.flipY = true;
    tex.needsUpdate = true;
    tex.minFilter = THREE.LinearFilter;
    tex.magFilter = THREE.LinearFilter;
    tex.generateMipmaps = false;
    return tex;
  }
  const c = new THREE.Color(fallbackColor ?? 0xcccccc);
  const d = new Uint8Array([Math.round(c.r * 255), Math.round(c.g * 255), Math.round(c.b * 255), 255]);
  const tex = new THREE.DataTexture(d, 1, 1, THREE.RGBAFormat);
  tex.needsUpdate = true;
  return tex;
}

// radial soft-shadow texture, built procedurally (no image needed)
function shadowTexture() {
  const S = 128; const d = new Uint8Array(S * S * 4);
  for (let y = 0; y < S; y++) for (let x = 0; x < S; x++) {
    const dx = (x - S / 2) / (S / 2), dy = (y - S / 2) / (S / 2);
    const r = Math.sqrt(dx * dx + dy * dy);
    const a = Math.pow(clamp(1 - r, 0, 1), 1.6);
    const i = (y * S + x) * 4;
    d[i] = 20; d[i + 1] = 15; d[i + 2] = 10; d[i + 3] = Math.round(a * 150);
  }
  const t = new THREE.DataTexture(d, S, S, THREE.RGBAFormat);
  t.needsUpdate = true; t.minFilter = THREE.LinearFilter; t.magFilter = THREE.LinearFilter;
  return t;
}

// ── build the world ───────────────────────────────────────────────────────────
const world = {};
async function build() {
  const [texGround, texBackdrop, texLandscape, texSky, texPlane, texBall] =
    await Promise.all([
      loadTexAsync('ground.png', 0xd8c9a8),
      loadTexAsync('backdrop.png', 0xe7d8c2),
      loadTexAsync('landscape.png', 0x9fb28a),
      loadTexAsync('sky.png', 0xa9c3d4),
      loadTexAsync('plane-side.png', 0xf2ead8),
      loadTexAsync('plane-ball.png', 0xeadfc8),
    ]);

  // SKY — huge far backdrop; always fills the frame behind everything so a
  // pull-up never exposes empty void, only sky.
  const sky = new THREE.Mesh(
    new THREE.PlaneGeometry(380, 230),
    new THREE.MeshBasicMaterial({ map: texSky, fog: false, depthWrite: false })
  );
  sky.position.set(0, 22, -62);
  scene.add(sky); world.sky = sky;

  // LANDSCAPE — the wide papier-mâché world revealed by the crane-up. Large and
  // positioned so its horizon sits mid-frame in the wide shots.
  const land = new THREE.Mesh(
    new THREE.PlaneGeometry(250, 125),
    new THREE.MeshBasicMaterial({ map: texLandscape, fog: false, depthWrite: false, transparent: true })
  );
  land.position.set(0, 12, -46);
  scene.add(land); world.land = land;

  // BACKDROP — the intimate wall. A finite wall that fully occludes the wider
  // world during the tabletop phase, then DISSOLVES (opacity fade) on the
  // crane-up so the wide papier-mâché world behind it is revealed with no hard
  // edges or floating-card seams. Kept large enough to fill frame while opaque.
  const backdrop = new THREE.Mesh(
    new THREE.PlaneGeometry(60, 22),
    new THREE.MeshBasicMaterial({ map: texBackdrop, fog: false, transparent: true, depthWrite: false })
  );
  backdrop.position.set(0, 5.0, -11);
  scene.add(backdrop); world.backdrop = backdrop;

  // GROUND — the tabletop. Also dissolves on the reveal so the little table
  // becomes the wide land beneath the soaring plane.
  const ground = new THREE.Mesh(
    new THREE.PlaneGeometry(64, 40),
    new THREE.MeshBasicMaterial({ map: texGround, fog: false, transparent: true, depthWrite: false })
  );
  ground.rotation.x = -Math.PI / 2;
  ground.position.set(0, 0, -3);
  scene.add(ground); world.ground = ground;

  // soft contact shadow on the table
  const shadow = new THREE.Mesh(
    new THREE.PlaneGeometry(1.6, 1.0),
    new THREE.MeshBasicMaterial({ map: shadowTexture(), transparent: true, depthWrite: false, fog: false })
  );
  shadow.rotation.x = -Math.PI / 2;
  shadow.position.set(0, 0.02, 3);
  scene.add(shadow); world.shadow = shadow;

  // PLANE (hero) — pre-lit texture on a transparent quad; we drive pos/pitch.
  const plane = new THREE.Mesh(
    new THREE.PlaneGeometry(1.5, 1.5),
    new THREE.MeshBasicMaterial({ map: texPlane, transparent: true, alphaTest: 0.35, side: THREE.DoubleSide, fog: false })
  );
  plane.position.set(-2, 0.32, 3);
  scene.add(plane); world.plane = plane;

  // CRUMPLED BALL — shown at the moment of each crash
  const ball = new THREE.Mesh(
    new THREE.PlaneGeometry(0.7, 0.7),
    new THREE.MeshBasicMaterial({ map: texBall, transparent: true, alphaTest: 0.35, side: THREE.DoubleSide, fog: false })
  );
  ball.position.set(0, 0.28, 3);
  ball.visible = false;
  scene.add(ball); world.ball = ball;
}

// ── camera keyframes ──────────────────────────────────────────────────────────
// Each: time -> {pos:[x,y,z], look:[x,y,z], fov}. Interpolated with easing.
// The reveal FLIES UP AND FORWARD, following the plane: the camera rises off the
// tabletop and pushes out into the open. In lockstep the intimate wall and then
// the tabletop DISSOLVE (opacity fade in setFrame), uncovering the wide papier-
// mâché world (landscape + sky) that sits far behind — a seamless open-up with no
// floating card edges. The little scene literally becomes the wide land.
const CAM_KF = [
  { t: 0.0,  pos: [0.00, 1.32, 7.0], look: [0.00, 1.30, -2],  fov: 39, shake: 1 },
  { t: 25.0, pos: [0.00, 1.50, 6.9], look: [0.00, 1.42, -2],  fov: 39, shake: 1 },
  { t: 28.0, pos: [0.00, 2.40, 6.6], look: [0.35, 3.00, -3],  fov: 41, shake: 0.9 },
  { t: 32.0, pos: [0.25, 5.50, 5.2], look: [1.00, 6.50, -6],  fov: 45, shake: 0.7 },
  { t: 36.0, pos: [0.60, 9.50, 1.2], look: [1.90, 10.5, -20], fov: 49, shake: 0.5 },
  { t: 40.0, pos: [1.10, 13.0, -8],  look: [3.10, 12.0, -34], fov: 53, shake: 0.4 },
  { t: 45.0, pos: [1.70, 14.5, -16], look: [4.60, 12.0, -40], fov: 55, shake: 0.35 },
];
function camAt(t) {
  let a = CAM_KF[0], b = CAM_KF[CAM_KF.length - 1];
  for (let i = 0; i < CAM_KF.length - 1; i++) {
    if (t >= CAM_KF[i].t && t <= CAM_KF[i + 1].t) { a = CAM_KF[i]; b = CAM_KF[i + 1]; break; }
  }
  const u = easeInOut(seg(t, a.t, b.t));
  const P = (i) => lerp(a.pos[i], b.pos[i], u);
  const L = (i) => lerp(a.look[i], b.look[i], u);
  return {
    pos: [P(0), P(1), P(2)],
    look: [L(0), L(1), L(2)],
    fov: lerp(a.fov, b.fov, u),
    shake: lerp(a.shake, b.shake, u),
  };
}

// ── the failed launches (0 → 25s) ─────────────────────────────────────────────
// Each attempt: plane rests, launches, flutters, stalls, nose-dives, crashes to
// a crumpled ball, then a quick reset. Variation across the four builds weight.
const GROUND_Y = 0.32;              // plane rest height on table
const GRAV = -3.6;                   // gentle, papery gravity
// Each attempt is a clean ballistic hop with growing flutter, then a crumple at
// the exact point it touches back down. The action is kept centred (x roughly in
// [-1.6, 1.8]) so the little plane always reads clearly in frame. Variation in
// launch power / flutter across the five builds the mounting sequence of fails.
const ATTEMPTS = [
  // t0, dur, x0, launchVx, launchVy, flutterAmp, flutterFreq, crumple-spin
  { t0: 1.2,  dur: 4.6, x0: -1.5, vx: 0.85, vy: 2.5, flA: 0.10, flF: 7, spin: 5 },
  { t0: 6.2,  dur: 4.8, x0: -1.6, vx: 0.65, vy: 3.1, flA: 0.16, flF: 6, spin: -7 },
  { t0: 11.4, dur: 5.0, x0: -1.5, vx: 1.05, vy: 2.2, flA: 0.22, flF: 9, spin: 8 },
  { t0: 16.8, dur: 5.2, x0: -1.5, vx: 0.55, vy: 3.6, flA: 0.28, flF: 5, spin: -10 },
  { t0: 21.8, dur: 3.4, x0: -1.5, vx: 0.80, vy: 2.0, flA: 0.30, flF: 8, spin: 6 },
];

// evaluate a single attempt; returns {mode:'plane'|'ball', x,y,z,rot,scaleX}
function attemptState(at, t) {
  const τ = t - at.t0;
  const restEnd = 0.55;                      // little settle / anticipation tilt
  if (τ < restEnd) {
    const a = seg(τ, restEnd - 0.3, restEnd);
    return { mode: 'plane', x: at.x0, y: GROUND_Y, z: 3, rot: -0.18 * a, scaleX: 1 };
  }
  const ft = τ - restEnd;
  const vx = at.vx, vy = at.vy;
  const tImpact = 2 * vy / -GRAV;            // when the ballistic arc returns to the table
  if (ft < tImpact) {
    const prog = seg(ft, 0, tImpact);
    let x = at.x0 + vx * ft;
    let y = GROUND_Y + vy * ft + 0.5 * GRAV * ft * ft;
    // flutter: unstable paper — wobble grows over the flight
    const wobble = at.flA * Math.sin(at.flF * ft) * (0.3 + 0.7 * prog);
    y = Math.max(GROUND_Y, y + wobble);
    // pitch tracks the flight vector — nose up on the climb, tipping over as it
    // stalls — but CLAMPED so the paper never goes fully vertical or stabs the
    // table on the way down.
    const vyNow = vy + GRAV * ft;
    let rot = clamp(Math.atan2(vyNow, Math.max(vx, 0.7)) * 0.7, -0.85, 0.7);
    rot += at.flA * Math.sin(at.flF * ft) * 0.9;
    return { mode: 'plane', x, y, z: 3, rot, scaleX: 1, airborne: true };
  }
  // touched down → crumples into a ball at the impact point; tiny bounce, settle
  const crashX = at.x0 + vx * tImpact;
  const ct = ft - tImpact;
  const bounce = Math.abs(Math.sin(ct * 7)) * Math.exp(-ct * 3.5) * 0.28;
  return { mode: 'ball', x: crashX, y: 0.26 + bounce, z: 3, rot: at.spin * 0.05 * Math.exp(-ct * 2) };
}

// ── the catch + climb (25 → 33.5s) ────────────────────────────────────────────
// one more launch; fakes a dip like the others, then holds, smooths, and climbs.
function climbState(t) {
  const τ = t - 25.2;
  const rest = 0.6;
  if (τ < rest) return { x: -1.5, y: GROUND_Y, z: 2, rot: -0.15 * seg(τ, rest - 0.3, rest), scaleX: 1, mode: 'plane' };
  const ft = τ - rest;                                       // 0 .. ~7.7
  // phase 1 (0-1.5s): launch + one last worrying dip (fake-out, like the fails)
  // phase 2 (1.5s+): it CATCHES — levels, wobble damps, climbs true and steady.
  let x, y, rot;
  const DIP = 1.5;
  if (ft < DIP) {
    x = -1.5 + 1.4 * ft;
    y = GROUND_Y + 2.5 * ft - 1.8 * ft * ft;                // rises then sinks
    const vy = 2.5 - 3.6 * ft;
    rot = clamp(Math.atan2(vy, 1.4) * 0.6, -0.5, 0.6) + 0.05 * Math.sin(11 * ft);
  } else {
    const c = ft - DIP;                                      // 0 ..
    const x0 = -1.5 + 1.4 * DIP;
    const y0 = GROUND_Y + 2.5 * DIP - 1.8 * DIP * DIP;
    const climb = easeInOut(seg(c, 0, 6.2));
    x = x0 + climb * 3.9;                                    // drifts gently right, stays framed
    y = y0 + climb * 8.5 + 0.12 * Math.sin(5 * c) * Math.exp(-c * 0.7);
    rot = lerp(0.12, 0.42, climb) + 0.04 * Math.sin(4.5 * c) * Math.exp(-c * 0.7);
  }
  // as it catches, it also flies forward (into -z), leading the camera outward
  return { x, y, z: lerp(2, -5, easeInOut(seg(ft, 2, 8))), rot, scaleX: 1, mode: 'plane' };
}

// ── the swoop (33.5 → 45s) ────────────────────────────────────────────────────
// in the wide world the plane banks and swoops gracefully across the frame.
function swoopState(t) {
  const τ = t - 33.5;                       // 0 .. 11.5, continues from climb end (~3.3, 9, -2)
  // first a brief settle/climb as the world opens up, then one big graceful
  // swoop across the wide frame, banking and receding into the landscape.
  // rise gradually so the plane stays framed as the camera cranes up beneath it
  const pUp = easeOut(seg(τ, 0, 5.5));
  const baseY = lerp(8.5, 14, pUp);           // soars up into the open sky
  const sweep = easeInOut(seg(τ, 1.5, 11));   // 0..1 lateral sweep across the world
  const arc = Math.sin(clamp(sweep, 0, 1) * Math.PI); // 0..1..0 gentle dip
  const x = lerp(4.5, 13, sweep);             // sweeps across the wide frame (continuous w/ climb end)
  const y = baseY - arc * 3 + Math.sin(τ * 0.7) * 0.25;  // gentle swoop, stays high
  const z = lerp(-5, -28, easeInOut(seg(τ, 0, 10)));  // recedes into the world
  const sc = lerp(1, 1.7, easeIn(seg(τ, 2, 11)));     // grows so it stays readable at distance
  const rot = lerp(0.42, -0.16, sweep) - arc * 0.10;  // banks over through the arc
  return { x, y, z, rot, scaleX: 1, sc, mode: 'plane', bank: arc * 0.3 };
}

// ── master timeline → sets all object transforms for time t ────────────────────
function setFrame(t) {
  const { plane, ball, shadow } = world;
  // camera
  const c = camAt(t);
  // subtle handheld life
  const sh = c.shake;
  const sx = Math.sin(t * 1.7) * 0.02 * sh + Math.sin(t * 0.6) * 0.03 * sh;
  const sy = Math.cos(t * 1.3) * 0.02 * sh + Math.sin(t * 0.9) * 0.02 * sh;
  camera.position.set(c.pos[0] + sx, c.pos[1] + sy, c.pos[2]);
  camera.lookAt(c.look[0], c.look[1] + sy * 0.5, c.look[2]);
  camera.fov = c.fov + Math.sin(t * 0.5) * 0.15 * sh;
  camera.updateProjectionMatrix();

  // THE DISSOLVE — as the camera cranes up out of the intimate scene, the wall
  // and then the tabletop fade away, so the wide papier-mâché world (landscape +
  // sky, always present far behind) is uncovered smoothly with no hard edges.
  world.backdrop.material.opacity = 1 - smooth(seg(t, 28.5, 32.0));
  world.backdrop.visible = world.backdrop.material.opacity > 0.02;
  world.ground.material.opacity = 1 - smooth(seg(t, 30.5, 34.5));
  world.ground.visible = world.ground.material.opacity > 0.02;

  let st;
  if (t < 25.2) {
    // pick the active attempt
    let active = ATTEMPTS[0];
    for (const at of ATTEMPTS) if (t >= at.t0) active = at;
    // before first attempt: plane resting
    if (t < ATTEMPTS[0].t0) st = { mode: 'plane', x: ATTEMPTS[0].x0, y: GROUND_Y, z: 3, rot: 0, scaleX: 1 };
    else st = attemptState(active, t);
  } else if (t < 33.5) {
    st = climbState(t);
  } else {
    st = swoopState(t);
  }

  // apply to plane / ball
  if (st.mode === 'ball') {
    plane.visible = false; ball.visible = true;
    ball.position.set(st.x, st.y, st.z ?? 3);
    ball.rotation.z = st.rot ?? 0;
  } else {
    ball.visible = false; plane.visible = true;
    plane.position.set(st.x, st.y, st.z ?? 3);
    plane.rotation.z = st.rot ?? 0;
    plane.rotation.y = st.bank ? st.bank : 0;
    const sc = st.sc ?? 1;
    plane.scale.set(sc * (st.scaleX ?? 1), sc, sc);
  }

  // contact shadow follows the airborne object, fading with height
  const obj = st.mode === 'ball' ? ball : plane;
  const height = clamp(obj.position.y - GROUND_Y, 0, 6);
  shadow.position.set(obj.position.x, 0.02, obj.position.z ?? 3);
  const near = 1 - clamp(height / 4, 0, 0.85);
  shadow.material.opacity = near * (t < 33.5 ? 1 : 0);   // shadow only in the intimate scene
  const s = lerp(1, 2.4, clamp(height / 4, 0, 1));
  shadow.scale.set(s, s, s);
  shadow.visible = shadow.material.opacity > 0.01 && (obj.position.z ?? 3) > -2;
}

// ── frame IO ──────────────────────────────────────────────────────────────────
const pixels = new Uint8Array(W * H * 4);
const flipped = Buffer.alloc(W * H * 4);
async function writeFrame(idx) {
  gl.readPixels(0, 0, W, H, gl.RGBA, gl.UNSIGNED_BYTE, pixels);
  for (let y = 0; y < H; y++) {
    const src = Buffer.from(pixels.buffer, y * W * 4, W * 4);
    src.copy(flipped, (H - 1 - y) * W * 4);
  }
  const name = `frame_${String(idx).padStart(6, '0')}.png`;
  await sharp(flipped, { raw: { width: W, height: H, channels: 4 } })
    .png({ compressionLevel: 6 }).toFile(path.join(OUTDIR, name));
}

// ── main render loop ──────────────────────────────────────────────────────────
async function main() {
  console.log(`[film] build scene ${W}x${H} @ ${FPS}fps  range ${START}-${END}s`);
  await build();
  const f0 = Math.round(START * FPS);
  const f1 = Math.round(END * FPS);
  const total = f1 - f0;
  let last = Date.now();
  console.log(`[film] rendering ${total} frames (global ${f0}..${f1 - 1})`);
  for (let f = f0; f < f1; f++) {
    const t = f / FPS;
    setFrame(t);
    renderer.render(scene, camera);
    await writeFrame(f);
    if (Date.now() - last > 2500 || f === f0 || f === f1 - 1) {
      const done = f - f0 + 1;
      console.log(`[film] heartbeat frame ${f} (t=${t.toFixed(2)}s) ${done}/${total} ${(100 * done / total).toFixed(0)}%`);
      last = Date.now();
    }
  }
  console.log(`[film] chunk complete: ${total} frames -> ${OUTDIR}`);
}
main().catch(e => { console.error(e); process.exit(1); });
