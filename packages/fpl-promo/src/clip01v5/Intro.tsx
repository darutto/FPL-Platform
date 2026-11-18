/**
 * Clip 01 v5 — intro prototype (4 s). The logo's coral ring IS the coral ring of N. Jackson's
 * token on the squad pitch, so the logo morphs into the token and the camera pulls back out
 * of the real Squad capture, which turns out to be the screen of a phone tilted in 3D.
 *
 * Technique (see docs/marketing/07-motion-polish-playbook.md): one shape transforms into the
 * next (no cut), dead-centre anchor, one light source (brand glow), something always moving.
 * Only the phone frame is drawn; the screen is the real capture.
 */
import { AbsoluteFill, Easing, Img, interpolate, interpolateColors, staticFile, useCurrentFrame } from 'remotion';
import { ease, easeInOut, kf, p } from '../anim';
import { C, CX, CY, F } from '../theme';
import { axisAngle, Ball3D, IDENT, M3, mul } from './ball3d';

export const INTRO_FRAMES = 174;

const SCREEN = { w: 1170, h: 2532, radius: 120 };
// N. Jackson's token in 01-squad.png (capture px): centre, outer radius, ring width.
const TOKEN = { x: 278.5, y: 1100.5, r: 47.5, ring: 6, fill: '#313823', ringColor: '#ac563b' };
// The logo is drawn 460 px wide; its ring's outer radius is then 230 px.
const LOGO = { size: 460, r: 230, ring: 13.6, fill: '#1f4b59' };
const S0 = LOGO.r / TOKEN.r; // plane scale at which the token covers the logo exactly
const BEZEL = 34;

// Timeline (frames @30fps). Entry: a football laps the ring clockwise leaving a comet trail, flies
// at the camera, drops back into the centre and bounces; the impact grows the lion logo.
const T = { draw: 4, drawEnd: 30, fly: 30, flyEnd: 44, land: 52, grow: 52, growEnd: 70,
  morph: 80, morphEnd: 106, reveal: 100, revealEnd: 132, pull: 104, pullEnd: 146 };
const RR = LOGO.r - LOGO.ring / 2; // ring centre-line during the entry
const BALL = 66; // px


// Comet trail along the ring: thick and bright at the ball, thinning to a fine line behind it.
const TAIL = (130 * Math.PI) / 180;
const CometArc: React.FC<{ c: number; r: number; head: number; w: number; thin: number; color: string }> = ({ c, r, head, w, thin, color }) => {
  const a0 = -Math.PI / 2;
  const N = 72;
  const segs = [];
  for (let i = 0; i < N; i++) {
    const s0 = a0 + ((head - a0) * i) / N;
    const s1 = a0 + ((head - a0) * (i + 1)) / N;
    const d = head - (s0 + s1) / 2; // distance behind the ball
    const k = d < TAIL ? 1 - d / TAIL : 0; // 1 at the ball, 0 at the tail's end
    const sw = w * (thin + (1.7 - thin) * k * k);
    segs.push(
      <path key={i} d={`M ${c + r * Math.cos(s0)} ${c + r * Math.sin(s0)} A ${r} ${r} 0 0 1 ${c + r * Math.cos(s1)} ${c + r * Math.sin(s1)}`}
        fill="none" stroke={interpolateColors(k * k, [0, 1], [color, '#ffd0c2'])} strokeWidth={sw} strokeLinecap="round" opacity={0.55 + 0.45 * Math.max(k, 0.4)} />,
    );
  }
  return <>{segs}</>;
};

// The lap accelerates into the spiral (ease-in), so the ball never stops at 12 o'clock.
const LAP_EASE = Easing.in(Easing.sin);
const lapAt = (fr: number) => p(fr, T.draw, T.drawEnd - T.draw, LAP_EASE);
// Angular speed at the end of the lap = π/2 · 2π / lap frames; the spiral starts at that speed.
const SWEEP = ((Math.PI / 2) * 2 * Math.PI * (T.flyEnd - T.fly)) / (2 * (T.drawEnd - T.draw));

type BallState = { x: number; y: number; sc: number; sx: number; sy: number; h: number; on: number };
function ballAt(fr: number): BallState {
  const c = LOGO.r;
  if (fr < T.drawEnd) { // the lap, clockwise from 12 o'clock
    const a = -Math.PI / 2 + lapAt(fr) * 2 * Math.PI;
    return { x: c + RR * Math.cos(a), y: c + RR * Math.sin(a), sc: 1, sx: 1, sy: 1, h: 0, on: fr >= T.draw ? 1 : 0 };
  }
  if (fr < T.flyEnd) { // keeps going round, spiralling inwards and up towards the camera
    const u = (fr - T.fly) / (T.flyEnd - T.fly);
    const a = -Math.PI / 2 + SWEEP * (1 - (1 - u) * (1 - u));
    const rad = RR * (1 - 0.68 * easeInOut(u));
    const sc = 1 + 4.4 * Math.pow(u, 1.8);
    return { x: c + rad * Math.cos(a), y: c + rad * Math.sin(a), sc, sx: 1, sy: 1, h: (sc - 1) / 4.4, on: 1 };
  }
  const top = ballAt(T.flyEnd - 0.001);
  if (fr < T.land) { // falls back into the centre, accelerating
    const t = Easing.in(Easing.quad)((fr - T.flyEnd) / (T.land - T.flyEnd));
    const sc = interpolate(t, [0, 1], [top.sc, 0.8]);
    return { x: interpolate(t, [0, 1], [top.x, c]), y: interpolate(t, [0, 1], [top.y, c]), sc, sx: 1, sy: 1, h: (sc - 0.8) / 4.6, on: 1 };
  }
  const b = fr - T.land; // bounce, squash on impact, then sink into the logo
  const hop = b < 9 ? Math.sin((Math.PI * b) / 9) : 0;
  const sq = Math.exp(-(b * b) / 3);
  return { x: c, y: c - 34 * hop, sc: (0.8 + 0.16 * hop) * (1 - p(fr, T.land + 8, 6)),
    sx: 1 + 0.28 * sq, sy: 1 - 0.24 * sq, h: 0.1 * hop, on: 1 - p(fr, T.land + 10, 4) };
}

// Orientation: integrate rolling (axis ẑ×v, angle |v|/r) along the real path, in quarter frames.
const ORIENT: M3[] = (() => {
  const out: M3[] = [];
  let R = IDENT;
  let axis: [number, number, number] = [0, 0, 1];
  for (let i = 0; i <= (INTRO_FRAMES + 4) * 4; i++) {
    out.push(R);
    const t = T.draw + i / 4;
    const a = ballAt(t), b = ballAt(t + 0.25);
    const vx = b.x - a.x, vy = -(b.y - a.y); // view space, y up
    const dist = Math.hypot(vx, vy);
    if (dist > 1e-4) axis = [-vy, vx, 0];
    const rPx = (BALL * Math.max(0.3, a.sc)) / 2;
    const airSpin = t >= T.drawEnd ? 0.09 : 0; // keeps turning in the air
    R = mul(axisAngle(axis, dist / rPx + airSpin), R);
  }
  return out;
})();
const orientAt = (fr: number) => ORIENT[Math.max(0, Math.min(ORIENT.length - 1, Math.round((fr - T.draw) * 4)))];

export const Clip01v5Intro: React.FC = () => {
  const f = useCurrentFrame();

  // --- logo → token (screen-space, at the frame centre) ---
  const m = p(f, T.morph, T.morphEnd - T.morph, easeInOut);
  const breathe = 1 + 0.015 * Math.sin(((f - T.growEnd) / 30) * Math.PI);
  // entry: ring draws clockwise from 12 o'clock with a glowing tip, then the logo grows
  const draw = lapAt(f);
  const grow = p(f, T.grow, T.growEnd - T.grow, ease);
  const entryScale = (0.78 + 0.22 * grow) * (f > T.growEnd ? breathe : 1);
  const flare = p(f, T.drawEnd - 2, 6) * (1 - p(f, T.drawEnd + 4, 16));
  const THIN = 0.35; // trail width far behind the ball, as a share of the final ring
  const settle = p(f, T.drawEnd, 10, ease); // fine trail → full ring once the lap closes
  const overlayOn = 1 - p(f, T.morphEnd, 6);

  // --- camera on the 3D plane: starts zoomed into the token, pulls back and tilts ---
  const pull = p(f, T.pull, T.pullEnd - T.pull, easeInOut);
  const drift = f > T.pullEnd ? (f - T.pullEnd) / 30 : 0;
  const s = interpolate(pull, [0, 1], [S0, 0.66]);
  const fx = interpolate(pull, [0, 1], [TOKEN.x, SCREEN.w / 2]);
  const fy = interpolate(pull, [0, 1], [TOKEN.y, SCREEN.h / 2]);
  const rotY = interpolate(pull, [0, 1], [0, -24]) + 3 * Math.sin(drift * 1.3);
  const rotX = interpolate(pull, [0, 1], [0, 14]) + 1.5 * Math.sin(drift * 0.9);
  const rotZ = interpolate(pull, [0, 1], [0, 4]);
  const lift = interpolate(pull, [0, 1], [0, -40]) + 8 * Math.sin(drift * 1.6);

  // The pitch grows out of the token: circular reveal centred on it.
  const reveal = p(f, T.reveal, T.revealEnd - T.reveal, ease);
  const revealR = TOKEN.r + 0.5 + reveal * 2900;
  const bezelOn = p(f, T.pull + 10, 24);

  // --- light: one glow behind everything, a ring halo appears behind the phone ---
  const halo = p(f, T.pull + 16, 30);
  const glowColor = interpolateColors(m, [0, 1], [C.gold, C.turquoise]);

  return (
    <AbsoluteFill style={{ backgroundColor: C.bg, overflow: 'hidden' }}>
      <AbsoluteFill style={{
        background: `radial-gradient(circle at ${CX}px ${CY}px, ${glowColor}38 0%, ${C.teal}22 32%, transparent 62%)` }} />
      <div style={{ position: 'absolute', left: CX - 470, top: CY - 470, width: 940, height: 940, borderRadius: '50%',
        border: `3px solid ${C.turquoise}55`, boxShadow: `0 0 90px ${C.turquoise}40, inset 0 0 90px ${C.turquoise}30`,
        opacity: halo * 0.9, transform: `scale(${0.85 + 0.15 * halo + 0.02 * Math.sin(drift * 2)})` }} />

      {/* 3D stage */}
      <AbsoluteFill style={{ perspective: 2600, perspectiveOrigin: `${CX}px ${CY}px` }}>
        <div style={{ position: 'absolute', left: 0, top: 0, width: SCREEN.w, height: SCREEN.h, transformOrigin: '0 0',
          transformStyle: 'preserve-3d', opacity: f >= T.morphEnd - 2 ? 1 : 0,
          transform: `translate(${CX}px, ${CY + lift}px) rotateX(${rotX}deg) rotateY(${rotY}deg) rotateZ(${rotZ}deg) scale(${s}) translate(${-fx}px, ${-fy}px)` }}>
          {/* phone frame (generic, no brand) */}
          <div style={{ position: 'absolute', left: -BEZEL, top: -BEZEL, width: SCREEN.w + 2 * BEZEL, height: SCREEN.h + 2 * BEZEL,
            borderRadius: SCREEN.radius + BEZEL, background: 'linear-gradient(145deg, #2c2b36, #0b0a10 45%, #1d1c26)',
            boxShadow: `0 80px 160px rgba(0,0,0,0.7), 0 0 0 3px #3a3946`, opacity: bezelOn }} />
          {/* the real screen, revealed outward from the token */}
          <div style={{ position: 'absolute', inset: 0, borderRadius: SCREEN.radius, overflow: 'hidden',
            clipPath: `circle(${revealR}px at ${TOKEN.x}px ${TOKEN.y}px)` }}>
            <Img src={staticFile('clip-01/captures/01-squad.png')} style={{ width: SCREEN.w, height: SCREEN.h, display: 'block' }} />
            {/* screen glare */}
            <div style={{ position: 'absolute', inset: 0, opacity: 0.5 * bezelOn,
              background: 'linear-gradient(115deg, rgba(255,255,255,0.10) 0%, rgba(255,255,255,0) 38%)' }} />
          </div>
          {/* dynamic-island style notch */}
          <div style={{ position: 'absolute', left: SCREEN.w / 2 - 110, top: 22, width: 220, height: 64, borderRadius: 40,
            background: '#050508', opacity: bezelOn }} />
        </div>
      </AbsoluteFill>

      {/* logo → token overlay, drawn at the centre until the real token takes over */}
      {overlayOn > 0 && (() => {
        const ringW = interpolate(m, [0, 1], [LOGO.ring, TOKEN.ring * S0]);
        const rr = LOGO.r - ringW / 2; // ring centre-line, so the outer edge stays at LOGO.r
        const inner = LOGO.r - ringW;
        const circ = 2 * Math.PI * rr;
        const ang = -Math.PI / 2 + draw * 2 * Math.PI;
        const ringColor = interpolateColors(m, [0, 1], [C.coral, TOKEN.ringColor]);
        return (
          <div style={{ position: 'absolute', left: CX - LOGO.r, top: CY - LOGO.r, width: 2 * LOGO.r, height: 2 * LOGO.r,
            opacity: overlayOn, transform: `scale(${entryScale})` }}>
            {/* inner disc + lion grow inside the finished ring */}
            <div style={{ position: 'absolute', inset: LOGO.r - inner, borderRadius: '50%',
              background: interpolateColors(m, [0, 1], [LOGO.fill, TOKEN.fill]),
              transform: `scale(${0.04 + 0.96 * grow})`, opacity: Math.min(1, grow * 3), zIndex: 2 }} />
            <Img src={staticFile('assets/logo-bf.svg')} style={{ position: 'absolute', inset: 0, width: '100%', height: '100%',
              clipPath: `circle(${inner}px at ${LOGO.r}px ${LOGO.r}px)`,
              opacity: grow * (1 - p(f, T.morph + 4, 14)), transform: `scale(${(0.3 + 0.7 * grow) * (1 - 0.12 * m)})`, zIndex: 3 }} />
            <div style={{ position: 'absolute', inset: 0, display: 'flex', alignItems: 'center', justifyContent: 'center',
              fontFamily: F.sans, fontWeight: 700, fontSize: 30 * S0, letterSpacing: 2, color: C.coral,
              opacity: p(f, T.morph + 6, 12), transform: `translateY(${(1 - p(f, T.morph + 6, 12)) * 20}px)`, zIndex: 3 }}>N.J</div>
            {/* the ring: a football laps it clockwise from 12 o'clock leaving a comet trail,
                then the trail thickens into the logo's ring */}
            <svg width={2 * LOGO.r} height={2 * LOGO.r} style={{ position: 'absolute', inset: 0, overflow: 'visible',
              filter: `drop-shadow(0 0 ${8 + 26 * flare}px ${C.coral}) drop-shadow(0 0 ${3 + 10 * flare}px ${C.coral})`, zIndex: 4 }}>
              {f < T.drawEnd ? (
                draw > 0 && <CometArc c={LOGO.r} r={rr} head={ang} w={ringW} thin={THIN} color={ringColor} />
              ) : (
                <circle cx={LOGO.r} cy={LOGO.r} r={rr} fill="none" stroke={ringColor}
                  strokeWidth={ringW * interpolate(settle, [0, 1], [THIN, 1])} />
              )}
            </svg>
            {/* soft cast shadow on the "ground"; it drifts, grows and fades as the ball rises */}
            {(() => {
              const b = ballAt(f);
              if (b.on <= 0 || b.sc <= 0.01) return null;
              const sz = BALL * b.sc * (1 + 0.5 * b.h);
              return <div style={{ position: 'absolute', left: b.x - sz / 2 + 10 + 40 * b.h, top: b.y - sz / 2 + 16 + 90 * b.h,
                width: sz, height: sz, borderRadius: '50%', background: 'rgba(0,0,0,0.55)',
                filter: `blur(${6 + 26 * b.h}px)`, opacity: b.on * (1 - 0.75 * b.h) * Math.min(1, b.sc), zIndex: f >= T.land ? 1 : 5 }} />;
            })()}
            {/* comet trail of the spiral (the lap's trail is the ring itself) */}
            {f > T.drawEnd && f < T.flyEnd + 6 && (
              <svg width={2 * LOGO.r} height={2 * LOGO.r} style={{ position: 'absolute', inset: 0, overflow: 'visible',
                filter: `drop-shadow(0 0 10px ${C.coral})`, zIndex: 5 }}>
                {Array.from({ length: 16 }, (_, k) => {
                  const t0 = f - k * 0.45, t1 = f - (k + 1) * 0.45;
                  if (t1 < T.drawEnd - 2 || t0 > T.flyEnd) return null;
                  const a0 = ballAt(t0), a1 = ballAt(t1);
                  const w = BALL * a0.sc * 0.42 * (1 - k / 16);
                  return <line key={k} x1={a0.x} y1={a0.y} x2={a1.x} y2={a1.y} strokeLinecap="round" strokeWidth={w}
                    stroke={interpolateColors(k / 16, [0, 1], ['#ffd0c2', C.coral])} opacity={0.85 * (1 - k / 16) * (1 - p(f, T.flyEnd, 6))} />;
                })}
              </svg>
            )}
            {/* the ball: a lit 3D sphere; two ghosts of earlier sub-frames add motion blur */}
            {[2, 1, 0].map((g) => {
              const t = f - g * 0.5;
              const b = ballAt(t);
              if (b.on <= 0 || b.sc <= 0.01) return null;
              const prev = ballAt(t - 1);
              const speed = Math.hypot(b.x - prev.x, b.y - prev.y) + Math.abs(b.sc - prev.sc) * 60;
              const size = BALL * b.sc;
              return (
                <div key={g} style={{ position: 'absolute', left: b.x - size / 2, top: b.y - size / 2, width: size, height: size,
                  opacity: b.on * (g === 0 ? 1 : 0.3 / g), transform: `scale(${b.sx}, ${b.sy})`, zIndex: f >= T.land ? 1 : 6,
                  filter: `blur(${Math.min(6, speed / 10) * (g === 0 ? 0.5 : 1)}px) drop-shadow(0 0 ${10 + 14 * b.h}px ${C.coral}aa)` }}>
                  <Ball3D size={size} rot={orientAt(t)} />
                </div>
              );
            })}
          </div>
        );
      })()}
    </AbsoluteFill>
  );
};
