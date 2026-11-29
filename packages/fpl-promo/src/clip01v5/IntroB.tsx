/**
 * Clip 01 v5 — logo entry, candidate B. Same football lap and spiral as candidate A
 * (Intro.tsx), but the ball drops onto the edge of a medallion lying face down inside the
 * ring. The hit flips it (two turns, a little spin) and it lands logo-side up, wobbling to
 * rest like a coin; from there the morph into N. Jackson's token is the same as A.
 */
import { AbsoluteFill, Easing, Img, interpolate, interpolateColors, staticFile, useCurrentFrame } from 'remotion';
import { ease, easeInOut, kf, p } from '../anim';
import { C, CX, CY, F } from '../theme';
import { axisAngle, Ball3D, IDENT, M3, mul } from './ball3d';

export const INTRO_FRAMES_B = 192;
const INTRO_FRAMES = INTRO_FRAMES_B;

const SCREEN = { w: 1170, h: 2532, radius: 120 };
// N. Jackson's token in 01-squad.png (capture px): centre, outer radius, ring width.
const TOKEN = { x: 278.5, y: 1100.5, r: 47.5, ring: 6, fill: '#313823', ringColor: '#ac563b' };
// The logo is drawn 460 px wide; its ring's outer radius is then 230 px.
const LOGO = { size: 460, r: 230, ring: 13.6, fill: '#1f4b59' };
const S0 = LOGO.r / TOKEN.r; // plane scale at which the token covers the logo exactly
const BEZEL = 34;

// Timeline (frames @30fps). Entry: a football laps the ring clockwise leaving a comet trail, flies
// at the camera, drops back into the centre and bounces; the impact grows the lion logo.
const T = { draw: 4, drawEnd: 30, fly: 30, flyEnd: 44, coinIn: 34, land: 52, coinEnd: 90, grow: 90, growEnd: 90,
  morph: 98, morphEnd: 124, reveal: 118, revealEnd: 150, pull: 122, pullEnd: 164 };
const HIT = { dx: 92, dy: 104 }; // where the ball strikes the medallion, from its centre (lower right)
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
    return { x: interpolate(t, [0, 1], [top.x, c + HIT.dx]), y: interpolate(t, [0, 1], [top.y, c + HIT.dy]), sc, sx: 1, sy: 1, h: (sc - 0.8) / 4.6, on: 1 };
  }
  const b = fr - T.land; // ricochet off the medallion: away to the lower right, up towards the camera, gone
  const u = Math.min(1, b / 14);
  const sq = Math.exp(-(b * b) / 2);
  return { x: c + HIT.dx + 330 * u, y: c + HIT.dy + 260 * u - 150 * Math.sin(Math.PI * u), sc: 0.8 + 1.6 * u,
    sx: 1 + 0.26 * sq, sy: 1 - 0.22 * sq, h: 0.5 * Math.sin(Math.PI * u), on: 1 - p(fr, T.land + 8, 6) };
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

// The medallion after the hit: angle about a diagonal axis (180 = face down), hop and spin.
function coinAt(fr: number) {
  const k = fr - T.land;
  if (k < 0) return { th: 180, hop: 0, rz: 0, dx: 0 };
  const ph1 = 20, ph2 = 10, ph3 = T.coinEnd - T.land - ph1 - ph2;
  let th: number, hop: number;
  if (k < ph1) { const u = k / ph1; th = 180 + 360 * (1 - Math.pow(1 - u, 1.5)); hop = 4 * u * (1 - u); }
  else if (k < ph1 + ph2) { const u = (k - ph1) / ph2; th = 540 + 180 * (1 - (1 - u) * (1 - u)); hop = 0.22 * 4 * u * (1 - u); }
  else { const u = Math.min(1, (k - ph1 - ph2) / ph3); th = 720 + 9 * Math.exp(-4 * u) * Math.sin(u * 3 * Math.PI); hop = 0; }
  const rz = -26 * Math.sin(Math.PI * Math.min(1, k / (ph1 + ph2))) * (1 - p(fr, T.land + ph1, ph2 + ph3));
  const dx = -46 * Math.sin(Math.PI * Math.min(1, k / (ph1 + ph2)));
  return { th, hop, rz, dx };
}

const COIN_T = 20; // thickness px

// Screen-space offset → offset inside an element rotated by `deg` (CSS, clockwise), so the
// letters keep the scene's light from the upper left whatever their rotation.
const local = (dx: number, dy: number, deg: number): [number, number] => {
  const a = (-deg * Math.PI) / 180;
  return [dx * Math.cos(a) - dy * Math.sin(a), dx * Math.sin(a) + dy * Math.cos(a)];
};
const Embossed: React.FC<{ text: string; size: number; deg: number }> = ({ text, size, deg }) => {
  const sh = (dx: number, dy: number, blur: number, col: string) => {
    const [x, y] = local(dx, dy, deg);
    return `${x.toFixed(2)}px ${y.toFixed(2)}px ${blur}px ${col}`;
  };
  const depth = Array.from({ length: 7 }, (_, i) =>
    sh(0.9 * (i + 1), 1.1 * (i + 1), 0, interpolateColors(i / 6, [0, 1], ['#b4842d', '#5f4012'])));
  const base: React.CSSProperties = { position: 'absolute', inset: 0, display: 'flex', alignItems: 'center', justifyContent: 'center',
    fontFamily: F.display, fontSize: size, letterSpacing: -4, paddingTop: 8, transform: `rotate(${deg}deg)` };
  return (
    <>
      {/* body: extrusion, highlight and drop shadow, painted under the metal fill */}
      <div style={{ ...base, color: '#8a6420',
        textShadow: [sh(-1.6, -1.6, 0, 'rgba(255,246,214,0.85)'), ...depth, sh(11, 15, 16, 'rgba(0,0,0,0.55)')].join(', ') }}>{text}</div>
      {/* face: brushed-gold fill */}
      <div style={{ ...base, color: 'transparent', WebkitBackgroundClip: 'text', backgroundClip: 'text',
        backgroundImage: 'linear-gradient(160deg, #fff2c2 0%, #f2c572 30%, #c8923a 55%, #f6d68f 78%, #d7a54b 100%)' }}>{text}</div>
    </>
  );
};


// Background aura: blurred colour pools that drift, plus the app's FingerprintWaves motif
// (sine-modulated concentric rings, CardOrnaments.tsx) drawn as full rings, blurred and
// faded unevenly so there is no hard edge anywhere.
const Aura: React.FC<{ f: number; on: number }> = ({ f, on }) => {
  if (on <= 0) return null;
  const t = f / 30;
  const pools = [
    { dx: -210, dy: -300, r: 560, col: C.turquoise, a: 0.26, sp: 0.6 },
    { dx: 240, dy: 180, r: 640, col: C.teal, a: 0.5, sp: 0.45 },
    { dx: -80, dy: 420, r: 440, col: C.gold, a: 0.1, sp: 0.8 },
  ];
  const RINGS = 13, BASE = 300, STEP = 38, FREQ = 7, AMP = 12, SEG = 160;
  const rings = Array.from({ length: RINGS }, (_, i) => {
    const r = BASE + i * STEP;
    const phase = (i % 2 ? Math.PI / FREQ : 0) + t * 0.35 * (i % 2 ? 1 : -1);
    let d = '';
    for (let s = 0; s <= SEG; s++) {
      const a = (s / SEG) * 2 * Math.PI;
      const rr = r + Math.sin(a * FREQ + phase) * AMP;
      d += `${s ? 'L' : 'M'} ${(CX + Math.cos(a) * rr).toFixed(1)} ${(CY + Math.sin(a) * rr).toFixed(1)} `;
    }
    return <path key={i} d={d + 'Z'} fill="none" stroke={C.turquoise} strokeWidth={2.6} opacity={Math.max(0.1, 0.42 - i * 0.025)} />;
  });
  const uneven = `conic-gradient(from ${40 + t * 12}deg at ${CX}px ${CY}px, #000 0%, rgba(0,0,0,0.15) 18%, #000 34%, rgba(0,0,0,0.05) 52%, #000 70%, rgba(0,0,0,0.25) 86%, #000 100%)`;
  const fade = `radial-gradient(circle at ${CX}px ${CY}px, transparent 240px, #000 380px, rgba(0,0,0,0.5) 620px, transparent 820px)`;
  return (
    <AbsoluteFill style={{ opacity: on }}>
      {pools.map((q, i) => (
        <div key={i} style={{ position: 'absolute', left: CX + q.dx + 40 * Math.sin(t * q.sp) - q.r, top: CY + q.dy + 30 * Math.cos(t * q.sp * 1.3) - q.r,
          width: 2 * q.r, height: 2 * q.r, borderRadius: '50%', filter: 'blur(70px)',
          background: `radial-gradient(circle, ${q.col}${Math.round(q.a * 255).toString(16).padStart(2, '0')} 0%, transparent 70%)` }} />
      ))}
      <AbsoluteFill style={{ WebkitMaskImage: fade, maskImage: fade }}>
        <AbsoluteFill style={{ WebkitMaskImage: uneven, maskImage: uneven, filter: 'blur(3px)' }}>
          <svg width={1080} height={1920} style={{ position: 'absolute', inset: 0 }}>{rings}</svg>
        </AbsoluteFill>
      </AbsoluteFill>
    </AbsoluteFill>
  );
};

const Medallion: React.FC<{ f: number; inOn: number }> = ({ f, inOn }) => {
  const c = coinAt(f);
  const th = c.th;
  const cosT = Math.cos((th * Math.PI) / 180);
  const tilt = 1 - Math.abs(cosT); // 0 flat, 1 edge-on
  const sheenX = ((((th % 360) + 360) % 360) / 360) * 160 - 50;
  const sheen = (
    <div style={{ position: 'absolute', inset: 0, borderRadius: '50%', pointerEvents: 'none',
      background: `linear-gradient(135deg, rgba(255,255,255,0) ${sheenX}%, rgba(255,255,255,${0.10 + 0.25 * tilt}) ${sheenX + 9}%, rgba(255,255,255,0) ${sheenX + 18}%), radial-gradient(circle at 35% 28%, rgba(255,255,255,0.10), rgba(0,0,0,${0.18 + 0.4 * tilt}) 75%)` }} />
  );
  const face: React.CSSProperties = { position: 'absolute', inset: 0, borderRadius: '50%', backfaceVisibility: 'hidden', overflow: 'hidden' };
  return (
    <>
      {/* shadow on the ground: shrinks and softens with height, narrows as the coin stands on edge */}
      <div style={{ position: 'absolute', left: LOGO.r - 220 + c.dx + 14, top: LOGO.r - 220 * (0.25 + 0.75 * Math.abs(cosT)) + 22,
        width: 440, height: 440 * (0.25 + 0.75 * Math.abs(cosT)), borderRadius: '50%', background: 'rgba(0,0,0,0.6)',
        filter: `blur(${14 + 30 * c.hop}px)`, opacity: inOn * (0.55 - 0.3 * c.hop), transform: `scale(${1 - 0.25 * c.hop})` }} />
      <div style={{ position: 'absolute', inset: 0, perspective: 1500, opacity: inOn }}>
        <div style={{ position: 'absolute', inset: 0, transformStyle: 'preserve-3d',
          transform: `translateX(${c.dx}px) translateY(${-70 * c.hop}px) scale(${(0.92 + 0.08 * inOn) * (1 + 0.32 * c.hop)}) rotateZ(${c.rz}deg) rotateZ(35deg) rotateX(${th}deg) rotateZ(-35deg)` }}>
          {/* rim: stacked discs give the edge its thickness */}
          {Array.from({ length: 28 }, (_, i) => (
            <div key={i} style={{ position: 'absolute', inset: 0, borderRadius: '50%',
              background: interpolateColors(i / 27, [0, 1], ['#7a3423', '#c25a3f']),
              transform: `translateZ(${-COIN_T / 2 + (i * COIN_T) / 27}px)` }} />
          ))}
          {/* front: the logo */}
          <div style={{ ...face, transform: `translateZ(${COIN_T / 2 + 0.5}px)` }}>
            <Img src={staticFile('assets/logo-bf.svg')} style={{ width: '100%', height: '100%', display: 'block' }} />
            {sheen}
          </div>
          {/* back: coral rim, brand teal, an engraved gold line and "BF" embossed in gold */}
          <div style={{ ...face, transform: `rotateX(180deg) translateZ(${COIN_T / 2 + 0.5}px)`,
            background: `radial-gradient(circle at 38% 32%, ${C.teal}, #123a47 72%)`, border: `${LOGO.ring}px solid ${C.coral}`, boxSizing: 'border-box' }}>
            <div style={{ position: 'absolute', inset: 30, borderRadius: '50%', border: `3px solid ${C.gold}66`,
              boxShadow: 'inset 2px 2px 3px rgba(0,0,0,0.35), 1px 1px 0 rgba(255,255,255,0.12)' }} />
            <Embossed text="BF" size={196} deg={-70} />
            {sheen}
          </div>
        </div>
      </div>
    </>
  );
};

export const Clip01v5IntroB: React.FC = () => {
  const f = useCurrentFrame();

  // --- logo → token (screen-space, at the frame centre) ---
  const m = p(f, T.morph, T.morphEnd - T.morph, easeInOut);
  const breathe = 1 + 0.015 * Math.sin(((f - T.growEnd) / 30) * Math.PI);
  // entry: ring draws clockwise from 12 o'clock with a glowing tip, then the logo grows
  const draw = lapAt(f);
  const grow = f >= T.coinEnd ? 1 : 0; // the landed medallion hands over to the flat logo layers
  const entryScale = (0.78 + 0.22 * p(f, T.land, T.coinEnd - T.land, easeInOut)) * (f > T.coinEnd ? breathe : 1);
  const coinOn = p(f, T.coinIn, 12, ease) * (f < T.coinEnd ? 1 : 0);
  // ring glow comes back slowly as the medallion settles, not as a switch after it lands
  // it stays soft (the token in the app has no glow) and is gone by the end of the morph
  const glowK = (f >= T.land ? 0.15 + 0.35 * p(f, T.coinEnd - 8, 26, easeInOut) : 1) * (1 - p(f, T.morph, T.morphEnd - T.morph - 6, easeInOut));
  const flare = p(f, T.drawEnd - 2, 6) * (1 - p(f, T.drawEnd + 4, 16));
  const THIN = 0.35; // trail width far behind the ball, as a share of the final ring
  const settle = p(f, T.drawEnd, 10, ease); // fine trail → full ring once the lap closes
  const overlayOn = 1 - p(f, T.morphEnd, 6);

  // --- camera on the 3D plane: starts zoomed into the token, pulls back and tilts ---
  const pull = p(f, T.pull, T.pullEnd - T.pull, easeInOut);
  const drift = f > T.pullEnd ? (f - T.pullEnd) / 30 : 0;
  const s = interpolate(pull, [0, 1], [S0, 0.6]);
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

  // --- light: one diffuse brand aura behind everything (no hard ring) ---
  const halo = p(f, T.pull + 10, 36);
  const glowColor = interpolateColors(m, [0, 1], [C.gold, C.turquoise]);
  // glass reflection sweeps across the screen as the phone turns
  const glare = 18 + (rotY + 24) * 4 + 6 * Math.sin(drift);

  return (
    <AbsoluteFill style={{ backgroundColor: C.bg, overflow: 'hidden' }}>
      <AbsoluteFill style={{
        background: `radial-gradient(circle at ${CX}px ${CY}px, ${glowColor}38 0%, ${C.teal}22 32%, transparent 62%)` }} />
      <Aura f={f} on={halo} />

      {/* soft contact shadow under the floating phone */}
      <div style={{ position: 'absolute', left: CX - 330, top: CY + 760 - lift * 0.6, width: 660, height: 120, borderRadius: '50%',
        background: 'rgba(0,0,0,0.75)', filter: 'blur(44px)', opacity: bezelOn * 0.7 }} />

      {/* 3D stage */}
      <AbsoluteFill style={{ perspective: 2600, perspectiveOrigin: `${CX}px ${CY}px` }}>
        <div style={{ position: 'absolute', left: 0, top: 0, width: SCREEN.w, height: SCREEN.h, transformOrigin: '0 0',
          transformStyle: 'preserve-3d', opacity: f >= T.morphEnd - 2 ? 1 : 0,
          transform: `translate(${CX}px, ${CY + lift}px) rotateX(${rotX}deg) rotateY(${rotY}deg) rotateZ(${rotZ}deg) scale(${s}) translate(${-fx}px, ${-fy}px)` }}>
          {/* body depth: stacked slabs behind the front give the phone its thickness */}
          {Array.from({ length: 14 }, (_, i) => (
            <div key={i} style={{ position: 'absolute', left: -BEZEL, top: -BEZEL, width: SCREEN.w + 2 * BEZEL, height: SCREEN.h + 2 * BEZEL,
              borderRadius: SCREEN.radius + BEZEL, opacity: bezelOn,
              background: interpolateColors(i / 13, [0, 1], ['#4a4958', '#0e0d14']),
              transform: `translateZ(${-(i + 1) * 3}px)` }} />
          ))}
          {/* front frame (generic, no brand): bevel light top-left, shade bottom-right, turquoise rim from the aura */}
          <div style={{ position: 'absolute', left: -BEZEL, top: -BEZEL, width: SCREEN.w + 2 * BEZEL, height: SCREEN.h + 2 * BEZEL,
            borderRadius: SCREEN.radius + BEZEL, background: 'linear-gradient(145deg, #3a3946, #111017 40%, #0b0a10 65%, #22212c)',
            boxShadow: `inset 5px 5px 8px rgba(255,255,255,0.16), inset -8px -10px 14px rgba(0,0,0,0.7), 0 0 0 2px #4b4a58, 14px 0 46px ${C.turquoise}33`,
            opacity: bezelOn }} />
          {/* camera, in the bezel above the screen so it never covers the app */}
          <div style={{ position: 'absolute', left: SCREEN.w / 2 - 9, top: -BEZEL / 2 - 9, width: 18, height: 18, borderRadius: '50%',
            background: 'radial-gradient(circle at 35% 35%, #3b4a6b, #06060a 60%)', opacity: bezelOn }} />
          {/* the real screen, revealed outward from the token */}
          <div style={{ position: 'absolute', inset: 0, borderRadius: SCREEN.radius, overflow: 'hidden',
            clipPath: `circle(${revealR}px at ${TOKEN.x}px ${TOKEN.y}px)` }}>
            {f >= T.morphEnd - 2 && <Img src={staticFile('clip-01/captures/01-squad.png')} style={{ width: SCREEN.w, height: SCREEN.h, display: 'block' }} />}
            {/* glass: a reflection band that travels with the rotation, and a faint edge falloff */}
            <div style={{ position: 'absolute', inset: 0, opacity: bezelOn,
              background: `linear-gradient(115deg, rgba(255,255,255,0) ${glare - 14}%, rgba(255,255,255,0.13) ${glare}%, rgba(255,255,255,0.03) ${glare + 6}%, rgba(255,255,255,0) ${glare + 20}%)` }} />
            <div style={{ position: 'absolute', inset: 0, opacity: bezelOn, boxShadow: 'inset 0 0 60px rgba(0,0,0,0.45)' }} />
          </div>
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
            {coinOn > 0 && <div style={{ position: 'absolute', inset: 0, zIndex: 3 }}><Medallion f={f} inOn={coinOn} /></div>}
            {/* inner disc + lion (shown once the medallion has landed) */}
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
              filter: `drop-shadow(0 0 ${(8 + 26 * flare) * glowK}px ${C.coral}) drop-shadow(0 0 ${(3 + 10 * flare) * glowK}px ${C.coral})`, zIndex: 4,
              opacity: f >= T.land && f < T.coinEnd ? 0 : 1 }}>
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
                filter: `blur(${6 + 26 * b.h}px)`, opacity: b.on * (1 - 0.75 * b.h) * Math.min(1, b.sc) * (1 - p(f, T.land, 5)), zIndex: 5 }} />;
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
                  opacity: b.on * (g === 0 ? 1 : 0.3 / g), transform: `scale(${b.sx}, ${b.sy})`, zIndex: 6,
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
