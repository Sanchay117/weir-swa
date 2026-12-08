// WebGL2 Glass Light Toggle with 17x17 CPU spring-physics pixel-morph icons.
// Adapted from Interaction Atlas UI Library (gallery-glass-light-toggle) with
// transparent LED-halo alpha compositing and local-rect input for navbar mounting.

export function mountGlassLightToggle(canvas, { initialLight = true, onThemeChange } = {}) {
  if (!canvas) return null;
  const gl = canvas.getContext("webgl2", { alpha: true, antialias: false, premultipliedAlpha: false });
  if (!gl) return null;

  const TRACK = { w: 432, h: 224, r: 72 };
  const PAD = 13;
  const KNOB_HALF = (TRACK.h - PAD * 2) / 2; // 99
  const KNOB_R = 58;
  // Crisp 11x11 matrix tuned for compact navbar scale (eliminates sub-pixel Moire striping)
  const GRID = 11, C0 = 5, PITCH = 9.4, PSIZE = 7.0;

  let dpr = 1, vw = 0, vh = 0, cx = 0, cy = 0, leftX = 0, rightX = 0, S = 1;
  const box = { x: 0, y: 0, w: TRACK.w + 140, h: TRACK.h + 140 };

  function buildMoon() {
    const out = [];
    for (let y = 0; y < GRID; y++) {
      for (let x = 0; x < GRID; x++) {
        const dx = x - C0, dy = y - C0;
        const inMain = dx * dx + dy * dy <= 4.25 * 4.25;
        const sx = x - 7.1, sy = y - 3.4;
        const inShadow = sx * sx + sy * sy <= 3.45 * 3.45;
        if (inMain && !inShadow) out.push({ x, y, b: 1, kind: "lit" });
        else if (inMain && inShadow && (x + y) % 2 === 0) out.push({ x, y, b: 0.24, kind: "earth" });
      }
    }
    for (const c of out) {
      if ((c.x === 2 && c.y === 6) || (c.x === 4 && c.y === 8)) c.b = 0.55;
    }
    const stars = [
      [9, 1, 1], [8, 1, 0.45], [10, 1, 0.45], [9, 0, 0.45], [9, 2, 0.45], [7, 0, 0.72], [10, 4, 0.58],
    ];
    for (const [x, y, b] of stars) out.push({ x, y, b, kind: "star" });
    return out;
  }

  function buildSun() {
    const m = new Map();
    const add = (x, y, b, kind, ang = 0) => {
      const k = `${x},${y}`;
      if (!m.has(k)) m.set(k, { x, y, b, kind, ang });
    };
    for (let y = 0; y < GRID; y++) {
      for (let x = 0; x < GRID; x++) {
        const dx = x - C0, dy = y - C0;
        if (dx * dx + dy * dy <= 2.35 * 2.35) add(x, y, 1, "core");
      }
    }
    for (let a = 0; a < 8; a++) {
      const ang = (a * Math.PI) / 4;
      const rs = a % 2 ? [3.75, 4.7] : [3.65, 4.75];
      for (const r of rs) add(Math.round(C0 + Math.cos(ang) * r), Math.round(C0 + Math.sin(ang) * r), 1, "ray", ang);
    }
    return [...m.values()];
  }

  const MOON = buildMoon();
  const SUN = buildSun();

  const angKey = (c) => {
    const a = Math.atan2(c.y - C0, c.x - C0);
    return ((a + Math.PI * 0.75 + Math.PI * 2) % (Math.PI * 2)) + Math.hypot(c.x - C0, c.y - C0) * 1e-3;
  };
  const rnd = (a, b) => a + Math.random() * (b - a);

  function pairUp() {
    const A = [...MOON].sort((p, q) => angKey(p) - angKey(q));
    const B = [...SUN].sort((p, q) => angKey(p) - angKey(q));
    const pairs = [];
    const big = A.length >= B.length ? A : B;
    const small = big === A ? B : A;
    let last = -1;
    for (let i = 0; i < big.length; i++) {
      const j = Math.floor((i * small.length) / big.length);
      const first = j !== last;
      last = j;
      const s = { ...small[j], b: first ? small[j].b : 0 };
      pairs.push(big === A ? [big[i], s] : [s, big[i]]);
    }
    return pairs.map(([a, b]) => {
      const lead = 1 - a.x / (GRID - 1);
      return {
        a, b,
        delay: 0.04 + lead * 0.26 + rnd(0, 0.06),
        curl: rnd(-1, 1) * 16 + (a.y - C0) * 0.9,
        lift: rnd(2, 12),
        k: rnd(260, 460),
        drag: rnd(0.004, 0.016),
        phase: rnd(0, Math.PI * 2),
        tw: rnd(1.5, 3.2),
        x: 0, y: 0, vx: 0, vy: 0, inited: false,
      };
    });
  }
  const PIX = pairUp();

  const pcan = document.createElement("canvas");
  const pctx = pcan.getContext("2d");
  const gcan = document.createElement("canvas");
  const gctx = gcan.getContext("2d");
  const HAS_FILTER = typeof gctx.filter === "string" && ((gctx.filter = "blur(1px)"), gctx.filter === "blur(1px)");
  gctx.filter = "none";

  const P = {
    path: "glass",
    moonColor: "#6f86ff",
    sunColor: "#ffa82e",
    intensity: 1.95,
    lightWidth: 0.92,
    orbit: true,
    refraction: 40,
    frost: 0.76,
    swirl: 1.62,
    burst: 0.38,
    glow: 0.64,
    stiffness: 129,
  };
  const hex = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16) / 255);

  const initP = initialLight ? 1 : 0;
  const state = {
    p: initP,
    v: 0,
    target: initP,
    dragging: false,
    dragStartX: 0,
    dragStartP: initP,
    moved: 0,
    lastT: 0,
    dragV: 0,
    hover: 0,
    hoverT: 0,
    press: 0,
    pressT: 0,
    led: 1,
    kick: 0,
    dir: initialLight ? -1 : 1,
    sp: initP,
    spv: 0,
    lastReportedLight: initialLight,
  };

  const smooth = (a, b, x) => {
    const t = Math.min(1, Math.max(0, (x - a) / (b - a)));
    return t * t * (3 - 2 * t);
  };
  const easeIO = (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);

  function resize() {
    // 4x supersampled backing buffer for ultra-crisp edges and refracted pixel icons
    dpr = Math.min(Math.max(window.devicePixelRatio || 1, 2) * 2, 4);
    const rect = canvas.getBoundingClientRect();
    vw = Math.max(72, rect.width || 96);
    vh = Math.max(36, rect.height || 48);
    canvas.width = Math.round(vw * dpr);
    canvas.height = Math.round(vh * dpr);
    cx = vw / 2;
    cy = vh / 2;
    S = Math.min((vw - 18) / TRACK.w, (vh - 14) / TRACK.h);
    const inner = TRACK.w / 2 - PAD - KNOB_HALF;
    leftX = cx - inner;
    rightX = cx + inner;
    box.x = cx - box.w / 2;
    box.y = cy - box.h / 2;
    const pScale = 2;
    pcan.width = Math.round(box.w * pScale);
    pcan.height = Math.round(box.h * pScale);
    gcan.width = Math.round(box.w);
    gcan.height = Math.round(box.h);
    gl.viewport(0, 0, canvas.width, canvas.height);
  }

  const VS = `#version 300 es
in vec2 a; void main(){ gl_Position = vec4(a,0.,1.); }`;

  const FS = `#version 300 es
precision highp float;
out vec4 o;
uniform vec2 uRes; uniform float uDpr; uniform float uScale;
uniform vec2 uC; uniform vec2 uTH; uniform float uTR;
uniform vec2 uK; uniform vec2 uKH; uniform float uKR;
uniform float uTheme, uTime, uLed, uLift;
uniform vec4 uBox;
uniform sampler2D uPix, uGlow;
uniform vec3 uLight;
uniform float uTheta, uHalfW, uRefract, uFrost, uGlowAmt;
#define AMBER uLight
float gPixA = 0.;

vec3 glow(vec3 col, float amt){
  vec3 dark = col + uLight * amt;
  vec3 lit  = mix(col, uLight * 1.04 + 0.03, clamp(1. - exp(-amt * 1.3), 0., 0.88));
  return mix(dark, lit, uTheme);
}

float sdRB(vec2 p, vec2 b, float r){ vec2 q = abs(p) - b + r; return length(max(q,0.)) + min(max(q.x,q.y),0.) - r; }

float tex(sampler2D s, vec2 p){
  vec2 uv = (p - uBox.xy) / uBox.zw;
  if (uv.x < 0. || uv.y < 0. || uv.x > 1. || uv.y > 1.) return 0.;
  return texture(s, uv).a;
}

float ledSd(vec2 p){
  vec2 q = p - uK;
  float sk = sdRB(q, uKH, uKR);
  float a = atan(q.y, q.x);
  float da = abs(atan(sin(a - uTheta), cos(a - uTheta)));
  float tang = max(da - uHalfW, 0.) * 104.;
  float rad = sk - 6.5;
  return length(vec2(rad, tang)) - 1.5;
}

float ledFloor(vec2 p){
  float ls = max(ledSd(p), 0.);
  return (exp(-ls/14.)*0.85 + exp(-ls/55.)*0.32) * uLed;
}

vec3 floorScene(vec2 p, float frost, vec2 ca){
  float th = uTheme;
  vec3 base = mix(vec3(0.030), vec3(0.900), th);
  base *= 1. + (p.y - uC.y)/uTH.y * mix(0.05, 0.012, th);
  float sOff = sdRB(p - uC - vec2(0., 7.), uTH, uTR);
  float inner = smoothstep(-14., 3., sOff);
  base = mix(base * (1. - inner*0.6), base - inner*0.085, th);

  float g = ledFloor(p);
  base = glow(base, g*0.55);

  vec3 a;
  a.r = mix(tex(uPix, p - ca), tex(uGlow, p - ca)*1.35, frost);
  a.g = mix(tex(uPix, p     ), tex(uGlow, p     )*1.35, frost);
  a.b = mix(tex(uPix, p + ca), tex(uGlow, p + ca)*1.35, frost);
  float lum = dot(base, vec3(0.299, 0.587, 0.114));
  float inkT = smoothstep(0.40, 0.56, lum);
  vec3 pc = mix(vec3(1.0, 0.965, 0.925), vec3(0.11, 0.105, 0.10), inkT);
  pc = mix(pc + AMBER*g*0.9, pc + vec3(0.25,0.08,0.0)*g, th);
  gPixA = clamp(a.g, 0., 1.);
  vec3 col = mix(base, pc, clamp(a, 0., 1.));
  col += vec3(1.0, 0.78, 0.55) * tex(uGlow, p) * uGlowAmt * (1. - th);
  return col;
}

void main(){
  vec2 praw = vec2(gl_FragCoord.x, uRes.y - gl_FragCoord.y) / uDpr;
  vec2 p = uC + (praw - uC) / uScale;
  float th = uTheme;

  float st = sdRB(p - uC, uTH, uTR);
  float sk = sdRB(p - uK, uKH, uKR);
  float lsd = ledSd(p);
  // Screen-space calibrated AA width (1.35 backing pixels in design units)
  float aa = 1.35 / max(uScale * uDpr, 0.05);

  // Transparent halo outside the track: only LED spill renders
  float ls = max(lsd, 0.);
  float spill = (exp(-ls / 16.) * 0.62 + exp(-ls / 58.) * 0.28) * uLed;
  vec3 col = uLight * 1.12;
  float alpha = clamp(spill * 0.45, 0.0, 0.78);

  // Track body
  if (st < aa * 2.5) {
    vec3 tc = floorScene(p, 0., vec2(0.));
    float sk0 = sdRB(p - uK - vec2(0., 7. + uLift * 5.), uKH, uKR);
    float ksh = 1. - smoothstep(-8., 20. + uLift * 8., sk0);
    tc *= 1. - ksh * mix(0.6, 0.2, th);
    float rim = 1. - smoothstep(0., aa * 1.8, abs(st + aa * 0.8));
    float bottom = smoothstep(-uTH.y * 0.6, uTH.y, p.y - uC.y);
    tc += rim * mix(mix(0.05, 0.14, bottom), mix(-0.06, 0.12, bottom), th);
    float trackCov = 1. - smoothstep(-aa, aa, st);
    col = mix(col, tc, trackCov);
    alpha = max(alpha, trackCov);
  }

  // Refracting glass knob
  if (sk < aa * 2.5) {
    vec2 e = vec2(0.5, 0.);
    vec2 n = vec2(sdRB(p + e.xy - uK, uKH, uKR) - sdRB(p - e.xy - uK, uKH, uKR),
                  sdRB(p + e.yx - uK, uKH, uKR) - sdRB(p - e.yx - uK, uKH, uKR));
    n = n / max(length(n), 1e-4);
    float d = max(-sk, 0.);
    float t = clamp(d / 26., 0., 1.);
    float slope = pow(1. - t, 2.6);

    vec2 off = -n * slope * uRefract - (p - uK) * 0.055;
    float frost = 0.06 + uFrost * slope;
    vec3 g = floorScene(p + off, frost, n * slope * 2.4 + (p - uK) * 0.004);

    float vy = clamp((p.y - (uK.y - uKH.y)) / (2. * uKH.y), 0., 1.);
    vec3 dGlass = g * 0.84 + vec3(0.145) * (1. - vy * 0.55);
    vec3 lGlass = mix(g, vec3(0.99), 0.5 * (1. - gPixA * 0.8));
    vec3 kc = mix(dGlass, lGlass, th);

    float lq = max(lsd, 0.);
    float sc = (exp(-lq / 24.) * 0.8 + exp(-lq / 64.) * 0.2) * uLed;
    kc = glow(kc, sc * 0.8);
    float rg = exp(-d / 2.6) * exp(-lq / 40.) * uLed;
    kc = glow(kc, rg * 1.3);

    vec2 Ld = normalize(vec2(-0.35, -1.0));
    float ndl = dot(n, Ld);
    kc += pow(max(ndl, 0.), 2.) * exp(-d / 1.8) * mix(0.45, 0.72, th);
    kc += max(ndl, 0.) * slope * mix(0.08, 0.16, th);
    kc *= 1. - max(-ndl, 0.) * slope * mix(0.28, 0.07, th);
    kc += exp(-d / 1.1) * mix(0.08, 0.14, th);

    float knobCov = 1. - smoothstep(-aa, aa, sk);
    col = mix(col, kc, knobCov);
    alpha = max(alpha, knobCov);
  }

  // Edge-lit LED source
  float lm = 1. - smoothstep(-aa, aa, lsd);
  vec3 lc = mix(uLight * 1.08, mix(uLight, vec3(1.0), 0.65), smoothstep(-0.2, -1.6, lsd));
  col = mix(col, lc * (0.85 + 0.35 * uLed), lm);
  float edgeGlow = exp(-max(lsd, 0.) / 5.0) * 0.58 * uLed * (1. - lm);
  col = glow(col, edgeGlow);
  alpha = max(alpha, max(lm, clamp(edgeGlow * 0.65, 0., 0.88)));

  o = vec4(clamp(col, 0., 1.), clamp(alpha, 0., 1.));
}`;

  function compile(type, src) {
    const s = gl.createShader(type);
    gl.shaderSource(s, src);
    gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
    return s;
  }

  const prog = gl.createProgram();
  gl.attachShader(prog, compile(gl.VERTEX_SHADER, VS));
  gl.attachShader(prog, compile(gl.FRAGMENT_SHADER, FS));
  gl.linkProgram(prog);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(prog));
  gl.useProgram(prog);

  const buf = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, buf);
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
  const aLoc = gl.getAttribLocation(prog, "a");
  gl.enableVertexAttribArray(aLoc);
  gl.vertexAttribPointer(aLoc, 2, gl.FLOAT, false, 0, 0);

  const U = {};
  for (const n of [
    "uScale", "uLight", "uTheta", "uHalfW", "uRefract", "uFrost", "uGlowAmt",
    "uRes", "uDpr", "uC", "uTH", "uTR", "uK", "uKH", "uKR",
    "uTheme", "uTime", "uLed", "uLift", "uBox", "uPix", "uGlow",
  ]) {
    U[n] = gl.getUniformLocation(prog, n);
  }

  function mkTex(unit) {
    const t = gl.createTexture();
    gl.activeTexture(gl.TEXTURE0 + unit);
    gl.bindTexture(gl.TEXTURE_2D, t);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    return t;
  }
  const texPix = mkTex(0);
  const texGlow = mkTex(1);
  gl.uniform1i(U.uPix, 0);
  gl.uniform1i(U.uGlow, 1);

  function pixelTarget(px, p, time, kx) {
    const t = Math.min(1, Math.max(0, (p - px.delay) / 0.62));
    const e = easeIO(t);
    const ox = (px.a.x - C0) * PITCH, oy = (px.a.y - C0) * PITCH;
    const tx = (px.b.x - C0) * PITCH, ty = (px.b.y - C0) * PITCH;
    const dx = tx - ox, dy = ty - oy, len = Math.hypot(dx, dy) || 1;
    const nx = -dy / len, ny = dx / len;
    const arc = Math.sin(Math.PI * e);
    let x = ox + dx * e + nx * px.curl * P.swirl * arc;
    let y = oy + dy * e + ny * px.curl * P.swirl * arc;
    const r = Math.hypot(x, y) || 1;
    x += (x / r) * px.lift * arc * 1.4 * P.burst;
    y += (y / r) * px.lift * arc * 1.4 * P.burst;

    let ba = px.a.b, bb = px.b.b;
    if (px.a.kind === "star") ba *= 0.45 + 0.55 * Math.pow(Math.sin(time * px.tw + px.phase), 2);
    if (px.b.kind === "ray") bb *= 0.78 + 0.22 * (0.5 + 0.5 * Math.sin(time * 2.2 - px.b.ang));
    const bright = (ba + (bb - ba) * e) * (1 + 0.3 * arc);
    const size = PSIZE * (1 - 0.45 * arc);
    return { x: kx + x, y: cy + y, bright, size };
  }

  let lastT = performance.now();
  function frame(now) {
    const dt = Math.min(1 / 30, (now - lastT) / 1000);
    lastT = now;
    const time = now / 1000;
    const s = state;

    if (!s.dragging) {
      const k = P.stiffness, c = 2 * Math.sqrt(k) * 0.6;
      const steps = 4, h = dt / steps;
      for (let i = 0; i < steps; i++) {
        const a = -k * (s.p - s.target) - c * s.v;
        s.v += a * h;
        s.p += s.v * h;
      }
    }
    s.hover += (s.hoverT - s.hover) * Math.min(1, dt * 10);
    s.press += (s.pressT - s.press) * Math.min(1, dt * 18);
    s.kick *= Math.exp(-dt * 3.5);
    s.led = 1 + s.hover * 0.08 + Math.min(Math.abs(s.v) * 0.05, 0.18) + s.kick * 0.12;

    const pc = Math.min(1, Math.max(0, s.p));
    const over = Math.max(-s.p, s.p - 1, 0);
    const speed = Math.abs(s.v);
    const stretch = Math.min(speed * 6.5, 16);
    let khx = KNOB_HALF + stretch - over * 110;
    let khy = Math.min(KNOB_HALF - stretch * 0.45 + over * 30, KNOB_HALF + 5);
    const squeeze = 1 - s.press * 0.035;
    khx *= squeeze;
    khy *= squeeze;
    let kx = leftX + (rightX - leftX) * pc;
    if (s.p > 1) kx += over * 110;
    else if (s.p < 0) kx -= over * 110;
    const theme = smooth(0.18, 0.82, pc);

    {
      const goal = easeIO(pc), k = 70, c = 2 * Math.sqrt(k);
      s.spv += (-k * (s.sp - goal) - c * s.spv) * dt;
      s.sp += s.spv * dt;
    }
    const sp = Math.min(1, Math.max(0, s.sp));
    if (sp < 0.015) s.dir = 1;
    else if (sp > 0.985) s.dir = -1;
    const HALF = Math.PI / 2;
    const theta = s.dir > 0 ? HALF - Math.PI * sp : -HALF - Math.PI * (1 - sp);
    const cm = hex(P.moonColor), cs = hex(P.sunColor);

    const kvx = s.v * (rightX - leftX);
    for (const px of PIX) {
      const tg = pixelTarget(px, pc, time, 0);
      const rx = tg.x, ry = tg.y - cy;
      if (!px.inited) {
        px.x = rx; px.y = ry; px.vx = 0; px.vy = 0; px.inited = true;
      }
      const kk = px.k, cc = 2 * Math.sqrt(kk) * 0.72;
      px.vx += (-kk * (px.x - rx) - cc * px.vx) * dt;
      px.vy += (-kk * (px.y - ry) - cc * px.vy) * dt;
      px.x += px.vx * dt;
      px.y += px.vy * dt;
      const drag = Math.max(-14, Math.min(14, -kvx * px.drag));
      px.sx = kx + px.x + drag;
      px.sy = cy + px.y;
      px.bright = tg.bright;
      px.size = tg.size;
    }

    const pScale = 2;
    pctx.setTransform(1, 0, 0, 1, 0, 0);
    pctx.clearRect(0, 0, pcan.width, pcan.height);
    pctx.setTransform(pScale, 0, 0, pScale, -box.x * pScale, -box.y * pScale);
    pctx.fillStyle = "#fff";
    for (const px of PIX) {
      if (px.bright <= 0.002) continue;
      pctx.globalAlpha = Math.min(1, px.bright);
      const sz = px.size;
      pctx.fillRect(px.sx - sz / 2, px.sy - sz / 2, sz, sz);
    }
    pctx.globalAlpha = 1;

    gctx.setTransform(1, 0, 0, 1, 0, 0);
    gctx.clearRect(0, 0, gcan.width, gcan.height);
    if (HAS_FILTER) {
      gctx.filter = "blur(3.5px)";
      gctx.drawImage(pcan, 0, 0, gcan.width, gcan.height);
      gctx.filter = "none";
    } else {
      gctx.drawImage(pcan, 0, 0, gcan.width, gcan.height);
    }

    gl.clearColor(0, 0, 0, 0);
    gl.clear(gl.COLOR_BUFFER_BIT);
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, texPix);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, pcan);
    gl.activeTexture(gl.TEXTURE1);
    gl.bindTexture(gl.TEXTURE_2D, texGlow);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, gcan);

    gl.uniform2f(U.uRes, canvas.width, canvas.height);
    gl.uniform1f(U.uDpr, dpr);
    gl.uniform1f(U.uScale, S);
    gl.uniform2f(U.uC, cx, cy);
    gl.uniform2f(U.uTH, TRACK.w / 2, TRACK.h / 2);
    gl.uniform1f(U.uTR, TRACK.r);
    gl.uniform2f(U.uK, kx, cy);
    gl.uniform2f(U.uKH, khx, khy);
    gl.uniform1f(U.uKR, Math.min(KNOB_R, khx - 1, khy - 1));
    gl.uniform1f(U.uTheme, theme);
    gl.uniform1f(U.uTime, time);
    gl.uniform1f(U.uLed, s.led * P.intensity);
    gl.uniform3f(
      U.uLight,
      cm[0] + (cs[0] - cm[0]) * theme,
      cm[1] + (cs[1] - cm[1]) * theme,
      cm[2] + (cs[2] - cm[2]) * theme
    );
    gl.uniform1f(U.uTheta, theta);
    gl.uniform1f(U.uHalfW, P.lightWidth);
    gl.uniform1f(U.uRefract, P.refraction);
    gl.uniform1f(U.uFrost, P.frost);
    gl.uniform1f(U.uGlowAmt, P.glow);
    gl.uniform1f(U.uLift, s.hover * (1 - s.press));
    gl.uniform4f(U.uBox, box.x, box.y, box.w, box.h);
    gl.drawArrays(gl.TRIANGLES, 0, 3);

    const isLightNow = theme > 0.5;
    if (isLightNow !== s.lastReportedLight) {
      s.lastReportedLight = isLightNow;
      onThemeChange?.(isLightNow);
    }

    requestAnimationFrame(frame);
  }

  function localXY(e) {
    const rect = canvas.getBoundingClientRect();
    return [e.clientX - rect.left, e.clientY - rect.top];
  }
  const toD = (x, y) => [cx + (x - cx) / S, cy + (y - cy) / S];
  function inRoundRect(x, y, hx0, hy0, hw, hh, r) {
    const qx = Math.abs(x - hx0) - hw + r;
    const qy = Math.abs(y - hy0) - hh + r;
    return Math.hypot(Math.max(qx, 0), Math.max(qy, 0)) + Math.min(Math.max(qx, qy), 0) - r <= 0;
  }
  const knobX = () => leftX + (rightX - leftX) * Math.min(1, Math.max(0, state.p));
  const overKnob = (x, y) => inRoundRect(x, y, knobX(), cy, KNOB_HALF + 16, KNOB_HALF + 16, KNOB_R);

  function toggle() {
    state.target = state.target > 0.5 ? 0 : 1;
    state.kick = 1;
  }

  canvas.addEventListener("pointermove", (e) => {
    const s = state;
    const [lx] = localXY(e);
    canvas.style.cursor = s.dragging ? "grabbing" : "pointer";
    s.hoverT = e.pointerType === "mouse" ? 1 : 0;
    if (!s.dragging) return;
    const dx = (lx - s.dragStartX) / S;
    s.moved = Math.max(s.moved, Math.abs(dx) * S);
    let p = s.dragStartP + dx / (rightX - leftX);
    if (p > 1) p = 1 + (p - 1) * 0.22;
    if (p < 0) p = p * 0.22;
    const t = performance.now();
    const ddt = Math.max(1, t - s.lastT) / 1000;
    s.dragV = s.dragV * 0.6 + ((p - s.p) / ddt) * 0.4;
    s.v = s.dragV;
    s.p = p;
    s.lastT = t;
  });

  canvas.addEventListener("pointerdown", (e) => {
    const s = state;
    const [lx, ly] = localXY(e);
    canvas.setPointerCapture(e.pointerId);
    s.pressT = 1;
    s.moved = 0;
    if (overKnob(...toD(lx, ly))) {
      s.dragging = true;
      s.dragStartX = lx;
      s.dragStartP = s.p;
      s.lastT = performance.now();
      s.dragV = 0;
    } else {
      s.pendingClick = true;
    }
  });

  function release() {
    const s = state;
    s.pressT = 0;
    if (s.dragging) {
      s.dragging = false;
      if (s.moved < 4) toggle();
      else {
        s.target = s.p + s.dragV * 0.15 > 0.5 ? 1 : 0;
        s.kick = 0.6;
      }
    } else if (s.pendingClick) {
      toggle();
    }
    s.pendingClick = false;
  }

  canvas.addEventListener("pointerup", release);
  canvas.addEventListener("pointercancel", release);
  canvas.addEventListener("pointerleave", () => {
    state.hoverT = 0;
  });
  canvas.addEventListener("keydown", (e) => {
    if (e.code === "Space" || e.code === "Enter") {
      e.preventDefault();
      toggle();
    }
  });
  window.addEventListener("resize", () => {
    resize();
    for (const px of PIX) px.inited = false;
  });

  resize();
  requestAnimationFrame(frame);
  return { toggle };
}
