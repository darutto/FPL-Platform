/**
 * Clip 01 v5 — "Toca. Pregunta. Entiende." (24.8 s, 1080×1920, 30 fps), cut to the music.
 *
 * The bed runs at 90 BPM, so a beat is 20 frames and a bar 80. Frame 0 is the track's first
 * downbeat; the soft intro carries the logo entry and the full beat drops at frame 240 on the
 * tap on N. Jackson; the track's final hit lands on the logo's return at frame 640.
 *
 *   0–200   logo entry: football lap + spiral, knocks the BF medallion, it flips to the logo,
 *           the logo becomes N. Jackson's token, the pitch opens out of it, the phone appears
 *   240     DROP — tap on N.J, the camera pushes into the phone; the player card unfolds
 *   320     tap "Asistente →": the chat; 362 the answer arrives
 *   400     the verdict comes out of the phone, sharp in front, the phone blurred behind
 *   480     back in, scroll to Zonas; 506 the zones card comes out, tilted in perspective
 *   600     everything collapses into the token, the token turns back into the logo (loop)
 *   640     final hit: logo; then "Tu asistente técnico · Prueba gratis"
 *
 * Every piece of UI is a real capture of the app; the 3D only moves and frames them.
 */
import { AbsoluteFill, Audio, Easing, Img, interpolate, interpolateColors, Sequence, staticFile, useCurrentFrame } from 'remotion';
import { ease, easeInOut, kf, p } from '../anim';
import { Caption } from '../Caption';
import { C, CX, CY, F } from '../theme';
import { axisAngle, Ball3D, IDENT, M3, mul } from './ball3d';

export const CLIP01V5_FRAMES = 744;
const INTRO_FRAMES = 200;

const SCREEN = { w: 1170, h: 2532, radius: 120 };
// N. Jackson's token in 01-squad.png (capture px): centre, outer radius, ring width.
const TOKEN = { x: 278.5, y: 1100.5, r: 47.5, ring: 6, fill: '#313823', ringColor: '#ac563b' };
// The logo is drawn 460 px wide; its ring's outer radius is then 230 px.
const LOGO = { size: 460, r: 230, ring: 13.6, fill: '#1f4b59' };
const S0 = LOGO.r / TOKEN.r; // plane scale at which the token covers the logo exactly
const BEZEL = 34;

// Timeline (frames @30fps). Entry: a football laps the ring clockwise leaving a comet trail, flies
// at the camera, drops back into the centre and bounces; the impact grows the lion logo.
const T = { draw: 4, drawEnd: 34, fly: 34, flyEnd: 50, coinIn: 38, land: 60, coinEnd: 100, grow: 100, growEnd: 100,
  morph: 112, morphEnd: 140, reveal: 132, revealEnd: 170, pull: 136, pullEnd: 200 };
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


// ------------------------------------------------------------------ sound (files stay local)
const snd = (name: string) => staticFile(`assets/sfx/${name}.mp3`);
const MUSIC5 = { volume: 0.3, duck: 0.55, ramp: 4 };
// Voice lines cut from Leo's take (source frames @30fps), each anchored where its image lands.
const VOICE5: { at: number; from: number; to: number }[] = [
  { at: 8, from: 51, to: 84 },     // ¿Lo alineo esta semana?
  { at: 176, from: 101, to: 124 }, // Conecta tu equipo,
  { at: 236, from: 134, to: 216 }, // toca cualquier jugador y pregúntale a tu asistente.
  { at: 368, from: 229, to: 256 }, // Respuesta clara:
  { at: 404, from: 260, to: 292 }, // sí, alinéalo.
  { at: 500, from: 304, to: 338 }, // Mira dónde dispara él
  { at: 540, from: 343, to: 387 }, // y dónde concede Sunderland.
  { at: 644, from: 404, to: 438 }, // Tu asistente técnico.
  { at: 686, from: 448, to: 479 }, // Pruébalo gratis.
];
const CUES5: { at: number; file: string; volume: number }[] = [
  { at: 34, file: 'whoosh', volume: 0.45 },  // the ball leaves the ring
  { at: 60, file: 'pop', volume: 0.9 },      // it knocks the medallion
  { at: 82, file: 'tap', volume: 0.25 },     // first bounce
  { at: 92, file: 'tap', volume: 0.18 },     // settles
  { at: 100, file: 'sparkle', volume: 0.6 }, // logo side up
  { at: 240, file: 'tap', volume: 0.4 },     // N.J (on the drop)
  { at: 320, file: 'tap', volume: 0.4 },     // Asistente →
  { at: 400, file: 'pop', volume: 0.85 },    // the verdict comes out
  { at: 474, file: 'whoosh', volume: 0.5 },  // scroll to Zonas
  { at: 508, file: 'sparkle', volume: 0.75 },
  { at: 548, file: 'sparkle', volume: 0.75 },
  { at: 598, file: 'whoosh', volume: 0.45 }, // collapse into the token
  { at: 638, file: 'logo', volume: 0.8 },    // final hit
];
const voiceOn5 = (f: number) => Math.max(0, ...VOICE5.map((v) => {
  const end = v.at + v.to - v.from;
  return interpolate(f, [v.at - MUSIC5.ramp, v.at, end, end + MUSIC5.ramp], [0, 1, 1, 0], { extrapolateLeft: 'clamp', extrapolateRight: 'clamp' });
}));
const Soundtrack5: React.FC = () => (
  <>
    <Audio src={snd('music5')} volume={(f) => MUSIC5.volume * (1 - (1 - MUSIC5.duck) * voiceOn5(f))} />
    {VOICE5.map((v, i) => (
      <Sequence key={`v${i}`} from={v.at} layout="none">
        <Audio src={snd('voice')} trimBefore={v.from} trimAfter={v.to} />
      </Sequence>
    ))}
    {CUES5.map((c, i) => (
      <Sequence key={i} from={c.at} layout="none"><Audio src={snd(c.file)} volume={c.volume} /></Sequence>
    ))}
  </>
);

// ------------------------------------------------------------------ the phone after the pull-back
// [frame, scale, focus x, focus y, rotX, rotY, rotZ, lift]
type Pose = [number, number, number, number, number, number, number, number];
const POSE: Pose[] = [
  [200, 0.6, 585, 1266, 14, -24, 4, -40],
  [234, 0.6, 585, 1266, 12, -20, 3, -40],
  [252, 0.95, 420, 1250, 6, -10, 1, 0],   // the drop: push in on N.J
  [312, 1.0, 560, 1440, 5, -7, 0, 0],     // follow the card unfolding
  [338, 0.82, 585, 980, 8, 14, -2, -20],  // swing round to the chat
  [392, 0.84, 585, 1010, 6, 12, -2, -20],
  [410, 0.5, 585, 1266, 10, 18, -3, -70], // recede behind the verdict
  [470, 0.5, 585, 1266, 10, 15, -3, -70],
  [490, 0.74, 585, 1266, 9, -14, 2, -30], // back in while it scrolls to Zonas
  [508, 0.5, 585, 1266, 12, -20, 3, -70], // recede behind the zones card
  [596, 0.5, 585, 1266, 12, -17, 3, -70],
];
const poseAt = (f: number) => {
  const at = (i: number) => kf(f, POSE.map((q) => [q[0], q[i]] as [number, number]));
  return { s: at(1), fx: at(2), fy: at(3), rotX: at(4), rotY: at(5), rotZ: at(6), lift: at(7) };
};
// Which real capture is on the screen, and how far the tall answer is scrolled.
const SHOTS5 = [
  { from: 0, src: '01-squad.png', h: 2532, chat: false },
  { from: 244, src: '02-jackson-detail.png', h: 2532, chat: false },
  { from: 324, src: '03-question-sent.png', h: 2532, chat: true },
  { from: 362, src: '09-answer-tall.png', h: 6147, chat: true },
];
const shot5 = (f: number) => [...SHOTS5].reverse().find((s) => f >= s.from)!;
const scrollAt = (f: number) => kf(f, [[476, 0], [500, 3300]]);
const TAPS5 = [{ at: 240, x: 279, y: 1100, r: 75 }, { at: 320, x: 994, y: 1603, r: 95 }];
const PRIVACY5 = { x: 100, y: 360, w: 440, h: 66 }; // manager's name in the chat header

// Cards lifted out of the answer (tall capture px) and highlights inside them.
const VCROP = { x: 60, y: 735, w: 1050, h: 420 };
const ZCROP = { x: 60, y: 3440, w: 1050, h: 1460 };
const CELLS5 = { x: 201 - 60, y: 3767 - 3440, w: 512, h: 384 };
const SUN5 = { x: 105 - 60, y: 4805 - 3440, w: 960, h: 72 };

const Pulse5: React.FC<{ f: number; x: number; y: number; r: number }> = ({ f, x, y, r }) => {
  if (f < 0 || f > 16) return null;
  const t = p(f, 0, 16);
  return (
    <>
      <div style={{ position: 'absolute', left: x - r, top: y - r, width: 2 * r, height: 2 * r, borderRadius: '50%',
        background: 'rgba(255,255,255,0.22)', transform: `scale(${0.5 + Math.min(1, f / 5) * 0.4})`, opacity: f < 8 ? 1 : 1 - (f - 8) / 8 }} />
      <div style={{ position: 'absolute', left: x - r, top: y - r, width: 2 * r, height: 2 * r, borderRadius: '50%',
        border: `6px solid ${C.turquoise}`, transform: `scale(${0.6 + t * 0.9})`, opacity: 1 - t }} />
    </>
  );
};
const Glow5: React.FC<{ f: number; box: { x: number; y: number; w: number; h: number }; radius: number }> = ({ f, box, radius }) => {
  if (f < 0) return null;
  const on = p(f, 0, 10);
  const breathe = 0.75 + 0.25 * Math.sin((f / 30) * Math.PI * 2);
  return (
    <div style={{ position: 'absolute', left: box.x - 8, top: box.y - 8, width: box.w + 16, height: box.h + 16, borderRadius: radius,
      border: `5px solid ${C.turquoise}`, boxShadow: `0 0 ${46 * breathe}px ${C.turquoise}, inset 0 0 ${24 * breathe}px ${C.turquoise}55`, opacity: on }} />
  );
};
const Crop: React.FC<{ box: { x: number; y: number; w: number; h: number }; children?: React.ReactNode }> = ({ box, children }) => (
  <div style={{ position: 'absolute', inset: 0, borderRadius: 38, overflow: 'hidden' }}>
    <Img src={staticFile('clip-01/captures/09-answer-tall.png')}
      style={{ position: 'absolute', left: -box.x, top: -box.y, width: SCREEN.w, height: 6147, maxWidth: 'none' }} />
    {children}
  </div>
);

export type Clip01v5Props = { withSound?: boolean };

export const Clip01v5: React.FC<Clip01v5Props> = ({ withSound = false }) => {
  const f = useCurrentFrame();
  const OUT = 600; // the collapse back into the token

  // --- logo ↔ token: in at the start (m 0→1), back out at the end (m 1→0) ---
  const m = f < OUT ? p(f, T.morph, T.morphEnd - T.morph, easeInOut) : 0; // the outro is the logo itself, no token
  const breathe = 1 + 0.015 * Math.sin(((f - T.growEnd) / 30) * Math.PI);
  const draw = lapAt(f);
  const grow = f >= T.coinEnd ? 1 : 0;
  const entryScale = (0.78 + 0.22 * p(f, T.land, T.coinEnd - T.land, easeInOut)) * (f > T.coinEnd ? breathe : 1);
  const coinOn = p(f, T.coinIn, 12, ease) * (f < T.coinEnd ? 1 : 0);
  const finalHit = p(f, 638, 4) * (1 - p(f, 644, 22));
  const glowK = f < OUT
    ? (f >= T.land ? 0.15 + 0.35 * p(f, T.coinEnd - 8, 26, easeInOut) : 1) * (1 - p(f, T.morph, T.morphEnd - T.morph - 6, easeInOut))
    : 0.5 * p(f, 630, 10) + 1.2 * finalHit;
  const flare = f < OUT ? p(f, T.drawEnd - 2, 6) * (1 - p(f, T.drawEnd + 4, 16)) : finalHit;
  const THIN = 0.35;
  const settle = p(f, T.drawEnd, 10, ease);
  const overlayOn = f < OUT ? 1 - p(f, T.morphEnd, 6) : p(f, 610, 6);
  const lionO = f < OUT ? grow * (1 - p(f, T.morph + 4, 14)) : 1;
  const njO = f < OUT ? p(f, T.morph + 6, 12) : 0;

  // --- the phone: pulled back out of the token, then posed act by act ---
  const pull = p(f, T.pull, T.pullEnd - T.pull, easeInOut);
  const drift = f > T.pullEnd ? (f - T.pullEnd) / 30 : 0;
  const ps = poseAt(f);
  const k = f < T.pullEnd ? 0 : 1;
  const s = k ? ps.s : interpolate(pull, [0, 1], [S0, 0.6]);
  const fx = k ? ps.fx : interpolate(pull, [0, 1], [TOKEN.x, SCREEN.w / 2]);
  const fy = k ? ps.fy : interpolate(pull, [0, 1], [TOKEN.y, SCREEN.h / 2]);
  const rotY = (k ? ps.rotY : interpolate(pull, [0, 1], [0, -24])) + 3 * Math.sin(drift * 1.3);
  const rotX = (k ? ps.rotX : interpolate(pull, [0, 1], [0, 14])) + 1.5 * Math.sin(drift * 0.9);
  const rotZ = k ? ps.rotZ : interpolate(pull, [0, 1], [0, 4]);
  const lift = (k ? ps.lift : interpolate(pull, [0, 1], [0, -40])) + 8 * Math.sin(drift * 1.6);
  const stageOut = p(f, OUT - 4, 18, easeInOut); // the phone shrinks away into the token
  const reveal = p(f, T.reveal, T.revealEnd - T.reveal, ease);
  const revealR = TOKEN.r + 0.5 + reveal * 2900;
  const bezelOn = p(f, T.pull + 10, 24) * (1 - stageOut);

  // --- cards that come out of the phone ---
  const verdictOn = p(f, 398, 14, ease) * (1 - p(f, 468, 12, easeInOut));
  const zonesIn = p(f, 504, 16, ease);
  const zonesOut = p(f, OUT - 4, 18, easeInOut);
  const zonesOn = zonesIn * (1 - zonesOut);
  const popOn = Math.max(verdictOn, zonesIn * (1 - zonesOut));
  const shot = shot5(f);
  const sy = shot.h > 2532 ? scrollAt(f) : 0;
  const scrollBlur = f > 476 && f < 500 ? Math.min(22, Math.abs(scrollAt(f + 1) - scrollAt(f)) / 9) : 0;

  const halo = p(f, T.pull + 10, 36);
  const glowColor = interpolateColors(m, [0, 1], [C.gold, C.turquoise]);
  const glare = 18 + (rotY + 24) * 4 + 6 * Math.sin(drift);

  const logoIn = p(f, 610, 6); // the logo bursts out of the collapse point
  const pillIn = p(f, 656, 12);
  const handleIn = p(f, 664, 12);

  return (
    <AbsoluteFill style={{ backgroundColor: C.bg, overflow: 'hidden' }}>
      {withSound && <Soundtrack5 />}
      <svg width={0} height={0} style={{ position: 'absolute' }}>
        <filter id="vblur5"><feGaussianBlur stdDeviation={`0 ${scrollBlur}`} /></filter>
      </svg>
      <AbsoluteFill style={{
        background: `radial-gradient(circle at ${CX}px ${CY}px, ${glowColor}38 0%, ${C.teal}22 32%, transparent 62%)` }} />
      <Aura f={f} on={halo} />

      {/* soft contact shadow under the floating phone */}
      <div style={{ position: 'absolute', left: CX - 330, top: CY + 760 - lift * 0.6, width: 660, height: 120, borderRadius: '50%',
        background: 'rgba(0,0,0,0.75)', filter: 'blur(44px)', opacity: bezelOn * 0.7 * (1 - 0.6 * popOn) }} />

      {/* 3D stage: blurred and dimmed while a card is out in front */}
      <AbsoluteFill style={{ perspective: 2600, perspectiveOrigin: `${CX}px ${CY}px`,
        filter: popOn > 0.01 ? `blur(${10 * popOn}px) brightness(${1 - 0.5 * popOn})` : undefined }}>
        <div style={{ position: 'absolute', left: 0, top: 0, width: SCREEN.w, height: SCREEN.h, transformOrigin: '0 0',
          transformStyle: 'preserve-3d', opacity: f >= T.morphEnd - 2 ? 1 - stageOut : 0,
          transform: `translate(${CX}px, ${CY + lift}px) rotateX(${rotX}deg) rotateY(${rotY}deg) rotateZ(${rotZ}deg) scale(${s * (1 - 0.85 * stageOut)}) translate(${-fx}px, ${-fy}px)` }}>
          {Array.from({ length: 14 }, (_, i) => (
            <div key={i} style={{ position: 'absolute', left: -BEZEL, top: -BEZEL, width: SCREEN.w + 2 * BEZEL, height: SCREEN.h + 2 * BEZEL,
              borderRadius: SCREEN.radius + BEZEL, opacity: bezelOn,
              background: interpolateColors(i / 13, [0, 1], ['#4a4958', '#0e0d14']), transform: `translateZ(${-(i + 1) * 3}px)` }} />
          ))}
          <div style={{ position: 'absolute', left: -BEZEL, top: -BEZEL, width: SCREEN.w + 2 * BEZEL, height: SCREEN.h + 2 * BEZEL,
            borderRadius: SCREEN.radius + BEZEL, background: 'linear-gradient(145deg, #3a3946, #111017 40%, #0b0a10 65%, #22212c)',
            boxShadow: `inset 5px 5px 8px rgba(255,255,255,0.16), inset -8px -10px 14px rgba(0,0,0,0.7), 0 0 0 2px #4b4a58, 14px 0 46px ${C.turquoise}33`,
            opacity: bezelOn }} />
          <div style={{ position: 'absolute', left: SCREEN.w / 2 - 9, top: -BEZEL / 2 - 9, width: 18, height: 18, borderRadius: '50%',
            background: 'radial-gradient(circle at 35% 35%, #3b4a6b, #06060a 60%)', opacity: bezelOn }} />
          {/* the real screen */}
          <div style={{ position: 'absolute', inset: 0, borderRadius: SCREEN.radius, overflow: 'hidden',
            clipPath: `circle(${revealR}px at ${TOKEN.x}px ${TOKEN.y}px)` }}>
            <div style={{ position: 'absolute', left: 0, top: -sy, width: SCREEN.w, height: shot.h, filter: scrollBlur ? 'url(#vblur5)' : undefined }}>
              <Img src={staticFile(`clip-01/captures/${shot.src}`)} style={{ width: SCREEN.w, height: shot.h, display: 'block' }} />
              {shot.chat && (
                <div style={{ position: 'absolute', left: PRIVACY5.x, top: PRIVACY5.y, width: PRIVACY5.w, height: PRIVACY5.h, borderRadius: 18,
                  backdropFilter: 'blur(16px)', WebkitBackdropFilter: 'blur(16px)', background: 'rgba(28,26,38,0.35)' }} />
              )}
            </div>
            {TAPS5.map((t) => <Pulse5 key={t.at} f={f - t.at} x={t.x} y={t.y} r={t.r} />)}
            <div style={{ position: 'absolute', inset: 0, opacity: bezelOn,
              background: `linear-gradient(115deg, rgba(255,255,255,0) ${glare - 14}%, rgba(255,255,255,0.13) ${glare}%, rgba(255,255,255,0.03) ${glare + 6}%, rgba(255,255,255,0) ${glare + 20}%)` }} />
            <div style={{ position: 'absolute', inset: 0, opacity: bezelOn, boxShadow: 'inset 0 0 60px rgba(0,0,0,0.45)' }} />
          </div>
        </div>
      </AbsoluteFill>

      {/* the verdict, lifted out of the answer: sharp, in front, turquoise edge */}
      {verdictOn > 0.001 && (() => {
        const sc = 0.98 * (0.55 + 0.45 * verdictOn);
        return (
          <div style={{ position: 'absolute', left: CX - (VCROP.w * sc) / 2, top: CY - 120 - (VCROP.h * sc) / 2 + (1 - verdictOn) * 140,
            width: VCROP.w, height: VCROP.h, transformOrigin: '0 0', opacity: verdictOn,
            transform: `scale(${sc}) perspective(1600px) rotateX(${(1 - verdictOn) * 24}deg)`,
            boxShadow: `0 50px 120px rgba(0,0,0,0.65), 0 0 0 5px ${C.turquoise}, 0 0 70px ${C.turquoise}66`, borderRadius: 38 }}>
            <Crop box={VCROP} />
          </div>
        );
      })()}

      {/* the zones card, out of the phone and tilted in perspective; his cells, then Sunderland's row */}
      {zonesOn > 0.001 && (() => {
        const sc = 0.8 * (0.6 + 0.4 * zonesIn) * (1 - 0.9 * zonesOut);
        const tiltY = -10 + 4 * Math.sin((f - 504) / 30);
        return (
          <div style={{ position: 'absolute', inset: 0, perspective: 2200, perspectiveOrigin: `${CX}px ${CY}px`, opacity: zonesOn }}>
            <div style={{ position: 'absolute', left: CX - ZCROP.w / 2, top: CY - 60 - ZCROP.h / 2 + (1 - zonesIn) * 160, width: ZCROP.w, height: ZCROP.h,
              transform: `scale(${sc}) rotateX(${8 + (1 - zonesIn) * 20}deg) rotateY(${tiltY}deg)`,
              boxShadow: `0 60px 140px rgba(0,0,0,0.65), 0 0 0 5px ${C.turquoise}88`, borderRadius: 38 }}>
              <Crop box={ZCROP}>
                <Glow5 f={f - 508} box={CELLS5} radius={14} />
                <Glow5 f={f - 548} box={SUN5} radius={18} />
              </Crop>
            </div>
          </div>
        );
      })()}

      {/* logo ↔ token overlay (start and end) */}
      {overlayOn > 0 && (() => {
        const ringW = interpolate(m, [0, 1], [LOGO.ring, TOKEN.ring * S0]);
        const rr = LOGO.r - ringW / 2;
        const inner = LOGO.r - ringW;
        const ang = -Math.PI / 2 + draw * 2 * Math.PI;
        const ringColor = interpolateColors(m, [0, 1], [C.coral, TOKEN.ringColor]);
        // grows out of the collapse and lands on the final hit with a small kick
        const outScale = f < OUT ? 1 : (0.25 + 0.75 * p(f, 610, 26, ease)) * (1 + 0.07 * finalHit) * breathe;
        return (
          <div style={{ position: 'absolute', left: CX - LOGO.r, top: CY - LOGO.r, width: 2 * LOGO.r, height: 2 * LOGO.r,
            opacity: f < OUT ? overlayOn : overlayOn * logoIn, transform: `scale(${f < OUT ? entryScale : outScale})` }}>
            {coinOn > 0 && <div style={{ position: 'absolute', inset: 0, zIndex: 3 }}><Medallion f={f} inOn={coinOn} /></div>}
            <div style={{ position: 'absolute', inset: LOGO.r - inner, borderRadius: '50%',
              background: interpolateColors(m, [0, 1], [LOGO.fill, TOKEN.fill]),
              transform: `scale(${0.04 + 0.96 * grow})`, opacity: Math.min(1, grow * 3), zIndex: 2 }} />
            <Img src={staticFile('assets/logo-bf.svg')} style={{ position: 'absolute', inset: 0, width: '100%', height: '100%',
              clipPath: `circle(${inner}px at ${LOGO.r}px ${LOGO.r}px)`,
              opacity: lionO, transform: `scale(${(0.3 + 0.7 * grow) * (1 - 0.12 * m)})`, zIndex: 3 }} />
            <div style={{ position: 'absolute', inset: 0, display: 'flex', alignItems: 'center', justifyContent: 'center',
              fontFamily: F.sans, fontWeight: 700, fontSize: 30 * S0, letterSpacing: 2, color: C.coral,
              opacity: njO, transform: `translateY(${(1 - njO) * 20}px)`, zIndex: 3 }}>N.J</div>
            <svg width={2 * LOGO.r} height={2 * LOGO.r} style={{ position: 'absolute', inset: 0, overflow: 'visible',
              filter: `drop-shadow(0 0 ${(8 + 26 * flare) * glowK}px ${C.coral}) drop-shadow(0 0 ${(3 + 10 * flare) * glowK}px ${C.coral})`, zIndex: 4,
              opacity: f >= T.land && f < T.coinEnd ? 0 : 1 }}>
              {f < T.drawEnd ? (
                draw > 0 && <CometArc c={LOGO.r} r={rr} head={ang} w={ringW} thin={THIN} color={ringColor} />
              ) : (
                <circle cx={LOGO.r} cy={LOGO.r} r={rr} fill="none" stroke={ringColor} strokeWidth={ringW * interpolate(settle, [0, 1], [THIN, 1])} />
              )}
            </svg>
            {f < 200 && (() => {
              const b = ballAt(f);
              if (b.on <= 0 || b.sc <= 0.01) return null;
              const sz = BALL * b.sc * (1 + 0.5 * b.h);
              return <div style={{ position: 'absolute', left: b.x - sz / 2 + 10 + 40 * b.h, top: b.y - sz / 2 + 16 + 90 * b.h,
                width: sz, height: sz, borderRadius: '50%', background: 'rgba(0,0,0,0.55)',
                filter: `blur(${6 + 26 * b.h}px)`, opacity: b.on * (1 - 0.75 * b.h) * Math.min(1, b.sc) * (1 - p(f, T.land, 5)), zIndex: 5 }} />;
            })()}
            {f > T.drawEnd && f < T.flyEnd + 6 && (
              <svg width={2 * LOGO.r} height={2 * LOGO.r} style={{ position: 'absolute', inset: 0, overflow: 'visible',
                filter: `drop-shadow(0 0 10px ${C.coral})`, zIndex: 5 }}>
                {Array.from({ length: 16 }, (_, kk) => {
                  const t0 = f - kk * 0.45, t1 = f - (kk + 1) * 0.45;
                  if (t1 < T.drawEnd - 2 || t0 > T.flyEnd) return null;
                  const a0 = ballAt(t0), a1 = ballAt(t1);
                  return <line key={kk} x1={a0.x} y1={a0.y} x2={a1.x} y2={a1.y} strokeLinecap="round" strokeWidth={BALL * a0.sc * 0.42 * (1 - kk / 16)}
                    stroke={interpolateColors(kk / 16, [0, 1], ['#ffd0c2', C.coral])} opacity={0.85 * (1 - kk / 16) * (1 - p(f, T.flyEnd, 6))} />;
                })}
              </svg>
            )}
            {f < 200 && [2, 1, 0].map((g) => {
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

      {/* CTA */}
      {f >= 650 && (
        <>
          <div style={{ position: 'absolute', left: 0, right: 0, top: 1210 + (1 - pillIn) * 24, display: 'flex', justifyContent: 'center', opacity: pillIn }}>
            <div style={{ background: C.coral, color: '#fff', fontFamily: F.sans, fontWeight: 800, fontSize: 52, padding: '26px 52px',
              borderRadius: 999, boxShadow: `0 24px 70px ${C.coral}66`, whiteSpace: 'nowrap' }}>Tu asistente técnico · Prueba gratis</div>
          </div>
          <div style={{ position: 'absolute', left: 0, right: 0, top: 1380 + (1 - handleIn) * 24, textAlign: 'center', opacity: handleIn,
            fontFamily: F.sans, fontWeight: 700, fontSize: 44, letterSpacing: 1, color: C.gray }}>app.benditofantasy.com</div>
        </>
      )}

      {/* captions follow the voice */}
      <Caption text="¿Lo alineo esta semana?" start={6} end={60} y={1490} plate />
      <Caption text="Conecta tu equipo." start={172} end={230} y={1490} plate />
      <Caption text="Toca cualquier jugador." start={236} end={282} y={1490} plate />
      <Caption text="Pregúntale a tu asistente." start={284} end={330} y={1490} plate />
      <Caption text="Respuesta clara: sí, alinéalo." start={366} end={468} y={1490} plate />
      <Caption text="Mira dónde dispara él." start={498} end={536} y={1490} plate />
      <Caption text="Y dónde concede Sunderland." start={538} end={594} y={1490} accent={['Sunderland']} plate />
    </AbsoluteFill>
  );
};
