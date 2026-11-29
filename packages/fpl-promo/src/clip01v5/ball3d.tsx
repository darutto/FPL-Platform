/**
 * A football rendered as a real lit sphere, per pixel, on a canvas.
 *
 * Panels follow a truncated icosahedron (12 black pentagons, 20 white hexagons): a view ray
 * hits the face whose plane it reaches first, i.e. the face centre c maximising (n·ĉ)/d_c.
 * Seams are where the two best faces are nearly tied. Lighting: key light from the upper
 * left, a coral rim light from the brand glow, Blinn specular, panel pillowing and leather
 * grain. Orientation is a rotation matrix integrated from the ball's real trajectory.
 */
import { useLayoutEffect, useRef } from 'react';

type V3 = [number, number, number];
export type M3 = [number, number, number, number, number, number, number, number, number];

const PHI = (1 + Math.sqrt(5)) / 2;
const norm = (v: V3): V3 => { const l = Math.hypot(v[0], v[1], v[2]); return [v[0] / l, v[1] / l, v[2] / l]; };
const dot = (a: V3, b: V3) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];

// Icosahedron vertices (edge 2) → pentagon centres; its face centroids → hexagon centres.
const ICO: V3[] = [];
for (const s1 of [-1, 1]) for (const s2 of [-1, 1]) {
  ICO.push([0, s1, s2 * PHI], [s1, s2 * PHI, 0], [s2 * PHI, 0, s1]);
}
const PENT = ICO.map(norm);
const HEX: V3[] = [];
for (let i = 0; i < 12; i++) for (let j = i + 1; j < 12; j++) for (let k = j + 1; k < 12; k++) {
  const e = (a: V3, b: V3) => Math.abs(Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]) - 2) < 1e-6;
  if (e(ICO[i], ICO[j]) && e(ICO[j], ICO[k]) && e(ICO[i], ICO[k])) {
    HEX.push(norm([ICO[i][0] + ICO[j][0] + ICO[k][0], ICO[i][1] + ICO[j][1] + ICO[k][1], ICO[i][2] + ICO[j][2] + ICO[k][2]]));
  }
}
// Face-plane distances of the truncated icosahedron (icosahedron edge 2, cut at 1/3).
const D5 = 1.5517;
const D6 = 1.5115;
const FACES: { c: V3; inv: number; pent: boolean }[] = [
  ...PENT.map((c) => ({ c, inv: 1 / D5, pent: true })),
  ...HEX.map((c) => ({ c, inv: 1 / D6, pent: false })),
];

export const IDENT: M3 = [1, 0, 0, 0, 1, 0, 0, 0, 1];
export function mul(a: M3, b: M3): M3 {
  const r = new Array(9).fill(0) as M3;
  for (let i = 0; i < 3; i++) for (let j = 0; j < 3; j++) {
    r[i * 3 + j] = a[i * 3] * b[j] + a[i * 3 + 1] * b[3 + j] + a[i * 3 + 2] * b[6 + j];
  }
  return r;
}
export function axisAngle(axis: V3, ang: number): M3 {
  const [x, y, z] = norm(axis);
  const c = Math.cos(ang), s = Math.sin(ang), t = 1 - c;
  return [t * x * x + c, t * x * y - s * z, t * x * z + s * y,
    t * x * y + s * z, t * y * y + c, t * y * z - s * x,
    t * x * z - s * y, t * y * z + s * x, t * z * z + c];
}

const hash = (x: number, y: number, z: number) => {
  const h = Math.sin(x * 127.1 + y * 311.7 + z * 74.7) * 43758.5453;
  return h - Math.floor(h);
};

const KEY = norm([-0.55, 0.62, 0.62]); // upper-left, in front (view space, y up)
const RIM = norm([0.7, -0.55, -0.1]); // coral bounce from the glow, lower right
const HALF = norm([KEY[0], KEY[1], KEY[2] + 1]);

/** Draws the ball (object→view rotation `rot`) into a size×size canvas. */
export const Ball3D: React.FC<{ size: number; rot: M3; rim?: [number, number, number] }> = ({ size, rot, rim = [255, 106, 77] }) => {
  const ref = useRef<HTMLCanvasElement>(null);
  const px = Math.max(8, Math.round(size));
  useLayoutEffect(() => {
    const cv = ref.current;
    if (!cv) return;
    const ctx = cv.getContext('2d');
    if (!ctx) return;
    const img = ctx.createImageData(px, px);
    const d = img.data;
    const r = px / 2 - 0.5;
    for (let y = 0; y < px; y++) {
      for (let x = 0; x < px; x++) {
        const nx = (x + 0.5 - px / 2) / r;
        const ny = -(y + 0.5 - px / 2) / r;
        const rr = nx * nx + ny * ny;
        if (rr > 1.0 + 2 / r) continue;
        const nz = Math.sqrt(Math.max(0, 1 - rr));
        const n: V3 = [nx, ny, nz];
        // object-space direction: Rᵀ·n
        const o: V3 = [rot[0] * nx + rot[3] * ny + rot[6] * nz, rot[1] * nx + rot[4] * ny + rot[7] * nz, rot[2] * nx + rot[5] * ny + rot[8] * nz];
        let b1 = -1, b2 = -1, pent = false;
        for (const fc of FACES) {
          const v = dot(o, fc.c) * fc.inv;
          if (v > b1) { b2 = b1; b1 = v; pent = fc.pent; } else if (v > b2) b2 = v;
        }
        const gap = b1 - b2; // 0 on a seam
        const seam = Math.min(1, gap / 0.0045);
        const pillow = Math.min(1, gap / 0.04); // panels bulge, darker towards seams
        const grain = 0.97 + 0.06 * hash(Math.round(o[0] * 90), Math.round(o[1] * 90), Math.round(o[2] * 90));
        let alb = pent ? 0.075 : 0.93;
        alb *= grain * (0.86 + 0.14 * pillow);
        alb = alb * seam + 0.12 * (1 - seam);
        const lam = Math.max(0, dot(n, KEY));
        const spec = Math.pow(Math.max(0, dot(n, HALF)), pent ? 60 : 34) * (pent ? 0.55 : 0.42) * (0.6 + 0.4 * pillow);
        const rimL = Math.pow(Math.max(0, dot(n, RIM)), 2) * 0.55;
        const fres = Math.pow(1 - nz, 3) * 0.25;
        const lit = alb * (0.16 + 0.92 * lam);
        const i = (y * px + x) * 4;
        d[i] = Math.min(255, 255 * (lit + spec) + rim[0] * (rimL + fres) * (0.35 + 0.65 * alb));
        d[i + 1] = Math.min(255, 255 * (lit + spec) + rim[1] * (rimL + fres) * (0.35 + 0.65 * alb));
        d[i + 2] = Math.min(255, 255 * (lit + spec * 0.97) + rim[2] * (rimL + fres) * (0.35 + 0.65 * alb));
        d[i + 3] = Math.round(255 * Math.max(0, Math.min(1, (1 - Math.sqrt(rr)) * r + 0.5)));
      }
    }
    ctx.putImageData(img, 0, 0);
  });
  return <canvas ref={ref} width={px} height={px} style={{ width: size, height: size, display: 'block' }} />;
};
