/**
 * @jest-environment jsdom
 *
 * The zonal card says how much a team concedes, and the player card's rows say it per rival. Made-up figures.
 */
import { render, screen, within } from '@testing-library/react';
import '@testing-library/jest-dom';

import type { DefensiveZonesMeta, ZonalLevel } from '@/lib/types';
import DefensiveZonesCard from '@/components/intents/DefensiveZonesCard';

const LEVEL: ZonalLevel = {
  xga_per_game: 2.4, league_avg: 1.38, rank: 3, teams: 20, matches: 6, above_average: true,
  rank_text: '3.º más alto', line: 'unused by the card', goals_per_game: 1.5,
};

const DATA: DefensiveZonesMeta = {
  opponent: 'Eastport', weakness_label: 'Sin zona preferida', verdict: 'Veredicto de prueba.',
  zones: [
    { lateral: 'left', pct_over_avg: 0, opportunity_level: 'cool' },
    { lateral: 'central', pct_over_avg: 0, opportunity_level: 'cool' },
    { lateral: 'right', pct_over_avg: 0, opportunity_level: 'cool' },
  ],
  exploiters: [], penalty_xga_per_game: 0, ai_active: true, has_exploiters: false, level: LEVEL,
};

test('the card shows the level with a label on every number, dot decimals', () => {
  render(<DefensiveZonesCard data={DATA} />);
  const level = within(screen.getByTestId('zonal-level'));
  for (const text of ['2.40', 'xG concedido por partido (ocasiones)', '3.º más alto', 'Puesto entre 20', '1.38',
    'Media de la liga', '1.5', 'Goles recibidos por partido']) {
    expect(level.getByText(text)).toBeInTheDocument();
  }
});

test('goals that could not be measured are a dash', () => {
  render(<DefensiveZonesCard data={{ ...DATA, level: { ...LEVEL, goals_per_game: null } }} />);
  expect(within(screen.getByTestId('zonal-level')).getByText('—')).toBeInTheDocument();
});

test('a payload without a level draws no level block', () => {
  render(<DefensiveZonesCard data={{ ...DATA, level: null }} />);
  expect(screen.queryByTestId('zonal-level')).not.toBeInTheDocument();
});
