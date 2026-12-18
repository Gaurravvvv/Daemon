"use client";

import { useEffect, useRef, useSyncExternalStore } from "react";
import { useTheme } from "next-themes";
import { useIsClient } from "@/lib/auth-role";

export type HeroBgMode = "aurora" | "terrain" | "cluster" | "horizon";

export const HERO_BG_OPTIONS: ReadonlyArray<{
  id: HeroBgMode;
  label: string;
}> = [
  { id: "aurora", label: "Aurora Shader" },
  { id: "terrain", label: "3D Wave Terrain" },
  { id: "cluster", label: "3D Cluster Arcs" },
  { id: "horizon", label: "Horizon Grid" },
];

function subscribeReducedMotion(cb: () => void) {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
    return () => {};
  }
  const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
  mq.addEventListener("change", cb);
  return () => mq.removeEventListener("change", cb);
}

function getReducedMotionSnapshot() {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
    return false;
  }
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

interface PointerState {
  targetX: number;
  targetY: number;
  targetHover: number;
  x: number;
  y: number;
  hover: number;
}

const VERTEX_SHADER_SRC = `
attribute vec2 aPosition;
varying vec2 vUv;
void main() {
  vUv = aPosition * 0.5 + 0.5;
  gl_Position = vec4(aPosition, 0.0, 1.0);
}
`;

const AURORA_FRAGMENT_SHADER_SRC = `
precision highp float;

varying vec2 vUv;
uniform float uTime;
uniform vec2 uResolution;
uniform vec2 uMouse;
uniform float uHover;
uniform float uIsDark;

// Simplex-style 2D gradient noise
vec3 mod289(vec3 x) { return x - floor(x * (1.0 / 289.0)) * 289.0; }
vec2 mod289(vec2 x) { return x - floor(x * (1.0 / 289.0)) * 289.0; }
vec3 permute(vec3 x) { return mod289(((x * 34.0) + 1.0) * x); }

float snoise(vec2 v) {
  const vec4 C = vec4(0.211324865405187, 0.366025403784439,
                      -0.577350269189626, 0.024390243902439);
  vec2 i  = floor(v + dot(v, C.yy));
  vec2 x0 = v - i + dot(i, C.xx);
  vec2 i1 = (x0.x > x0.y) ? vec2(1.0, 0.0) : vec2(0.0, 1.0);
  vec4 x12 = x0.xyxy + C.xxzz;
  x12.xy -= i1;
  i = mod289(i);
  vec3 p = permute(permute(i.y + vec3(0.0, i1.y, 1.0)) + i.x + vec3(0.0, i1.x, 1.0));
  vec3 m = max(0.5 - vec3(dot(x0, x0), dot(x12.xy, x12.xy), dot(x12.zw, x12.zw)), 0.0);
  m = m * m;
  m = m * m;
  vec3 x = 2.0 * fract(p * C.www) - 1.0;
  vec3 h = abs(x) - 0.5;
  vec3 ox = floor(x + 0.5);
  vec3 a0 = x - ox;
  m *= 1.79284291400159 - 0.85373472095314 * (a0 * a0 + h * h);
  vec3 g;
  g.x  = a0.x  * x0.x  + h.x  * x0.y;
  g.yz = a0.yz * x12.xz + h.yz * x12.yw;
  return 130.0 * dot(m, g);
}

float fbm(vec2 p) {
  float value = 0.0;
  float amp = 0.5;
  for (int i = 0; i < 4; i++) {
    value += amp * snoise(p);
    p *= 1.95;
    amp *= 0.5;
  }
  return value;
}

float hash12(vec2 p) {
  vec3 p3 = fract(vec3(p.xyx) * 0.1031);
  p3 += dot(p3, p3.yzx + 33.33);
  return fract((p3.x + p3.y) * p3.z);
}

void main() {
  float aspect = uResolution.x / max(uResolution.y, 1.0);
  vec2 uv = vUv;
  vec2 p = vec2((uv.x - 0.5) * aspect, uv.y - 0.5);

  vec2 mouseDelta = vec2((uv.x - uMouse.x) * aspect, uv.y - uMouse.y);
  float mouseDist = length(mouseDelta);
  float mouseInfluence = exp(-mouseDist * 2.6) * uHover;

  float t = uTime * 0.14;
  vec2 warpInput = p * 1.35 + vec2(t * 0.45, -t * 0.3) + mouseDelta * mouseInfluence * 0.45;
  vec2 q = vec2(
    fbm(warpInput + vec2(0.0, 0.0)),
    fbm(warpInput + vec2(5.2, 1.3))
  );
  vec2 r = vec2(
    fbm(p * 1.5 + 1.45 * q + vec2(1.7, 9.2) + t * 0.35),
    fbm(p * 1.5 + 1.45 * q + vec2(8.3, 2.8) - t * 0.28)
  );
  float field = fbm(p * 1.25 + 1.65 * r);

  float bandAmber = smoothstep(-0.15, 0.65, field + 0.25 * r.x);
  float bandIndigo = smoothstep(0.05, 0.78, -field + 0.35 * q.y);
  float sheen = smoothstep(0.28, 0.88, length(r) * 0.72 + mouseInfluence * 0.48);

  vec3 color;
  if (uIsDark > 0.5) {
    vec3 baseObsidian = vec3(0.067, 0.067, 0.063);
    vec3 deepEspresso = vec3(0.145, 0.098, 0.063);
    vec3 warmAmber = vec3(0.961, 0.620, 0.043);
    vec3 burnCopper = vec3(0.760, 0.290, 0.055);
    vec3 accentIndigo = vec3(0.420, 0.460, 0.940);

    color = mix(baseObsidian, deepEspresso, smoothstep(-0.45, 0.45, q.x));
    color = mix(color, burnCopper, bandAmber * 0.42);
    color += warmAmber * pow(bandAmber, 2.2) * 0.26;
    color += accentIndigo * pow(bandIndigo, 2.0) * 0.20;
    color += warmAmber * sheen * 0.12;
    color += mix(warmAmber, accentIndigo, 0.35) * mouseInfluence * 0.16;

    // Preserve left-column headline contrast smoothly
    float vignette = smoothstep(1.25, 0.25, length(vec2((uv.x - 0.62) * 1.1, uv.y - 0.48)));
    color = mix(baseObsidian, color, 0.38 + 0.62 * vignette);
  } else {
    vec3 baseIvory = vec3(0.980, 0.976, 0.965);
    vec3 warmSand = vec3(0.960, 0.925, 0.865);
    vec3 softAmber = vec3(0.945, 0.690, 0.240);
    vec3 softIndigo = vec3(0.550, 0.590, 0.960);

    color = mix(baseIvory, warmSand, smoothstep(-0.4, 0.5, q.x));
    color = mix(color, softAmber, bandAmber * 0.22);
    color = mix(color, softIndigo, bandIndigo * 0.15);
    color += (softAmber - baseIvory) * mouseInfluence * 0.10;

    float vignette = smoothstep(1.2, 0.25, length(vec2((uv.x - 0.6) * 1.1, uv.y - 0.5)));
    color = mix(baseIvory, color, 0.45 + 0.55 * vignette);
  }

  // Film-grain dithering to eliminate 8-bit color banding
  float dither = (hash12(gl_FragCoord.xy + fract(uTime) * 100.0) - 0.5) * (1.0 / 255.0);
  gl_FragColor = vec4(clamp(color + dither, 0.0, 1.0), 1.0);
}
`;

function compileShader(
  gl: WebGLRenderingContext,
  type: number,
  source: string
): WebGLShader | null {
  const shader = gl.createShader(type);
  if (!shader) return null;
  gl.shaderSource(shader, source);
  gl.compileShader(shader);
  if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
    gl.deleteShader(shader);
    return null;
  }
  return shader;
}

function startAuroraWebGL(
  canvas: HTMLCanvasElement,
  pointerRef: { current: PointerState },
  isDarkRef: { current: boolean },
  reducedMotion: boolean,
  isVisibleRef: { current: boolean }
): (() => void) | null {
  const gl =
    (canvas.getContext("webgl2", {
      alpha: false,
      antialias: false,
      powerPreference: "high-performance",
    }) as WebGLRenderingContext | null) ||
    (canvas.getContext("webgl", {
      alpha: false,
      antialias: false,
      powerPreference: "high-performance",
    }) as WebGLRenderingContext | null);

  if (!gl) return null;

  const vs = compileShader(gl, gl.VERTEX_SHADER, VERTEX_SHADER_SRC);
  const fs = compileShader(gl, gl.FRAGMENT_SHADER, AURORA_FRAGMENT_SHADER_SRC);
  if (!vs || !fs) {
    if (vs) gl.deleteShader(vs);
    if (fs) gl.deleteShader(fs);
    return null;
  }

  const program = gl.createProgram();
  if (!program) {
    gl.deleteShader(vs);
    gl.deleteShader(fs);
    return null;
  }
  gl.attachShader(program, vs);
  gl.attachShader(program, fs);
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
    gl.deleteProgram(program);
    gl.deleteShader(vs);
    gl.deleteShader(fs);
    return null;
  }

  const quadBuffer = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, quadBuffer);
  gl.bufferData(
    gl.ARRAY_BUFFER,
    new Float32Array([-1, -1, 1, -1, -1, 1, -1, 1, 1, -1, 1, 1]),
    gl.STATIC_DRAW
  );

  const aPositionLoc = gl.getAttribLocation(program, "aPosition");
  const uTimeLoc = gl.getUniformLocation(program, "uTime");
  const uResLoc = gl.getUniformLocation(program, "uResolution");
  const uMouseLoc = gl.getUniformLocation(program, "uMouse");
  const uHoverLoc = gl.getUniformLocation(program, "uHover");
  const uIsDarkLoc = gl.getUniformLocation(program, "uIsDark");

  const syncSize = () => {
    const parent = canvas.parentElement;
    if (!parent) return;
    const width = Math.max(1, parent.clientWidth);
    const height = Math.max(1, parent.clientHeight);
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.floor(width * dpr);
    canvas.height = Math.floor(height * dpr);
    canvas.style.width = `${width}px`;
    canvas.style.height = `${height}px`;
    gl.viewport(0, 0, canvas.width, canvas.height);
  };

  syncSize();
  const resizeObserver = new ResizeObserver(syncSize);
  if (canvas.parentElement) {
    resizeObserver.observe(canvas.parentElement);
  }

  let rafId = 0;
  let simTime = 1.4;

  const drawFrame = () => {
    const ptr = pointerRef.current;
    ptr.x += (ptr.targetX - ptr.x) * 0.06;
    ptr.y += (ptr.targetY - ptr.y) * 0.06;
    ptr.hover += (ptr.targetHover - ptr.hover) * 0.05;

    if (isVisibleRef.current) {
      gl.useProgram(program);
      gl.bindBuffer(gl.ARRAY_BUFFER, quadBuffer);
      gl.enableVertexAttribArray(aPositionLoc);
      gl.vertexAttribPointer(aPositionLoc, 2, gl.FLOAT, false, 0, 0);

      gl.uniform1f(uTimeLoc, simTime);
      gl.uniform2f(uResLoc, canvas.width, canvas.height);
      gl.uniform2f(uMouseLoc, ptr.x, 1.0 - ptr.y);
      gl.uniform1f(uHoverLoc, ptr.hover);
      gl.uniform1f(uIsDarkLoc, isDarkRef.current ? 1.0 : 0.0);
      gl.drawArrays(gl.TRIANGLES, 0, 6);
    }

    if (!reducedMotion) {
      simTime += 0.016;
      rafId = window.requestAnimationFrame(drawFrame);
    }
  };

  drawFrame();

  return () => {
    window.cancelAnimationFrame(rafId);
    resizeObserver.disconnect();
    if (quadBuffer) gl.deleteBuffer(quadBuffer);
    gl.deleteProgram(program);
    gl.deleteShader(vs);
    gl.deleteShader(fs);
  };
}

interface OrbitNode3D {
  orbitRadius: number;
  baseTheta: number;
  phi: number;
  speed: number;
  bobAmp: number;
  isHub: boolean;
  accent: "amber" | "indigo" | "emerald";
  sx: number;
  sy: number;
  depth: number;
  scale: number;
}

interface CometPacket {
  from: number;
  to: number;
  t: number;
  speed: number;
  curveSign: number;
  accent: "amber" | "indigo" | "emerald";
}

interface ShockwaveRing {
  nodeIdx: number;
  age: number;
  maxAge: number;
  accent: "amber" | "indigo" | "emerald";
}

interface DataStreak {
  lane: number;
  z: number;
  speed: number;
  len: number;
  accent: "amber" | "indigo" | "emerald";
}

function startCanvas3DEngine(
  canvas: HTMLCanvasElement,
  mode: HeroBgMode,
  pointerRef: { current: PointerState },
  isDarkRef: { current: boolean },
  reducedMotion: boolean,
  isVisibleRef: { current: boolean }
): () => void {
  const ctx = canvas.getContext("2d");
  if (!ctx) return () => {};

  let width = 0;
  let height = 0;
  let rafId = 0;
  let time = 0;

  const syncSize = () => {
    const parent = canvas.parentElement;
    if (!parent) return;
    width = Math.max(1, parent.clientWidth);
    height = Math.max(1, parent.clientHeight);
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.floor(width * dpr);
    canvas.height = Math.floor(height * dpr);
    canvas.style.width = `${width}px`;
    canvas.style.height = `${height}px`;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  };

  syncSize();
  const resizeObserver = new ResizeObserver(syncSize);
  if (canvas.parentElement) {
    resizeObserver.observe(canvas.parentElement);
  }

  const accents: Array<"amber" | "indigo" | "emerald"> = ["amber", "indigo", "emerald"];

  // Seeded state for 3D Cluster Arcs
  const orbitNodes: OrbitNode3D[] = Array.from({ length: 28 }, (_, i) => {
    const isHub = i < 4;
    return {
      orbitRadius: isHub ? 110 + i * 38 : 150 + ((i * 53) % 210),
      baseTheta: (i * 2.39996) % (Math.PI * 2),
      phi: (((i * 37) % 100) / 100 - 0.5) * 1.15,
      speed: (isHub ? 0.14 : 0.08 + ((i % 5) * 0.025)) * (i % 2 === 0 ? 1 : -1),
      bobAmp: 12 + (i % 4) * 7,
      isHub,
      accent: accents[i % 3],
      sx: 0,
      sy: 0,
      depth: 0,
      scale: 1,
    };
  });

  const comets: CometPacket[] = Array.from({ length: 14 }, (_, i) => ({
    from: i % 4,
    to: 4 + ((i * 5) % (orbitNodes.length - 4)),
    t: (i * 0.09) % 1,
    speed: 0.0085 + (i % 4) * 0.0022,
    curveSign: i % 2 === 0 ? 1 : -1,
    accent: accents[i % 3],
  }));

  const shockwaves: ShockwaveRing[] = [];

  // Seeded state for Horizon Grid data streaks
  const streaks: DataStreak[] = Array.from({ length: 16 }, (_, i) => ({
    lane: ((i % 9) - 4) * 1.4,
    z: 0.1 + ((i * 0.19) % 1.8),
    speed: 0.011 + (i % 4) * 0.0035,
    len: 0.14 + (i % 3) * 0.06,
    accent: accents[i % 3],
  }));

  const getPalette = () =>
    isDarkRef.current
      ? {
          bg: "#111110",
          amber: "245, 158, 11",
          indigo: "129, 140, 248",
          emerald: "16, 185, 129",
          gridLine: "244, 244, 240",
        }
      : {
          bg: "#FAF9F6",
          amber: "217, 119, 6",
          indigo: "79, 70, 229",
          emerald: "5, 150, 105",
          gridLine: "24, 24, 27",
        };

  const drawAuroraFallback = () => {
    const pal = getPalette();
    ctx.fillStyle = pal.bg;
    ctx.fillRect(0, 0, width, height);
    const orbs = [
      { x: 0.68 + Math.sin(time * 0.4) * 0.08, y: 0.42 + Math.cos(time * 0.35) * 0.08, r: 0.46, rgb: pal.amber, a: 0.22 },
      { x: 0.35 + Math.cos(time * 0.3) * 0.08, y: 0.62 + Math.sin(time * 0.45) * 0.08, r: 0.42, rgb: pal.indigo, a: 0.18 },
    ];
    for (const orb of orbs) {
      const gx = orb.x * width;
      const gy = orb.y * height;
      const rad = Math.max(width, height) * orb.r;
      const g = ctx.createRadialGradient(gx, gy, 0, gx, gy, rad);
      g.addColorStop(0, `rgba(${orb.rgb}, ${orb.a})`);
      g.addColorStop(1, `rgba(${orb.rgb}, 0)`);
      ctx.fillStyle = g;
      ctx.fillRect(0, 0, width, height);
    }
  };

  const drawTerrain3D = (ptr: PointerState) => {
    const pal = getPalette();
    const dark = isDarkRef.current;
    ctx.fillStyle = pal.bg;
    ctx.fillRect(0, 0, width, height);

    const cols = 48;
    const rows = 30;
    const fov = 420;
    const camDist = 470;
    const centerX = width * 0.54 + (ptr.x - 0.5) * 45 * ptr.hover;
    const horizonY = height * 0.48 + (ptr.y - 0.5) * 24 * ptr.hover;
    const mouseWorldX = (ptr.x - 0.52) * 760;
    const mouseWorldZ = (1 - ptr.y) * 520 + 60;

    // Subtle atmospheric horizon glow
    const skyGlow = ctx.createRadialGradient(
      width * 0.62,
      height * 0.36,
      20,
      width * 0.62,
      height * 0.36,
      Math.max(width, height) * 0.65
    );
    skyGlow.addColorStop(0, `rgba(${pal.amber}, ${dark ? 0.15 : 0.11})`);
    skyGlow.addColorStop(0.5, `rgba(${pal.indigo}, ${dark ? 0.08 : 0.06})`);
    skyGlow.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = skyGlow;
    ctx.fillRect(0, 0, width, height);

    // Draw back-to-front (rows descending in z)
    for (let r = rows - 1; r >= 0; r--) {
      const zNorm = r / (rows - 1); // 0 = near, 1 = far
      const wz = 55 + zNorm * 620;
      const zFade = Math.pow(1 - zNorm, 1.3);

      for (let c = 0; c < cols; c++) {
        const xNorm = c / (cols - 1) - 0.5;
        const wx = xNorm * 1080;

        const w1 = Math.sin(c * 0.24 - time * 1.35 + r * 0.16) * 28;
        const w2 = Math.cos(r * 0.28 + time * 0.95 - c * 0.12) * 22;
        const w3 = Math.sin((c + r) * 0.14 + time * 0.65) * 14;

        let ripple = 0;
        if (ptr.hover > 0.02) {
          const dist = Math.hypot(wx - mouseWorldX, wz - mouseWorldZ);
          ripple = Math.sin(dist * 0.045 - time * 5.0) * Math.exp(-dist * 0.0065) * 42 * ptr.hover;
        }

        const wy = 115 - (w1 + w2 + w3 + ripple);
        const perspective = fov / (wz + camDist * 0.35);
        const sx = centerX + wx * perspective;
        const sy = horizonY + wy * perspective;

        if (sx < -20 || sx > width + 20 || sy < -20 || sy > height + 20) continue;

        const heightNorm = Math.max(0, Math.min(1, (64 - (w1 + w2 + w3 + ripple)) / 128));
        const rgb =
          heightNorm < 0.35
            ? pal.amber
            : heightNorm > 0.72
              ? pal.indigo
              : (c + r) % 9 === 0
                ? pal.emerald
                : pal.amber;

        const radius = Math.max(0.85, (1.35 + (1 - heightNorm) * 1.9) * perspective * 1.35);
        const alpha = Math.min(0.92, (0.16 + (1 - heightNorm) * 0.68) * zFade);

        ctx.fillStyle = `rgba(${rgb}, ${alpha.toFixed(3)})`;
        ctx.beginPath();
        ctx.arc(sx, sy, radius, 0, Math.PI * 2);
        ctx.fill();

        if (radius > 2.3 && alpha > 0.32) {
          ctx.fillStyle = `rgba(${rgb}, ${(alpha * 0.22).toFixed(3)})`;
          ctx.beginPath();
          ctx.arc(sx, sy, radius * 2.5, 0, Math.PI * 2);
          ctx.fill();
        }
      }
    }
  };

  const drawCluster3D = (ptr: PointerState) => {
    const pal = getPalette();
    const dark = isDarkRef.current;
    ctx.fillStyle = pal.bg;
    ctx.fillRect(0, 0, width, height);

    const cx = width * 0.58;
    const cy = height * 0.5;
    const fov = 560;

    // Gentle autonomous camera sway layered with mouse parallax
    const yawOffset = Math.sin(time * 0.22) * 0.14 + (ptr.x - 0.5) * 0.42 * ptr.hover;
    const pitchOffset = Math.cos(time * 0.18) * 0.08 + (ptr.y - 0.5) * 0.28 * ptr.hover;
    const cosY = Math.cos(yawOffset);
    const sinY = Math.sin(yawOffset);
    const cosP = Math.cos(pitchOffset);
    const sinP = Math.sin(pitchOffset);

    // Subtle backdrop glow behind orbital cluster
    const halo = ctx.createRadialGradient(cx, cy, 10, cx, cy, Math.max(width, height) * 0.52);
    halo.addColorStop(0, `rgba(${pal.amber}, ${dark ? 0.12 : 0.09})`);
    halo.addColorStop(0.5, `rgba(${pal.indigo}, ${dark ? 0.07 : 0.05})`);
    halo.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = halo;
    ctx.fillRect(0, 0, width, height);

    const worldScale = Math.min(1.25, Math.max(0.75, width / 1000));

    // Project 3D orbital nodes
    for (let i = 0; i < orbitNodes.length; i++) {
      const n = orbitNodes[i];
      const theta = n.baseTheta + time * n.speed;
      const rXZ = n.orbitRadius * Math.cos(n.phi) * worldScale;
      const x0 = Math.cos(theta) * rXZ;
      const z0 = Math.sin(theta) * rXZ;
      const y0 = Math.sin(n.phi) * n.orbitRadius * worldScale * 0.55 + Math.sin(time * 0.9 + i) * n.bobAmp;

      // Rotate by camera yaw/pitch
      const x1 = x0 * cosY - z0 * sinY;
      const z1 = x0 * sinY + z0 * cosY;
      const y2 = y0 * cosP - z1 * sinP;
      const z2 = y0 * sinP + z1 * cosP + 380;

      const scale = fov / Math.max(120, z2);
      n.sx = cx + x1 * scale;
      n.sy = cy + y2 * scale;
      n.depth = z2;
      n.scale = scale;
    }

    // Draw soft curved connections between neighboring 3D nodes
    const maxLinkDist = 175 * worldScale;
    for (let i = 0; i < orbitNodes.length; i++) {
      for (let j = i + 1; j < orbitNodes.length; j++) {
        const a = orbitNodes[i];
        const b = orbitNodes[j];
        const dist = Math.hypot(a.sx - b.sx, a.sy - b.sy);
        if (dist < maxLinkDist) {
          const avgScale = (a.scale + b.scale) * 0.5;
          const alpha = (1 - dist / maxLinkDist) * Math.min(1, avgScale * 0.5) * (dark ? 0.24 : 0.18);
          ctx.strokeStyle = `rgba(${pal.gridLine}, ${alpha.toFixed(3)})`;
          ctx.lineWidth = 1;
          ctx.beginPath();
          ctx.moveTo(a.sx, a.sy);
          const midX = (a.sx + b.sx) * 0.5;
          const midY = (a.sy + b.sy) * 0.5 - dist * 0.14;
          ctx.quadraticCurveTo(midX, midY, b.sx, b.sy);
          ctx.stroke();
        }
      }
    }

    // Update & render glowing Bezier comet packets + impact ripples
    for (const pkt of comets) {
      if (!reducedMotion) {
        pkt.t += pkt.speed;
        if (pkt.t >= 1) {
          shockwaves.push({
            nodeIdx: pkt.to,
            age: 0,
            maxAge: 28,
            accent: pkt.accent,
          });
          pkt.t = 0;
          pkt.from = pkt.to;
          pkt.to = Math.floor(((pkt.to * 7 + Math.floor(time * 13) + 3) % orbitNodes.length));
          if (pkt.to === pkt.from) pkt.to = (pkt.from + 5) % orbitNodes.length;
        }
      }

      const a = orbitNodes[pkt.from];
      const b = orbitNodes[pkt.to];
      const dx = b.sx - a.sx;
      const dy = b.sy - a.sy;
      const dist = Math.hypot(dx, dy) || 1;
      const nx = -dy / dist;
      const ny = dx / dist;
      const arcHeight = Math.min(85, dist * 0.26) * pkt.curveSign;
      const ctrlX = (a.sx + b.sx) * 0.5 + nx * arcHeight;
      const ctrlY = (a.sy + b.sy) * 0.5 + ny * arcHeight;
      const rgb = pal[pkt.accent];

      // Subtle highlighted active Bezier arc
      ctx.strokeStyle = `rgba(${rgb}, ${dark ? 0.28 : 0.22})`;
      ctx.lineWidth = 1.25;
      ctx.beginPath();
      ctx.moveTo(a.sx, a.sy);
      ctx.quadraticCurveTo(ctrlX, ctrlY, b.sx, b.sy);
      ctx.stroke();

      // Multi-step fading comet trail
      for (let step = 5; step >= 0; step--) {
        const u = Math.max(0, pkt.t - step * 0.022);
        const inv = 1 - u;
        const px = inv * inv * a.sx + 2 * inv * u * ctrlX + u * u * b.sx;
        const py = inv * inv * a.sy + 2 * inv * u * ctrlY + u * u * b.sy;
        const trailFade = (1 - step / 6) * (dark ? 0.92 : 0.82);
        const rad = (2.8 - step * 0.35) * ((a.scale + b.scale) * 0.45);
        ctx.fillStyle = `rgba(${rgb}, ${trailFade.toFixed(3)})`;
        ctx.beginPath();
        ctx.arc(px, py, Math.max(0.8, rad), 0, Math.PI * 2);
        ctx.fill();

        if (step === 0) {
          ctx.fillStyle = `rgba(${rgb}, ${dark ? 0.24 : 0.18})`;
          ctx.beginPath();
          ctx.arc(px, py, Math.max(5, rad * 3.1), 0, Math.PI * 2);
          ctx.fill();
        }
      }
    }

    // Impact shockwave rings
    for (let i = shockwaves.length - 1; i >= 0; i--) {
      const sw = shockwaves[i];
      if (!reducedMotion) sw.age += 1;
      if (sw.age >= sw.maxAge) {
        shockwaves.splice(i, 1);
        continue;
      }
      const n = orbitNodes[sw.nodeIdx];
      const prog = sw.age / sw.maxAge;
      const rad = (6 + prog * 22) * n.scale;
      const alpha = (1 - prog) * (dark ? 0.65 : 0.5);
      ctx.strokeStyle = `rgba(${pal[sw.accent]}, ${alpha.toFixed(3)})`;
      ctx.lineWidth = 1.4;
      ctx.beginPath();
      ctx.arc(n.sx, n.sy, rad, 0, Math.PI * 2);
      ctx.stroke();
    }

    // Depth-sorted 3D nodes
    const sorted = [...orbitNodes].sort((u, v) => v.depth - u.depth);
    for (const n of sorted) {
      const rgb = pal[n.accent];
      const depthAlpha = Math.max(0.25, Math.min(0.95, n.scale * 0.72));
      const baseR = (n.isHub ? 4.4 : 2.3) * n.scale;

      ctx.fillStyle = `rgba(${rgb}, ${(depthAlpha * 0.22).toFixed(3)})`;
      ctx.beginPath();
      ctx.arc(n.sx, n.sy, baseR * (n.isHub ? 3.2 : 2.4), 0, Math.PI * 2);
      ctx.fill();

      ctx.fillStyle = `rgba(${rgb}, ${depthAlpha.toFixed(3)})`;
      ctx.beginPath();
      ctx.arc(n.sx, n.sy, Math.max(1.2, baseR), 0, Math.PI * 2);
      ctx.fill();
    }
  };

  const drawHorizonGrid = (ptr: PointerState) => {
    const pal = getPalette();
    const dark = isDarkRef.current;
    ctx.fillStyle = pal.bg;
    ctx.fillRect(0, 0, width, height);

    const vanishX = width * 0.58 + (ptr.x - 0.5) * 90 * ptr.hover;
    const horizonY = height * 0.36 + (ptr.y - 0.5) * 30 * ptr.hover;
    const floorDepth = height - horizonY;

    // Breathing volumetric radial spotlight behind Topology card
    const spotX = width * 0.72 + (ptr.x - 0.5) * 65 * ptr.hover;
    const spotY = height * 0.38 + (ptr.y - 0.5) * 45 * ptr.hover;
    const pulseR = Math.max(width, height) * (0.48 + Math.sin(time * 0.8) * 0.03);

    const spot = ctx.createRadialGradient(spotX, spotY, 15, spotX, spotY, pulseR);
    spot.addColorStop(0, `rgba(${pal.amber}, ${dark ? 0.22 : 0.16})`);
    spot.addColorStop(0.45, `rgba(${pal.indigo}, ${dark ? 0.11 : 0.08})`);
    spot.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = spot;
    ctx.fillRect(0, 0, width, height);

    // Horizon mist line
    const horizonLine = ctx.createLinearGradient(0, horizonY, width, horizonY);
    horizonLine.addColorStop(0, `rgba(${pal.amber}, 0)`);
    horizonLine.addColorStop(0.55, `rgba(${pal.amber}, ${dark ? 0.35 : 0.26})`);
    horizonLine.addColorStop(1, `rgba(${pal.indigo}, 0)`);
    ctx.strokeStyle = horizonLine;
    ctx.lineWidth = 1.2;
    ctx.beginPath();
    ctx.moveTo(0, horizonY);
    ctx.lineTo(width, horizonY);
    ctx.stroke();

    // Vanishing-point radiating longitude lines
    const numCols = 18;
    const spread = width * 1.45;
    for (let i = -numCols; i <= numCols; i++) {
      const bottomX = vanishX + (i / numCols) * spread;
      const distRatio = Math.abs(i) / numCols;
      const alpha = (1 - distRatio * 0.65) * (dark ? 0.14 : 0.12);
      const lineGrad = ctx.createLinearGradient(vanishX, horizonY, bottomX, height);
      lineGrad.addColorStop(0, `rgba(${pal.gridLine}, 0)`);
      lineGrad.addColorStop(0.25, `rgba(${pal.gridLine}, ${alpha.toFixed(3)})`);
      lineGrad.addColorStop(1, `rgba(${pal.gridLine}, ${(alpha * 1.4).toFixed(3)})`);
      ctx.strokeStyle = lineGrad;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(vanishX, horizonY);
      ctx.lineTo(bottomX, height);
      ctx.stroke();
    }

    // Scrolling perspective latitude lines
    const numRows = 16;
    const scrollPhase = reducedMotion ? 0 : (time * 0.32) % 1;
    for (let r = 0; r < numRows; r++) {
      const tNorm = (r + scrollPhase) / numRows; // 0 = horizon, 1 = bottom
      const yCurve = Math.pow(tNorm, 2.35);
      const y = horizonY + yCurve * floorDepth;
      const alpha = Math.sin(tNorm * Math.PI * 0.85) * (dark ? 0.22 : 0.16);
      ctx.strokeStyle = `rgba(${pal.gridLine}, ${alpha.toFixed(3)})`;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(0, y);
      ctx.lineTo(width, y);
      ctx.stroke();
    }

    // Z-axis perspective GPU data streaks
    for (const st of streaks) {
      if (!reducedMotion) {
        st.z -= st.speed;
        if (st.z <= 0.04) {
          st.z = 1.65;
        }
      }
      const zHead = Math.min(1.6, st.z);
      const zTail = Math.min(1.65, st.z + st.len);
      const invHead = 1 / Math.max(0.18, zHead);
      const invTail = 1 / Math.max(0.18, zTail);

      const xHead = vanishX + st.lane * 80 * invHead;
      const yHead = horizonY + floorDepth * 0.22 * invHead;
      const xTail = vanishX + st.lane * 80 * invTail;
      const yTail = horizonY + floorDepth * 0.22 * invTail;

      if (yTail > height + 40 || yHead < horizonY) continue;

      const rgb = pal[st.accent];
      const fade = Math.max(0, Math.min(1, 1.3 - st.z * 0.7));
      const g = ctx.createLinearGradient(xTail, yTail, xHead, yHead);
      g.addColorStop(0, `rgba(${rgb}, 0)`);
      g.addColorStop(1, `rgba(${rgb}, ${(fade * (dark ? 0.85 : 0.7)).toFixed(3)})`);

      ctx.strokeStyle = g;
      ctx.lineWidth = Math.max(1.2, invHead * 1.1);
      ctx.beginPath();
      ctx.moveTo(xTail, yTail);
      ctx.lineTo(xHead, yHead);
      ctx.stroke();
    }
  };

  const renderLoop = () => {
    const ptr = pointerRef.current;
    ptr.x += (ptr.targetX - ptr.x) * 0.07;
    ptr.y += (ptr.targetY - ptr.y) * 0.07;
    ptr.hover += (ptr.targetHover - ptr.hover) * 0.06;

    if (isVisibleRef.current) {
      if (mode === "aurora") drawAuroraFallback();
      else if (mode === "terrain") drawTerrain3D(ptr);
      else if (mode === "cluster") drawCluster3D(ptr);
      else drawHorizonGrid(ptr);
    }

    if (!reducedMotion) {
      time += 0.016;
      rafId = window.requestAnimationFrame(renderLoop);
    }
  };

  renderLoop();

  return () => {
    window.cancelAnimationFrame(rafId);
    resizeObserver.disconnect();
  };
}

export function HeroBackground({ mode }: { mode?: HeroBgMode }) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const selectedModeRef = useRef<HeroBgMode | null>(null);
  const isClient = useIsClient();
  const { resolvedTheme } = useTheme();
  const isDark = isClient ? resolvedTheme !== "light" : true;
  const isDarkRef = useRef(isDark);
  const isVisibleRef = useRef(true);
  const pointerRef = useRef<PointerState>({
    targetX: 0.62,
    targetY: 0.48,
    targetHover: 0,
    x: 0.62,
    y: 0.48,
    hover: 0,
  });

  const reducedMotion = useSyncExternalStore(
    subscribeReducedMotion,
    getReducedMotionSnapshot,
    () => false
  );

  useEffect(() => {
    isDarkRef.current = isDark;
  }, [isDark]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    // Select once per mount inside useEffect so SSR stays deterministic and React StrictMode keeps context consistency
    if (!selectedModeRef.current) {
      selectedModeRef.current =
        HERO_BG_OPTIONS[Math.floor(Math.random() * HERO_BG_OPTIONS.length)].id;
    }
    const activeMode = mode ?? selectedModeRef.current;

    // Attach listeners to the Hero <section> (grandparent) because the background wrapper is pointer-events-none
    const container = canvas.parentElement?.parentElement ?? canvas.parentElement;

    let intersectionObserver: IntersectionObserver | null = null;
    if (container && typeof IntersectionObserver !== "undefined") {
      intersectionObserver = new IntersectionObserver(
        ([entry]) => {
          isVisibleRef.current = entry ? entry.isIntersecting : true;
        },
        { threshold: 0 }
      );
      intersectionObserver.observe(container);
    }

    const handlePointerMove = (evt: PointerEvent) => {
      if (!container) return;
      const rect = container.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) return;
      pointerRef.current.targetX = (evt.clientX - rect.left) / rect.width;
      pointerRef.current.targetY = (evt.clientY - rect.top) / rect.height;
      pointerRef.current.targetHover = 1;
    };

    const handlePointerLeave = () => {
      pointerRef.current.targetHover = 0;
    };

    if (container) {
      container.addEventListener("pointermove", handlePointerMove, { passive: true });
      container.addEventListener("pointerleave", handlePointerLeave, { passive: true });
    }

    let cleanupRenderer: (() => void) | null = null;
    if (activeMode === "aurora") {
      cleanupRenderer = startAuroraWebGL(
        canvas,
        pointerRef,
        isDarkRef,
        reducedMotion,
        isVisibleRef
      );
    }
    if (!cleanupRenderer) {
      cleanupRenderer = startCanvas3DEngine(
        canvas,
        activeMode,
        pointerRef,
        isDarkRef,
        reducedMotion,
        isVisibleRef
      );
    }

    return () => {
      cleanupRenderer?.();
      intersectionObserver?.disconnect();
      if (container) {
        container.removeEventListener("pointermove", handlePointerMove);
        container.removeEventListener("pointerleave", handlePointerLeave);
      }
    };
  }, [mode, reducedMotion]);

  return (
    <div className="absolute inset-0 overflow-hidden pointer-events-none select-none z-0">
      <canvas ref={canvasRef} className="block w-full h-full" />
      {/* Balanced readability mask preserving crisp foreground headline contrast */}
      <div
        className="absolute inset-0 pointer-events-none"
        style={{
          background: isDark
            ? "linear-gradient(90deg, rgba(17,17,16,0.72) 0%, rgba(17,17,16,0.34) 48%, rgba(17,17,16,0.22) 100%)"
            : "linear-gradient(90deg, rgba(250,249,246,0.78) 0%, rgba(250,249,246,0.38) 48%, rgba(250,249,246,0.24) 100%)",
        }}
      />
    </div>
  );
}
