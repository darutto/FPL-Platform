/** Bar colours. Two sides are told apart without judging either: no green or red. */
export const BAR_TONE = { cyan: 'bg-bf-cyan', gray: 'bg-bf-gray/60' } as const;

export type BarTone = keyof typeof BAR_TONE;

/** A bar's length as a percentage of the scale. No size, a negative one or an empty scale draws no bar. */
export function barPercent(size: number | null | undefined, top: number): number {
  return size == null || top <= 0 ? 0 : Math.max(0, Math.min(100, (100 * size) / top));
}

/** The shared scale of a group of bars. */
export function barScale(sizes: (number | null | undefined)[]): number {
  return Math.max(0, ...sizes.map((size) => size ?? 0));
}
