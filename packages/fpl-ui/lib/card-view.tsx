'use client';

/**
 * card-view — what a viewer has chosen on a card, shared with the off-screen copy that becomes the share image.
 *
 * `TeamAxisProvider` wraps one chat message, so the card on screen and its share copy read the same choices
 * (attack/defence; the player zonal card's zones/shots). Without it a card keeps its own. (Whether a card is the share copy is
 * `useSharedImage` in chat-ask: there it draws no controls, only what was chosen.)
 */
import { createContext, useContext, useMemo, useState, type Dispatch, type ReactNode, type SetStateAction } from 'react';
import type { FixtureAxis, ShotOutcome } from './types';

type AxisState = [FixtureAxis, (axis: FixtureAxis) => void];

const TeamAxisContext = createContext<AxisState | null>(null);

export type ZonalView = 'zones' | 'shots';
type ZonalViewState = [ZonalView, (view: ZonalView) => void];

const ZonalViewContext = createContext<ZonalViewState | null>(null);
type ShotLayerState = [ShotOutcome[], Dispatch<SetStateAction<ShotOutcome[]>>];
const ShotLayerContext = createContext<ShotLayerState | null>(null);

export function TeamAxisProvider({ children }: { children: ReactNode }) {
  const [axis, setAxis] = useState<FixtureAxis>('attack');
  const value = useMemo<AxisState>(() => [axis, setAxis], [axis]);
  const [zonalView, setZonalView] = useState<ZonalView>('zones');
  const zonalValue = useMemo<ZonalViewState>(() => [zonalView, setZonalView], [zonalView]);
  const [hidden, setHidden] = useState<ShotOutcome[]>([]);
  const shotLayers = useMemo<ShotLayerState>(() => [hidden, setHidden], [hidden]);
  return (
    <TeamAxisContext.Provider value={value}>
      <ZonalViewContext.Provider value={zonalValue}>
        <ShotLayerContext.Provider value={shotLayers}>{children}</ShotLayerContext.Provider>
      </ZonalViewContext.Provider>
    </TeamAxisContext.Provider>
  );
}

export function useShotLayers(): ShotLayerState {
  const shared = useContext(ShotLayerContext);
  const own = useState<ShotOutcome[]>([]);
  return shared ?? own;
}

/** The player zonal card starts on its zones; «shots» is the optional view. */
export function useZonalView(): ZonalViewState {
  const shared = useContext(ZonalViewContext);
  const own = useState<ZonalView>('zones');
  return shared ?? own;
}

/** The axis starts on attack, as the /fixtures calendar does. */
export function useTeamAxis(): AxisState {
  const shared = useContext(TeamAxisContext);
  const own = useState<FixtureAxis>('attack');
  return shared ?? own;
}
