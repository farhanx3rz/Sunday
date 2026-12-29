/**
 * GLSL for Sunday's holographic core.
 *
 * Everything in the scene is emissive and composited additively into an HDR
 * render target; a small bloom chain and filmic tone-map run afterwards. The
 * shaders below are written in GLSL ES 1.0 style — three.js upgrades them to
 * GLSL ES 3.0 on WebGL2.
 */

/** Shared uniforms + colour helpers injected into every scene shader. */
export const COMMON = /* glsl */ `
uniform float uTime;
uniform float uFlow;
uniform float uEnergy;
uniform float uWarmth;
uniform float uDanger;
uniform float uTheme;
uniform float uAutoMix;
uniform float uAbliterated;
uniform float uScanY;
uniform float uScanAmt;
uniform float uWaveR;
uniform float uWaveAmt;
uniform float uPx;
uniform float uWake;
uniform float uBreath;
uniform float uHeartbeat;
uniform float uCircR;
uniform float uCircAmt;
uniform float uAwareness;
uniform float uFocus;
uniform float uSearchAmt;
uniform float uSearchAng;
uniform float uVoice;
uniform float uRelease;
// Cursor "gaze": world-space point where the pointer touches the core sphere.
uniform vec3 uGaze;
uniform float uGazeAmt;
// Spontaneous synaptic firing clock + rate (driven by real activity level).
uniform float uSparkClock;
uniform float uSpark;

// Dual / Tri-mode intelligence palette:
// uTheme = 0.0, uAutoMix = 0.0 -> Local Amber (deep ember -> molten orange -> amber -> hot champagne)
// uTheme = 1.0, uAutoMix = 0.0 -> Online Blue (deep navy -> electric blue -> luminous cyan -> icy blue-white)
// uAutoMix = 1.0               -> Auto Tri-Color (warm orange -> electric blue -> pure white)
vec3 palette(float t) {
  t = clamp(t, 0.0, 1.0);
  vec3 a = mix(vec3(0.32, 0.05, 0.002), vec3(0.015, 0.08, 0.30), uTheme);
  vec3 b = mix(vec3(0.95, 0.26, 0.015), vec3(0.02, 0.38, 0.98), uTheme);
  vec3 c = mix(vec3(1.00, 0.54, 0.09),  vec3(0.08, 0.74, 1.00), uTheme);
  vec3 d = mix(vec3(1.00, 0.88, 0.55),  vec3(0.76, 0.96, 1.00), uTheme);
  vec3 dualCol;
  if (t < 0.42) dualCol = mix(a, b, t / 0.42);
  else if (t < 0.82) dualCol = mix(b, c, (t - 0.42) / 0.40);
  else dualCol = mix(c, d, (t - 0.82) / 0.18);

  vec3 autoA = vec3(0.28, 0.08, 0.02);
  vec3 autoB = vec3(1.00, 0.44, 0.05);
  vec3 autoC = vec3(0.10, 0.68, 1.00);
  vec3 autoD = vec3(1.00, 1.00, 1.00);
  vec3 autoCol;
  if (t < 0.36) autoCol = mix(autoA, autoB, t / 0.36);
  else if (t < 0.72) autoCol = mix(autoB, autoC, (t - 0.36) / 0.36);
  else autoCol = mix(autoC, autoD, (t - 0.72) / 0.28);

  return mix(dualCol, autoCol, uAutoMix);
}

vec3 abliteratedPalette(float t) {
  t = clamp(t, 0.0, 1.0);
  vec3 a = vec3(0.30, 0.012, 0.028);
  vec3 b = vec3(0.96, 0.055, 0.095);
  vec3 c = vec3(1.00, 0.20, 0.24);
  vec3 d = vec3(1.00, 0.74, 0.76);
  if (t < 0.42) return mix(a, b, t / 0.42);
  else if (t < 0.82) return mix(b, c, (t - 0.42) / 0.40);
  else return mix(c, d, (t - 0.82) / 0.18);
}

float ablitFlow(vec3 p, float seed) {
  vec3 q = length(p) > 1e-4 ? normalize(p) * min(length(p), 1.4) : vec3(0.0, 1.0, 0.0);
  float tm = uTime * 0.55 + uFlow * 0.22;
  float w1 = sin(q.x * 2.6 + q.y * 2.1 - tm * 1.15 + seed * 1.4);
  float w2 = cos(q.z * 2.4 - q.y * 1.9 + tm * 0.88 + sin(q.x * 1.8 + tm * 0.4));
  float w3 = sin((q.x - q.z) * 1.9 + q.y * 2.8 + tm * 0.65);
  float v = 0.50 + 0.26 * w1 + 0.16 * w2 + 0.10 * w3;
  float lo = mix(0.26, 0.28, uAutoMix);
  float hi = mix(0.50, 0.52, uAutoMix);
  return smoothstep(lo, hi, v);
}

vec3 paletteFlow(float t, vec3 p, float seed) {
  vec3 baseCol = palette(t);
  if (uAbliterated <= 0.001) return baseCol;
  return mix(baseCol, abliteratedPalette(t), ablitFlow(p, seed) * uAbliterated);
}

// Real application state grading: desaturate when offline, warning tint on errors.
vec3 grade(vec3 col) {
  float g = dot(col, vec3(0.299, 0.587, 0.114));
  vec3 dualNeutral = mix(vec3(1.0, 0.93, 0.85), vec3(0.32, 0.62, 0.96), uTheme);
  vec3 neutralTint = mix(dualNeutral, vec3(0.96, 0.98, 1.0), uAutoMix);
  neutralTint = mix(neutralTint, vec3(0.92, 0.36, 0.42), uAbliterated * 0.70);
  col = mix(vec3(g) * neutralTint, col, uWarmth);
  vec3 ember = vec3(col.r * 1.05 + g * 0.12, col.g * 0.32, col.b * 0.22);
  vec3 faultBlue = vec3(g * 0.88 + col.r * 0.35, col.g * 0.22, col.b * 0.35);
  return mix(col, mix(ember, faultBlue, uTheme), uDanger * 0.85);
}

vec3 rotAxis(vec3 p, vec3 k, float a) {
  float c = cos(a);
  float s = sin(a);
  return p * c + cross(k, p) * s + k * dot(k, p) * (1.0 - c);
}

float hash11(float n) { return fract(sin(n * 127.1) * 43758.5453); }
`

/**
 * Facing / limb term for geometry wrapped around the core's centre. Holograms
 * read brightest at their silhouette and dimmest where you look straight
 * through them; the far hemisphere is kept but pushed back.
 */
const LIMB = /* glsl */ `
float limbTerm(vec3 objPos, vec4 mv, float power, float backDim, out float facingOut) {
  vec3 dir = length(objPos) > 1e-5 ? normalize(objPos) : vec3(0.0, 1.0, 0.0);
  vec3 n = normalize(mat3(modelViewMatrix) * dir);
  vec3 v = normalize(-mv.xyz);
  float facing = dot(n, v);
  facingOut = facing;
  float lim = pow(clamp(1.0 - abs(facing), 1e-4, 1.0), power);
  float front = smoothstep(-0.35, 0.25, facing);
  return (0.30 + 1.35 * lim) * mix(backDim, 1.0, front);
}
float scanTerm(float worldY) {
  float d = (worldY - uScanY) * 7.0;
  return exp(-d * d) * uScanAmt;
}
float waveTerm(vec3 objPos) {
  float r = length(objPos);
  float d = (r - uWaveR) * 8.5;
  float cd = (r - uCircR) * 9.5;
  float wakeGate = smoothstep(r * 0.55 - 0.15, r * 0.55 + 0.35, uWake);
  float circ = exp(-(cd * cd)) * uCircAmt;
  // Focused searchlight beam during retrieval
  float az = atan(objPos.z, objPos.x);
  float sDiff = sin((az - uSearchAng) * 0.5);
  float searchBeam = exp(-(sDiff * sDiff) * 14.0) * uSearchAmt * smoothstep(0.18, 0.95, r);
  // Concentration pulls luminance slightly toward the inner core when thinking
  float focusPull = uFocus * (0.22 * exp(-r * 2.6) - 0.06 * smoothstep(0.75, 1.15, r));
  return (exp(-(d * d)) * uWaveAmt + circ + searchBeam * 0.55 + max(0.0, focusPull) + uRelease * 0.28 * exp(-abs(r - 0.85) * 3.0)) * wakeGate;
}
// The core "feels" the cursor: a soft warm spot plus slow ripples radiating
// from wherever the pointer rests on the sphere.
float gazeTerm(vec3 worldPos) {
  if (uGazeAmt < 0.002) return 0.0;
  float d = distance(worldPos, uGaze);
  float spot = exp(-d * d * 10.0) * 0.42;
  float ph = fract(uTime * 0.55);
  float rd = (d - ph * 0.75) * 13.0;
  float ripple = exp(-rd * rd) * (1.0 - ph) * 0.3;
  return (spot + ripple) * uGazeAmt;
}
`

// ---------------------------------------------------------------------------
// Circuit traces, wire frames, ticks (LineSegments)
// ---------------------------------------------------------------------------
export const LINE_VERT = /* glsl */ `
${COMMON}
${LIMB}
attribute float aBright;
attribute float aSeed;
uniform float uIntensity;
uniform float uLimb;
uniform float uLimbPow;
uniform float uBackDim;
uniform float uTone;
varying vec3 vCol;
void main() {
  vec4 wp = modelMatrix * vec4(position, 1.0);
  vec4 mv = viewMatrix * wp;
  float facing;
  float limb = limbTerm(position, mv, uLimbPow, uBackDim, facing);
  float k = mix(1.0, limb, uLimb);
  float r = length(position);
  float wakeGate = smoothstep(r * 0.52 - 0.15, r * 0.52 + 0.35, uWake);
  float scan = scanTerm(wp.y) + waveTerm(position) + gazeTerm(wp.xyz);
  // Organic circulatory breathing along individual circuit districts
  float districtWave = sin(uTime * (0.28 + aSeed * 0.75) + aSeed * 61.0 - r * 3.2);
  float act = 0.80 + 0.20 * districtWave + 0.08 * uBreath * (1.1 - r * 0.5) + 0.14 * uVoice * (0.5 + 0.5 * sin(uTime * 3.8 + aSeed * 19.0));
  float i = (aBright * k * act + scan * (0.28 + aBright * 1.35)) * wakeGate;
  float tone = uTone + aBright * 0.32 + (1.0 - abs(facing)) * 0.18 * uLimb + scan * 0.26 + uAwareness * 0.05;
  vCol = grade(paletteFlow(tone, position, aSeed)) * i * uIntensity * uEnergy;
  gl_Position = projectionMatrix * mv;
}
`

export const LINE_FRAG = /* glsl */ `
varying vec3 vCol;
void main() { gl_FragColor = vec4(vCol, 1.0); }
`

// ---------------------------------------------------------------------------
// Static nodes / pads / floating motes (Points)
// ---------------------------------------------------------------------------
export const NODE_VERT = /* glsl */ `
${COMMON}
${LIMB}
attribute float aSize;
attribute float aBright;
attribute float aSeed;
uniform float uIntensity;
uniform float uLimb;
uniform float uTone;
varying vec3 vCol;
void main() {
  vec4 wp = modelMatrix * vec4(position, 1.0);
  vec4 mv = viewMatrix * wp;
  float facing;
  float limb = limbTerm(position, mv, 1.6, 0.35, facing);
  float k = mix(1.0, limb, uLimb);
  float r = length(position);
  float wakeGate = smoothstep(r * 0.52 - 0.15, r * 0.52 + 0.35, uWake);
  float tw = 0.52 + 0.48 * pow(clamp(0.5 + 0.5 * sin(uTime * (0.34 + aSeed * 1.7) + aSeed * 90.0), 1e-4, 1.0), 2.8);
  float scan = scanTerm(wp.y) + waveTerm(position) + gazeTerm(wp.xyz);
  float i = (aBright * k * tw + scan * aBright * 1.65 + uHeartbeat * aBright * 0.22 * exp(-r * 2.2)) * wakeGate;
  vCol = grade(paletteFlow(uTone + aBright * 0.35 + scan * 0.22 + uAwareness * 0.06, position, aSeed)) * i * uIntensity * uEnergy;
  gl_PointSize = aSize * uPx * (6.5 / -mv.z) * (0.94 + 0.08 * scan + 0.06 * uHeartbeat);
  gl_Position = projectionMatrix * mv;
}
`

export const POINT_FRAG = /* glsl */ `
varying vec3 vCol;
void main() {
  vec2 p = gl_PointCoord * 2.0 - 1.0;
  float d = dot(p, p);
  if (d > 1.0) discard;
  float core = exp(-d * 10.5);
  float halo = exp(-d * 2.8) * 0.32;
  gl_FragColor = vec4(vCol * (core + halo), 1.0);
}
`

// ---------------------------------------------------------------------------
// Travelling energy pulses — positions are computed entirely on the GPU from
// a start point + rotation axis (arc) or start/end points (linear).
// ---------------------------------------------------------------------------
export const PULSE_VERT = /* glsl */ `
${COMMON}
attribute vec3 aP0;
attribute vec3 aAxis;
attribute vec4 aParams; // span, type(0 arc / 1 linear), speed, phase
attribute float aIdx;
uniform float uActive;
uniform float uIntensity;
uniform float uSize;
uniform float uDir;
varying vec3 vCol;
void main() {
  // Subtle micro-variation in pulse cadence so traffic feels organic rather than mechanical
  float pace = aParams.z * (1.0 + 0.12 * sin(uTime * 0.7 + aIdx * 37.0));
  float t = fract(aParams.w + uFlow * pace * uDir);
  vec3 p = aParams.y < 0.5 ? rotAxis(aP0, aAxis, aParams.x * t) : mix(aP0, aAxis, t);
  float r = length(p);
  float wakeGate = smoothstep(r * 0.50 - 0.12, r * 0.50 + 0.32, uWake);
  vec4 wp = modelMatrix * vec4(p, 1.0);
  vec4 mv = viewMatrix * wp;
  float fade = smoothstep(0.0, 0.16, t) * smoothstep(1.0, 0.78, t);
  float on = 1.0 - smoothstep(uActive - 0.05, uActive, aIdx);
  vec3 n = normalize(mat3(modelViewMatrix) * normalize(p + vec3(1e-5)));
  float front = smoothstep(-0.4, 0.22, dot(n, normalize(-mv.xyz)));
  float cd = (r - uCircR) * 8.0;
  float circBoost = 1.0 + exp(-(cd * cd)) * uCircAmt * 0.85 + uHeartbeat * 0.25 * exp(-r * 1.8);
  float i = fade * on * mix(0.32, 1.0, front) * circBoost * wakeGate;
  vCol = grade(paletteFlow(0.86 + 0.08 * fade, p, aIdx)) * i * uIntensity * uEnergy;
  gl_PointSize = uSize * uPx * (6.5 / -mv.z) * (0.62 + 0.42 * fade) * (0.95 + 0.15 * uHeartbeat) * on;
  gl_Position = projectionMatrix * mv;
}
`

// ---------------------------------------------------------------------------
// Instanced circuit blocks ("chips", bars and cells) on the spherical shells.
// ---------------------------------------------------------------------------
export const BLOCK_VERT = /* glsl */ `
${COMMON}
${LIMB}
attribute vec4 aBlock; // bright, seed, kind, fill
uniform float uIntensity;
varying vec2 vUv;
varying vec4 vBlock;
varying vec3 vCol;
varying float vScan;
void main() {
  float s = aBlock.y;
  // Subtle micro-breathing lift along surface normal so circuit chips feel physically seated
  float microLift = 1.0 + 0.004 * sin(uTime * (0.7 + s * 1.1) + s * 40.0) + 0.003 * uBreath;
  vec4 lp = instanceMatrix * vec4(position, 1.0);
  lp.xyz *= microLift;
  vec3 c = (instanceMatrix * vec4(0.0, 0.0, 0.0, 1.0)).xyz;
  float r = length(c);
  float wakeGate = smoothstep(r * 0.52 - 0.15, r * 0.52 + 0.35, uWake);
  vec4 wp = modelMatrix * lp;
  vec4 mv = viewMatrix * wp;
  float facing;
  vec4 mvc = modelViewMatrix * vec4(c, 1.0);
  float limb = limbTerm(c, mvc, 1.5, 0.28, facing);
  // A living share of blocks carries visible telemetry / register cadence
  float isLive = step(0.76, fract(s * 7.31));
  float blink = mix(1.0, 0.38 + 0.62 * smoothstep(0.15, 0.92, sin(uTime * (0.65 + s * 1.55) + s * 30.0 + uVoice * 2.2)), isLive);
  vScan = scanTerm(wp.y) + waveTerm(c) + gazeTerm(wp.xyz) * 0.6;
  float i = aBlock.x * limb * blink * wakeGate;
  vCol = grade(paletteFlow(0.42 + aBlock.x * 0.38 + (1.0 - abs(facing)) * 0.16 + uAwareness * 0.05, c, s)) * i * uIntensity * uEnergy;
  vUv = uv;
  vBlock = aBlock;
  gl_Position = projectionMatrix * mv;
}
`

export const BLOCK_FRAG = /* glsl */ `
varying vec2 vUv;
varying vec4 vBlock;
varying vec3 vCol;
varying float vScan;
void main() {
  vec2 fw = max(fwidth(vUv), vec2(1e-4));
  vec2 e = min(vUv, 1.0 - vUv) / fw;
  float border = 1.0 - smoothstep(0.5, 1.5, min(e.x, e.y));
  float kind = vBlock.z;
  float fill = vBlock.w;
  float inner = 0.0;
  if (kind < 0.25) {
    // solid bus bar with subtle center highlight
    float spine = 1.0 - abs(vUv.y - 0.5) * 1.1;
    inner = 0.78 + 0.18 * spine;
    border = 0.0;
  } else if (kind < 0.55) {
    // chip with micro register bars
    float rows = floor(vUv.y * 4.0);
    float len = 0.25 + 0.6 * fract(sin(rows * 12.9 + vBlock.y * 91.0) * 437.5);
    float bar = step(0.35, fract(vUv.y * 4.0)) * step(0.15, vUv.x) * step(vUv.x, len);
    inner = bar * 0.58 + 0.06;
  } else if (kind < 0.8) {
    // logic cell grid
    vec2 g = fract(vUv * vec2(6.0, 3.0));
    vec2 gw = fwidth(vUv * vec2(6.0, 3.0));
    float grid = 1.0 - smoothstep(0.0, gw.x * 1.5, min(g.x, g.y));
    inner = grid * 0.38 + 0.05;
  } else {
    // outline frame with corner fiducial wash
    inner = 0.07;
  }
  float a = border + inner * fill;
  vec3 col = vCol * a + vCol * vScan * 1.65;
  gl_FragColor = vec4(col, 1.0);
}
`

// ---------------------------------------------------------------------------
// Translucent holographic glass fragments.
// ---------------------------------------------------------------------------
export const GLASS_VERT = /* glsl */ `
${COMMON}
attribute vec4 aGlass; // bright, seed, scanlines, edgeOnly
uniform float uIntensity;
varying vec2 vUv;
varying vec4 vGlass;
varying float vI;
varying float vY;
varying vec3 vPos;
void main() {
  float s = aGlass.y;
  // Independent gentle radial float so holographic plates breathe like living scales
  float radialFloat = 1.0 + 0.014 * sin(uTime * (0.48 + s * 0.55) + s * 25.0) + 0.008 * uBreath + 0.012 * uRelease;
  vec4 instPos = instanceMatrix * vec4(position, 1.0);
  instPos.xyz *= radialFloat;
  vPos = (instanceMatrix * vec4(0.0, 0.0, 0.0, 1.0)).xyz;
  vec4 wp = modelMatrix * instPos;
  vec4 mv = viewMatrix * wp;
  vUv = uv;
  vGlass = aGlass;
  vY = wp.y;
  float wakeGate = smoothstep(0.25, 0.85, uWake);
  float drift = 0.84 + 0.16 * sin(uTime * 0.42 + s * 20.0) + 0.10 * uAwareness;
  vI = aGlass.x * drift * uIntensity * uEnergy * wakeGate;
  gl_Position = projectionMatrix * mv;
}
`

export const GLASS_FRAG = /* glsl */ `
${COMMON}
varying vec2 vUv;
varying vec4 vGlass;
varying float vI;
varying float vY;
varying vec3 vPos;
void main() {
  vec2 fw = max(fwidth(vUv), vec2(1e-4));
  vec2 e = min(vUv, 1.0 - vUv) / fw;
  float edge = 1.0 - smoothstep(0.5, 1.6, min(e.x, e.y));
  // Precision corner brackets + brighter top edge
  float corner = step(min(vUv.x, 1.0 - vUv.x), 0.14) * step(min(vUv.y, 1.0 - vUv.y), 0.18);
  float top = (1.0 - smoothstep(0.5, 2.0, (1.0 - vUv.y) / fw.y)) * 0.85;
  float lines = vGlass.z > 0.5 ? (1.0 - smoothstep(0.0, fw.y * 1.3, abs(fract(vUv.y * 14.0) - 0.5) - 0.46)) * 0.19 : 0.0;
  float shimmerD = (vUv.x + vUv.y * 0.35 - fract(uTime * 0.06 + vGlass.y) * 2.0 + 0.4) * 6.8;
  float shimmer = exp(-(shimmerD * shimmerD)) * 0.25;
  float wash = (0.055 + 0.055 * vUv.y) * (1.0 - vGlass.w);
  vec3 dualGlassTint = mix(vec3(1.0, 0.86, 0.68), vec3(0.66, 0.90, 1.0), uTheme);
  vec3 glassTint = mix(dualGlassTint, vec3(0.92, 0.96, 1.0), uAutoMix * 0.65);
  glassTint = mix(glassTint, vec3(1.0, 0.48, 0.52), ablitFlow(vPos, vGlass.y) * uAbliterated);
  vec3 glass = glassTint * (wash + shimmer + lines);
  vec3 rim = paletteFlow(0.74, vPos, vGlass.y) * (edge * (0.88 + corner * 0.35) + top);
  vec3 col = grade(glass + rim) * vI;
  gl_FragColor = vec4(col, 1.0);
}
`

// ---------------------------------------------------------------------------
// Energy arcs / rings / ribbons (Tube or Torus meshes, uv.x along length).
// ---------------------------------------------------------------------------
export const ARC_VERT = /* glsl */ `
${COMMON}
varying vec2 vUv;
varying float vFront;
varying float vY;
varying float vR;
varying vec3 vWorldDir;
void main() {
  vec4 wp = modelMatrix * vec4(position, 1.0);
  vec4 mv = viewMatrix * wp;
  vec3 c = (modelMatrix * vec4(0.0, 0.0, 0.0, 1.0)).xyz;
  vWorldDir = wp.xyz - c;
  vec3 n = normalize(mat3(viewMatrix) * (wp.xyz - c + vec3(1e-5)));
  vFront = smoothstep(-0.45, 0.3, dot(n, normalize(-mv.xyz)));
  vUv = uv;
  vY = wp.y;
  vR = length(position);
  gl_Position = projectionMatrix * mv;
}
`

export const ARC_FRAG = /* glsl */ `
${COMMON}
uniform float uIntensity;
uniform float uTone;
uniform float uTail;      // 0 = uniform, 1 = comet (bright head at uv.x = 1)
uniform float uFlowAmt;   // flowing streaks along the length
uniform float uFlowRate;
uniform float uBackDim;
uniform float uSoft;      // 1 = soft volumetric falloff across the tube
varying vec2 vUv;
varying float vFront;
varying float vY;
varying float vR;
varying vec3 vWorldDir;
void main() {
  float u = vUv.x;
  float wakeGate = smoothstep(vR * 0.48 - 0.18, vR * 0.48 + 0.32, uWake);
  float tail = mix(1.0, pow(clamp(u, 1e-4, 1.0), 1.55) * 1.28, uTail);
  float ends = smoothstep(0.0, 0.015, u) * smoothstep(1.0, 0.985, u);
  float streak = 0.5 + 0.5 * sin(u * 70.0 - uFlow * uFlowRate * 6.2831);
  streak = pow(clamp(streak, 1e-4, 1.0), 5.5);
  float subHarmonic = 0.5 + 0.5 * sin(u * 19.0 + uFlow * uFlowRate * 2.4);
  float flow = mix(1.0, 0.54 + 1.12 * streak + 0.14 * subHarmonic * uVoice, uFlowAmt);
  float acrossVal = sin(clamp(vUv.y, 0.0, 1.0) * 3.14159);
  float across = mix(1.0, acrossVal * acrossVal, uSoft);
  float d = (vY - uScanY) * 7.0;
  float rWaveD = (vR - uWaveR) * 8.5;
  float circD = (vR - uCircR) * 9.0;
  float scan = exp(-d * d) * uScanAmt + exp(-(rWaveD * rWaveD)) * uWaveAmt + exp(-(circD * circD)) * uCircAmt * 0.75;
  float heartGlow = uHeartbeat * 0.32 * exp(-vR * 3.2);
  float i = tail * ends * flow * across * mix(uBackDim, 1.0, vFront) * (1.0 + scan * 0.85 + heartGlow) * wakeGate;
  vec3 col = grade(paletteFlow(uTone + tail * 0.08 + streak * uFlowAmt * 0.12 + heartGlow * 0.1, vWorldDir, uTone)) * i * uIntensity * uEnergy;
  gl_FragColor = vec4(col, 1.0);
}
`

// ---------------------------------------------------------------------------
// Nucleus + atmospheric haze (camera-facing quads).
// ---------------------------------------------------------------------------
export const BILLBOARD_VERT = /* glsl */ `
uniform float uScale;
varying vec2 vP;
void main() {
  vec4 mv = modelViewMatrix * vec4(0.0, 0.0, 0.0, 1.0);
  mv.xy += position.xy * uScale;
  vP = position.xy;
  gl_Position = projectionMatrix * mv;
}
`

export const NUCLEUS_FRAG = /* glsl */ `
${COMMON}
uniform float uCore;
varying vec2 vP;
void main() {
  float r = length(vP);
  // Living heartbeat + breathing modulation of the central nucleus
  float pulse = 1.0 + uHeartbeat * 0.28 + uBreath * 0.065 + uAwareness * 0.08 + uVoice * 0.10;
  float flick = 0.92 + 0.05 * sin(uTime * 2.1) + 0.03 * sin(uTime * 5.3 + 1.3);
  float rScaled = r / (0.94 + 0.06 * pulse);
  float hot = exp(-rScaled * rScaled * 510.0) * (1.68 + uHeartbeat * 0.42);
  float inner = exp(-rScaled * rScaled * 62.0) * (0.30 + uHeartbeat * 0.10 + uFocus * 0.08);
  float body = exp(-r * 8.2) * (0.075 + uRelease * 0.03);
  float a = r > 1e-4 ? atan(vP.y, vP.x) : 0.0;
  // Counter-rotating corona filaments for organic solar presence
  float raysA = sin(a * 9.0 + uTime * 0.38) * sin(a * 5.0 - uTime * 0.25);
  float raysB = sin(a * 7.0 - uTime * 0.31 + 1.4) * cos(a * 11.0 + uTime * 0.19);
  float rays = clamp(0.5 + 0.34 * raysA + 0.22 * raysB, 0.0, 1.0);
  float r2 = rays * rays;
  rays = r2 * r2 * r2;
  float ray = rays * exp(-r * 8.6) * (0.13 + uHeartbeat * 0.06 + uVoice * 0.05);
  // Double-layered breathing plasma membrane around the core
  float shellR1 = 0.138 + 0.012 * uBreath + 0.016 * uHeartbeat + 0.008 * sin(uTime * 1.9 + a * 3.0);
  float shellD1 = (r - shellR1) / 0.018;
  float shell1 = exp(-(shellD1 * shellD1)) * (0.23 + uHeartbeat * 0.10);
  float shellR2 = 0.195 + 0.015 * uBreath - 0.006 * cos(uTime * 1.4 - a * 4.0);
  float shellD2 = (r - shellR2) / 0.024;
  float shell2 = exp(-(shellD2 * shellD2)) * (0.09 + uFocus * 0.06 + uAwareness * 0.05);
  vec3 nucP = vec3(vP.x * 1.4, vP.y * 1.4, sin(uTime * 0.45 + a) * 0.45);
  float nucFlow = ablitFlow(nucP, a * 0.15) * uAbliterated;
  vec3 dualHot = mix(vec3(1.0, 0.95, 0.84), vec3(0.84, 0.96, 1.0), uTheme);
  vec3 hotTint = mix(dualHot, vec3(1.0, 1.0, 1.0), uAutoMix);
  hotTint = mix(hotTint, vec3(1.0, 0.82, 0.84), nucFlow);
  vec3 innerTint = mix(paletteFlow(0.82, nucP, 0.1), mix(vec3(1.0, 0.46, 0.08), abliteratedPalette(0.82), nucFlow), uAutoMix);
  vec3 bodyTint = mix(paletteFlow(0.52, nucP, 0.3), mix(vec3(0.14, 0.72, 1.0), abliteratedPalette(0.52), nucFlow), uAutoMix);
  vec3 shell1Tint = mix(paletteFlow(0.76, nucP, 0.5), mix(vec3(1.0, 0.46, 0.08), abliteratedPalette(0.76), nucFlow), uAutoMix);
  vec3 shell2Tint = mix(paletteFlow(0.64, -nucP, 0.7), mix(vec3(0.14, 0.72, 1.0), abliteratedPalette(0.64), ablitFlow(-nucP, 0.7) * uAbliterated), uAutoMix);
  vec3 col = hotTint * hot
    + innerTint * inner
    + bodyTint * (body + ray)
    + shell1Tint * shell1
    + shell2Tint * shell2;
  float wakeCore = smoothstep(0.0, 0.35, uWake);
  col *= uCore * flick * wakeCore * smoothstep(1.0, 0.72, r);
  gl_FragColor = vec4(grade(col) * uEnergy, 1.0);
}
`

export const HAZE_FRAG = /* glsl */ `
${COMMON}
uniform float uAmount;
varying vec2 vP;
void main() {
  float r = length(vP);
  float breathScale = 1.0 + 0.04 * uBreath + 0.06 * uRelease;
  float rb = r / breathScale;
  float h = exp(-rb * rb * 3.1) * 0.62 + exp(-rb * 2.3) * 0.27;
  // Subtle volumetric ripple when circulatory surge passes through the atmosphere
  float cd = (r * 1.25 - uCircR) * 4.5;
  float circHalo = exp(-(cd * cd)) * uCircAmt * 0.18;
  h = (h + circHalo) * smoothstep(1.0, 0.58, r) * smoothstep(0.0, 0.55, uWake);
  gl_FragColor = vec4(grade(paletteFlow(0.34 + 0.06 * uAwareness, vec3(vP.x, vP.y, 0.35), 0.25)) * h * uAmount * uEnergy, 1.0);
}
`

// ---------------------------------------------------------------------------
// Projection platform (single procedural disc) + light column.
// ---------------------------------------------------------------------------
export const PLATFORM_VERT = /* glsl */ `
varying vec2 vP;
void main() {
  vP = position.xy;
  gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
}
`

export const PLATFORM_FRAG = /* glsl */ `
${COMMON}
uniform float uIntensity;
varying vec2 vP;

float ring(float r, float r0, float w, float fw) {
  float ww = max(w, fw * 0.75);
  float d = (r - r0) / ww;
  return exp(-d * d) * (w / ww);
}
float dashes(float a, float n, float duty, float rot) {
  float f = fract((a / 6.28318 + rot) * n);
  return step(f, duty);
}
float arcs(float a, float rot, float a0, float a1) {
  float x = fract(a / 6.28318 + rot);
  return step(a0, x) * step(x, a1);
}

void main() {
  float r = length(vP);
  float a = r > 1e-4 ? atan(vP.y, vP.x) : 0.0;
  float fw = fwidth(r);
  float t = uTime;

  float v = 0.0;
  v += exp(-r * r * 55.0) * 2.4;                                   // beam footprint
  v += ring(r, 0.20, 0.010, fw) * 1.5;
  v += ring(r, 0.30, 0.006, fw) * 1.1 * dashes(a, 64.0, 0.6, t * 0.03);
  v += ring(r, 0.42, 0.012, fw) * 1.6;
  v += ring(r, 0.42, 0.06, fw) * 0.22;
  v += ring(r, 0.56, 0.005, fw) * 0.8 * arcs(a, t * 0.02, 0.05, 0.62);
  v += ring(r, 0.70, 0.004, fw) * 0.65 * dashes(a, 180.0, 0.35, -t * 0.012);
  v += ring(r, 0.86, 0.009, fw) * 1.15;
  v += ring(r, 0.86, 0.05, fw) * 0.16;
  v += ring(r, 1.02, 0.004, fw) * 0.55 * (arcs(a, -t * 0.015, 0.0, 0.3) + arcs(a, -t * 0.015, 0.45, 0.8));
  // radial tick band
  float tick = step(0.6, fract(a / 6.28318 * 240.0)) * step(1.12, r) * step(r, 1.17);
  v += tick * 0.28;
  v += ring(r, 1.25, 0.008, fw) * 0.9;
  v += ring(r, 1.25, 0.07, fw) * 0.1;
  v += ring(r, 1.45, 0.004, fw) * 0.35 * dashes(a, 96.0, 0.5, t * 0.008);
  v += ring(r, 1.72, 0.004, fw) * 0.22 * arcs(a, t * 0.01, 0.1, 0.55);
  v += exp(-r * 2.2) * 0.12;                                       // floor bounce

  // a slow angular sweep of light around the platform + retrieval searchlight radar
  float sweep = pow(clamp(0.5 + 0.5 * cos(a - t * 0.45), 1e-4, 1.0), 10.0);
  float searchSweep = pow(clamp(0.5 + 0.5 * cos(a - uSearchAng), 1e-4, 1.0), 14.0) * uSearchAmt;
  // expanding ripple across the pedestal synchronized with the core's heartbeat
  float pRipple = ring(r, mod(uCircR * 1.15, 1.65), 0.035, fw) * uCircAmt * 0.55;
  v += pRipple;
  v *= (0.82 + 0.5 * sweep + 0.65 * searchSweep + 0.12 * uHeartbeat * exp(-r * 2.5)) * smoothstep(0.1, 0.85, uWake);
  v *= smoothstep(1.95, 1.6, r);

  float tone = 0.45 + 0.4 * exp(-r * 2.0) + 0.08 * searchSweep;
  gl_FragColor = vec4(grade(paletteFlow(tone, vec3(vP.x * 0.75, -0.4, vP.y * 0.75), 0.35)) * v * uIntensity * uEnergy, 1.0);
}
`

export const BEAM_VERT = /* glsl */ `
varying vec2 vUv;
varying float vFacing;
void main() {
  vec4 mv = modelViewMatrix * vec4(position, 1.0);
  vec3 n = normalize(normalMatrix * normal);
  vFacing = abs(dot(n, normalize(-mv.xyz)));
  vUv = uv;
  gl_Position = projectionMatrix * mv;
}
`

export const BEAM_FRAG = /* glsl */ `
${COMMON}
uniform float uIntensity;
varying vec2 vUv;
varying float vFacing;
void main() {
  float y = vUv.y;
  float fil = 0.5 + 0.5 * sin(vUv.x * 6.28318 * 19.0 + sin(vUv.x * 6.28318 * 5.0) * 2.0);
  fil = pow(clamp(fil, 1e-4, 1.0), 5.0);
  float rise = pow(clamp(0.5 + 0.5 * sin(y * 18.0 - uFlow * 4.2 + vUv.x * 12.0), 1e-4, 1.0), 4.0);
  // Ascending energy packet synchronized with the heartbeat
  float packet = exp(-pow((y - fract(uTime * 0.65)) * 5.5, 2.0)) * (0.28 + 0.35 * uHeartbeat);
  float fall = pow(clamp(1.0 - y, 1e-4, 1.0), 1.8) * smoothstep(0.0, 0.04, y);
  float v = fall * (0.26 + 0.82 * fil * (0.5 + 0.5 * rise) + packet) * pow(clamp(vFacing, 1e-4, 1.0), 1.4) * smoothstep(0.05, 0.7, uWake);
  float beamA = vUv.x * 6.28318;
  vec3 beamP = vec3(cos(beamA), y * 1.4 - 0.7, sin(beamA));
  gl_FragColor = vec4(grade(paletteFlow(0.7 + packet * 0.15, beamP, 0.5)) * v * uIntensity * uEnergy, 1.0);
}
`

// ---------------------------------------------------------------------------
// Atmosphere: drifting dust and out-of-focus motes.
// ---------------------------------------------------------------------------
export const DUST_VERT = /* glsl */ `
${COMMON}
attribute float aSeed;
attribute float aSize;
uniform float uIntensity;
uniform vec3 uBox;
varying vec3 vCol;
varying float vSoft;
void main() {
  vec3 p = position;
  p.y = mod(p.y + uTime * (0.014 + aSeed * 0.032) + uBox.y, uBox.y * 2.0) - uBox.y;
  // Gentle orbital swirl + breathing radial tide around the living core
  float swirl = uTime * (0.07 + 0.05 * aSeed) + aSeed * 31.4;
  p.x += sin(uTime * 0.12 + aSeed * 40.0) * 0.08 + cos(swirl) * 0.045 * (1.0 + uAwareness * 0.6);
  p.z += cos(uTime * 0.095 + aSeed * 23.0) * 0.08 + sin(swirl) * 0.045 * (1.0 + uAwareness * 0.6);
  float rCenter = length(p);
  vec3 radialDir = rCenter > 1e-4 ? p / rCenter : vec3(0.0, 1.0, 0.0);
  p += radialDir * (0.035 * uBreath + 0.08 * uRelease - 0.045 * uFocus) * exp(-rCenter * 0.45);
  vec4 mv = modelViewMatrix * vec4(p, 1.0);
  float dist = -mv.z;
  // defocus: farther from the focal plane -> larger and softer
  float defocus = clamp(abs(dist - 6.4) / 3.0, 0.0, 1.0);
  vSoft = defocus;
  float tw = 0.58 + 0.42 * sin(uTime * (0.55 + aSeed * 1.1) + aSeed * 70.0);
  float wakeGate = smoothstep(0.15, 0.9, uWake);
  vCol = grade(paletteFlow(0.45 + aSeed * 0.32 + uAwareness * 0.06, p * 0.5, aSeed)) * aSize * tw * uIntensity * uEnergy * mix(1.0, 0.35, defocus) * wakeGate;
  gl_PointSize = (1.2 + aSize * 2.0 + defocus * 9.0 * aSize) * uPx * (6.5 / dist);
  gl_Position = projectionMatrix * mv;
}
`

export const DUST_FRAG = /* glsl */ `
varying vec3 vCol;
varying float vSoft;
void main() {
  vec2 p = gl_PointCoord * 2.0 - 1.0;
  float d = dot(p, p);
  if (d > 1.0) discard;
  float sharp = exp(-d * 8.0);
  float disc = smoothstep(1.0, 0.7, d) * (0.55 + 0.45 * smoothstep(0.4, 1.0, d));
  gl_FragColor = vec4(vCol * mix(sharp, disc * 0.6, vSoft), 1.0);
}
`

// ---------------------------------------------------------------------------
// Interactive subsystem anchors.
// ---------------------------------------------------------------------------
export const ANCHOR_VERT = /* glsl */ `
${COMMON}
attribute float aIdx;
uniform float uHi;
uniform float uIntensity;
varying float vHi;
varying float vFront;
varying vec3 vPos;
void main() {
  vec4 mv = modelViewMatrix * vec4(position, 1.0);
  vec3 n = normalize(mat3(modelViewMatrix) * normalize(position));
  vFront = smoothstep(-0.15, 0.3, dot(n, normalize(-mv.xyz)));
  vHi = 1.0 - step(0.5, abs(aIdx - uHi));
  vPos = position;
  gl_PointSize = (18.0 + vHi * 10.0) * uPx * (6.5 / -mv.z);
  gl_Position = projectionMatrix * mv;
}
`

export const ANCHOR_FRAG = /* glsl */ `
${COMMON}
uniform float uIntensity;
varying float vHi;
varying float vFront;
varying vec3 vPos;
void main() {
  vec2 p = gl_PointCoord * 2.0 - 1.0;
  float r = length(p);
  if (r > 1.0) discard;
  float a = r > 1e-4 ? atan(p.y, p.x) : 0.0;
  float ringD = (r - 0.62) * 16.0;
  float ring = exp(-(ringD * ringD));
  float brackets = step(0.5, fract(a / 6.28318 * 4.0 + uTime * 0.08 * vHi + 0.125));
  ring *= mix(1.0, brackets, 0.75);
  float pip = exp(-r * r * 60.0) * 1.4;
  float glow = exp(-r * r * 6.0) * 0.12 * (1.0 + vHi * 2.0);
  float i = (ring * (0.55 + vHi * 0.9) + pip + glow) * mix(0.18, 1.0, vFront);
  gl_FragColor = vec4(grade(paletteFlow(0.8 + vHi * 0.12, vPos, 0.6)) * i * uIntensity * clamp(uEnergy, 0.2, 1.0), 1.0);
}
`

// ---------------------------------------------------------------------------
// Spontaneous synaptic activity: short-lived sparks that wander over the
// shells and lightning-like signal arcs that jump between circuit districts.
// Firing rate follows uSpark (derived from the real operational state) and
// rises locally wherever the user's cursor rests on the core.
// ---------------------------------------------------------------------------
export const SPARK_VERT = /* glsl */ `
${COMMON}
attribute float aSeed;
attribute float aRate;
uniform float uIntensity;
varying vec3 vCol;
varying float vFlash;
void main() {
  float cyc = uSparkClock * (0.16 + aRate * 0.24) + aSeed * 17.0;
  float id = floor(cyc);
  float ph = fract(cyc);
  float h = hash11(id * 1.37 + aSeed * 91.7);
  // re-seat the firing site every cycle so sparks wander across the shell
  vec3 ax = normalize(vec3(hash11(id + aSeed * 13.1), hash11(id * 2.3 + aSeed * 5.7), hash11(id * 3.1 + aSeed * 7.9)) - 0.5 + 1e-3);
  vec3 p = rotAxis(position, ax, (hash11(id * 4.7 + aSeed) - 0.5) * 0.6);
  vec4 wp = modelMatrix * vec4(p, 1.0);
  vec4 mv = viewMatrix * wp;
  float gd = distance(wp.xyz, uGaze);
  float g = exp(-gd * gd * 6.0) * uGazeAmt;
  float fire = step(h, clamp(uSpark * 0.55 + g * 0.6, 0.0, 0.95));
  float env = smoothstep(0.0, 0.015, ph) * exp(-ph * 16.0);
  vec3 n = normalize(mat3(modelViewMatrix) * normalize(p + vec3(1e-5)));
  float front = smoothstep(-0.3, 0.3, dot(n, normalize(-mv.xyz)));
  float wakeGate = smoothstep(0.4, 1.0, uWake);
  float i = fire * env * mix(0.22, 1.0, front) * wakeGate;
  vFlash = env;
  vCol = grade(paletteFlow(0.86 + 0.12 * env, p, aSeed)) * i * uIntensity * uEnergy;
  gl_PointSize = (4.0 + 14.0 * env) * uPx * (6.5 / -mv.z) * fire;
  gl_Position = projectionMatrix * mv;
}
`

export const SPARK_FRAG = /* glsl */ `
varying vec3 vCol;
varying float vFlash;
void main() {
  vec2 p = gl_PointCoord * 2.0 - 1.0;
  float d = dot(p, p);
  if (d > 1.0) discard;
  float core = exp(-d * 14.0);
  float halo = exp(-d * 3.0) * 0.35;
  float glint = (exp(-abs(p.x) * 18.0) * exp(-p.y * p.y * 3.0) + exp(-abs(p.y) * 18.0) * exp(-p.x * p.x * 3.0)) * 0.55 * vFlash;
  gl_FragColor = vec4(vCol * (core + halo + glint), 1.0);
}
`

export const SYNAPSE_VERT = /* glsl */ `
${COMMON}
attribute float aT;
attribute float aSeed;
attribute float aRate;
uniform float uIntensity;
varying vec3 vCol;
void main() {
  float cyc = uSparkClock * (0.09 + aRate * 0.14) + aSeed * 23.0;
  float id = floor(cyc);
  float ph = fract(cyc);
  vec4 wp = modelMatrix * vec4(position, 1.0);
  vec4 mv = viewMatrix * wp;
  float gd = distance(wp.xyz, uGaze);
  float g = exp(-gd * gd * 5.0) * uGazeAmt;
  float fire = step(hash11(id * 1.91 + aSeed * 57.3), clamp(uSpark * 0.5 + g * 0.5, 0.0, 0.9));
  // a signal head races along the arc, leaving a decaying ionised trail
  float head = ph * 3.2;
  float dt = head - aT;
  float trail = dt >= 0.0 ? exp(-dt * 4.5) : exp(dt * 40.0);
  float alive = smoothstep(0.0, 0.02, ph) * (1.0 - smoothstep(0.3, 0.55, ph));
  float flick = 0.72 + 0.28 * sin(uTime * 57.0 + aT * 31.0 + aSeed * 11.0);
  vec3 n = normalize(mat3(modelViewMatrix) * normalize(position + vec3(1e-5)));
  float front = smoothstep(-0.3, 0.3, dot(n, normalize(-mv.xyz)));
  float wakeGate = smoothstep(0.4, 1.0, uWake);
  float i = fire * trail * alive * flick * mix(0.2, 1.0, front) * wakeGate;
  vCol = grade(paletteFlow(0.8 + 0.16 * trail, position, aSeed)) * i * uIntensity * uEnergy;
  gl_Position = projectionMatrix * mv;
}
`

// ---------------------------------------------------------------------------
// Post: bloom chain + filmic composite to a premultiplied-alpha canvas.
// ---------------------------------------------------------------------------
export const FS_VERT = /* glsl */ `
varying vec2 vUv;
void main() {
  vUv = uv;
  gl_Position = vec4(position.xy, 0.0, 1.0);
}
`

export const DOWN_FRAG = /* glsl */ `
uniform sampler2D tSrc;
uniform vec2 uTexel;
uniform float uThreshold;
varying vec2 vUv;
void main() {
  vec3 c = texture2D(tSrc, vUv + uTexel * vec2(-0.5, -0.5)).rgb
         + texture2D(tSrc, vUv + uTexel * vec2(0.5, -0.5)).rgb
         + texture2D(tSrc, vUv + uTexel * vec2(-0.5, 0.5)).rgb
         + texture2D(tSrc, vUv + uTexel * vec2(0.5, 0.5)).rgb;
  c *= 0.25;
  float l = max(c.r, max(c.g, c.b));
  float k = max(l - uThreshold, 0.0) / max(l, 1e-4);
  gl_FragColor = vec4(c * k, 1.0);
}
`

export const BLUR_FRAG = /* glsl */ `
uniform sampler2D tSrc;
uniform vec2 uDir;
varying vec2 vUv;
void main() {
  vec3 c = texture2D(tSrc, vUv).rgb * 0.2270270270;
  c += texture2D(tSrc, vUv + uDir * 1.3846153846).rgb * 0.3162162162;
  c += texture2D(tSrc, vUv - uDir * 1.3846153846).rgb * 0.3162162162;
  c += texture2D(tSrc, vUv + uDir * 3.2307692308).rgb * 0.0702702703;
  c += texture2D(tSrc, vUv - uDir * 3.2307692308).rgb * 0.0702702703;
  gl_FragColor = vec4(c, 1.0);
}
`

export const COMPOSITE_FRAG = /* glsl */ `
uniform sampler2D tScene;
uniform sampler2D tB1;
uniform sampler2D tB2;
uniform sampler2D tB3;
uniform float uBloom;
uniform float uExposure;
varying vec2 vUv;
vec3 aces(vec3 x) {
  return clamp((x * (2.51 * x + 0.03)) / (x * (2.43 * x + 0.59) + 0.14), 0.0, 1.0);
}
void main() {
  vec3 s = texture2D(tScene, vUv).rgb;
  vec3 b = texture2D(tB1, vUv).rgb * 0.45 + texture2D(tB2, vUv).rgb * 0.65 + texture2D(tB3, vUv).rgb * 0.9;
  vec3 c = aces((s + b * uBloom) * uExposure);
  float n = fract(sin(dot(gl_FragCoord.xy, vec2(12.9898, 78.233))) * 43758.5453);
  c += (n - 0.5) / 255.0;
  c = max(c, 0.0);
  float a = clamp(max(c.r, max(c.g, c.b)) * 1.1, 0.0, 1.0);
  gl_FragColor = vec4(min(c, vec3(a)), a);
}
`
