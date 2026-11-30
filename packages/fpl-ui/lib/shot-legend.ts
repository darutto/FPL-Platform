/** The ShotMap block's legend in the language showing: one wording for every card that draws it. */
import { useT } from './i18n/LocaleProvider';

export function useShotLegend() {
  const t = useT();
  return {
    goal: t('sm.legend.goal'),
    onTarget: t('sm.legend.onTarget'),
    other: t('sm.legend.other'),
    size: t('sm.legend.size'),
    filters: t('sm.legend.filters'),
    empty: t('sm.legend.empty'),
  };
}
