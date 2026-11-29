/** The ShotMap block's words in the language showing: one wording for every card that draws it. */
import type { Shot, ShotLegend } from '@/components/blocks/ShotMap';
import type { ShotDot, ShotOutcome } from './types';
import { useT } from './i18n/LocaleProvider';

export function useShotLegend(): ShotLegend {
  const t = useT();
  return {
    goal: t('sm.legend.goal'),
    onTarget: t('sm.legend.onTarget'),
    offTarget: t('sm.legend.offTarget'),
    blocked: t('sm.legend.blocked'),
    size: t('sm.legend.size'),
    types: t('sm.legend.types'),
  };
}

const LEGEND_KEY: Record<ShotOutcome, keyof ShotLegend> = {
  goal: 'goal', on_target: 'onTarget', off_target: 'offTarget', blocked: 'blocked',
};

/** The served dots as the block's shots, each with its hover lines: the player; minute · opponent · xG · type. */
export function useShots(dots: readonly ShotDot[]): Shot[] {
  const t = useT();
  const legend = useShotLegend();
  return dots.map((dot) => ({
    x: dot.x,
    y: dot.y,
    xg: dot.xg,
    outcome: dot.outcome,
    tip: [
      dot.player,
      [
        dot.minute == null ? null : `${dot.minute}'`,
        t('sm.tip.vs', { opp: dot.opponent_short }),
        `${dot.xg.toFixed(2)} ${t('sm.xg')}`,
        legend[LEGEND_KEY[dot.outcome]],
      ].filter((part): part is string => part != null).join(' · '),
    ],
  }));
}
