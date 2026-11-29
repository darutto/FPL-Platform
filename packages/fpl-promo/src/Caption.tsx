import { useCurrentFrame } from 'remotion';
import { p } from './anim';
import { C, F } from './theme';

interface Props {
  text: string;
  /** Frame the first word starts sliding in. */
  start: number;
  /** Frame the line starts sliding out (upwards). */
  end: number;
  y?: number;
  size?: number;
  /** Words to colour turquoise. */
  accent?: string[];
  /** Colour every word from this index on turquoise. */
  accentFrom?: number;
  /** Dark translucent plate behind the line, for when it sits over busy UI. */
  plate?: boolean;
}

const PER_WORD = 4;

/** Word-by-word slide-up in place, clipped by a mask: no bounce, no letter fades. */
export const Caption: React.FC<Props> = ({ text, start, end, y = 330, size = 64, accent = [], accentFrom, plate = false }) => {
  const frame = useCurrentFrame();
  if (frame < start - 1 || frame > end + 14) return null;
  const words = text.split(' ');
  const out = p(frame, end, 12);
  const plateOn = plate ? p(frame, start - 2, 8) * (1 - p(frame, end + 2, 10)) : 0;
  return (
    <div
      style={{
        position: 'absolute',
        top: y,
        left: 70,
        right: 70,
        display: 'flex',
        justifyContent: 'center',
      }}
    >
    <div
      style={{
        display: 'flex',
        flexWrap: 'wrap',
        justifyContent: 'center',
        ...(plate ? { padding: '14px 34px 10px', borderRadius: 30, background: `rgba(18,17,26,${0.74 * plateOn})`,
          backdropFilter: `blur(${14 * plateOn}px)`, WebkitBackdropFilter: `blur(${14 * plateOn}px)`,
          boxShadow: `0 18px 50px rgba(0,0,0,${0.45 * plateOn})` } : {}),
        columnGap: size * 0.28,
        rowGap: size * 0.05,
        fontFamily: F.sans,
        fontWeight: 800,
        fontSize: size,
        lineHeight: 1.12,
        letterSpacing: -0.5,
        color: C.text,
        textAlign: 'center',
      }}
    >
      {words.map((w, i) => {
        const inP = p(frame, start + i * PER_WORD, 10);
        const ty = (1 - inP) * 110 - out * 110;
        const clean = w.replace(/[¿?¡!.,…]/g, '');
        return (
          <span key={i} style={{ display: 'inline-block', overflow: 'hidden', paddingBottom: 6 }}>
            <span
              style={{
                display: 'inline-block',
                transform: `translateY(${ty}%)`,
                color: accent.includes(clean) || (accentFrom !== undefined && i >= accentFrom) ? C.turquoise : undefined,
              }}
            >
              {w}
            </span>
          </span>
        );
      })}
    </div>
    </div>
  );
};
