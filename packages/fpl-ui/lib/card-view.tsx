'use client';

/**
 * card-view — what a viewer has chosen on a card, shared with the off-screen copy that becomes the share image.
 *
 * `CardViewProvider` wraps one chat message, so the card on screen and its share copy read the same choices
 * (the player zonal card's zones/shots; the shot types a shot map hides). Without it a card keeps its own. (Whether a card is the share copy is
 * `useSharedImage` in chat-ask: there it draws no controls, only what was chosen.)
 */
import { createContext, useContext, useMemo, useState, type ReactNode } from 'react';
import type { ShotOutcome } from './types';

export type ZonalView = 'zones' | 'shots';
type ZonalViewState = [ZonalView, (view: ZonalView) => void];

const ZonalViewContext = createContext<ZonalViewState | null>(null);

type ShotTypesState = [readonly ShotOutcome[], (outcome: ShotOutcome) => void];

const ShotTypesContext = createContext<ShotTypesState | null>(null);

function useHiddenShotTypesState(): ShotTypesState {
  const [hidden, setHidden] = useState<readonly ShotOutcome[]>([]);
  return useMemo<ShotTypesState>(
    () => [hidden, (outcome) => setHidden((now) => (now.includes(outcome) ? now.filter((o) => o !== outcome) : [...now, outcome]))],
    [hidden],
  );
}

export function CardViewProvider({ children }: { children: ReactNode }) {
  const [zonalView, setZonalView] = useState<ZonalView>('zones');
  const zonalValue = useMemo<ZonalViewState>(() => [zonalView, setZonalView], [zonalView]);
  const shotTypes = useHiddenShotTypesState();
  return (
    <ZonalViewContext.Provider value={zonalValue}>
      <ShotTypesContext.Provider value={shotTypes}>{children}</ShotTypesContext.Provider>
    </ZonalViewContext.Provider>
  );
}

/** A shot map starts with every type drawn; the switch hides or shows one. Only drawing: no figure changes. */
export function useHiddenShotTypes(): ShotTypesState {
  const shared = useContext(ShotTypesContext);
  const own = useHiddenShotTypesState();
  return shared ?? own;
}

/** The player zonal card starts on its zones; «shots» is the optional view. */
export function useZonalView(): ZonalViewState {
  const shared = useContext(ZonalViewContext);
  const own = useState<ZonalView>('zones');
  return shared ?? own;
}
