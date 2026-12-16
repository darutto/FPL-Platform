'use client';
/**
 * useLiveSchedule — FPL's current fixtures + FDR for the /fixtures board and
 * the player strip (the merge itself is lib/fixture-outlook-live.ts).
 *
 * States, so nothing paints old colours and then changes them:
 *   'loading'  first answer not in yet. Consumers draw no bands (the board
 *              hides its rows, the strip draws nothing) for at most
 *              LIVE_TIMEOUT_MS.
 *   'live'     schedule in hand (whether it lines up with the bundle is
 *              decided by resolveOutlook, which falls back to the bundle).
 *   'bundle'   FPL did not answer in time or answered badly. An answer that
 *              arrives AFTER the timeout is not applied to this mount (that
 *              would be a flash); the next refresh picks it up.
 * An open tab asks again every LIVE_REFRESH_MS. One request is shared by every
 * consumer on the page, but only for LIVE_SHARE_MS (just enough to dedupe the
 * board and the strip mounting together): a component that mounts later asks
 * again, so a late mount never inherits an old answer. A request is aborted
 * after LIVE_ABORT_MS so a hung one cannot be shared. A tab whose refreshes keep
 * failing drops to the bundle after LIVE_MAX_AGE_MS rather than staying "live".
 *
 * Worst case from FPL changing a number to the screen: 30 min at the edge +
 * 15 min refresh = 45 min for an open tab (a refresh is never skipped: the
 * interval is longer than the share window); a page load sees at most 30 min.
 */
import { useEffect, useState } from 'react';
import { parseLiveSchedule, type LiveSchedule } from './fixture-outlook-live';

export const LIVE_TIMEOUT_MS = 2500;
export const LIVE_REFRESH_MS = 15 * 60 * 1000;
export const LIVE_SHARE_MS = 60 * 1000;
export const LIVE_ABORT_MS = 10 * 1000;
export const LIVE_MAX_AGE_MS = 3 * 60 * 60 * 1000;

export type LiveStatus = 'loading' | 'live' | 'bundle';
export interface LiveScheduleState {
  status: LiveStatus;
  schedule: LiveSchedule | null;
  /** Browser clock when this schedule was last read OK (for the age limit); null without one. */
  okAt: number | null;
}

let shared: { at: number; promise: Promise<LiveSchedule | null> } | null = null;

/** One request per refresh window, shared across components. Never rejects. */
export function fetchLiveSchedule(now: number = Date.now()): Promise<LiveSchedule | null> {
  if (shared && now - shared.at < LIVE_SHARE_MS) return shared.promise;
  const promise = (async () => {
    const controller = new AbortController();
    const abort = setTimeout(() => controller.abort(), LIVE_ABORT_MS);
    try {
      const response = await fetch('/api/fpl-fixtures-fdr', { signal: controller.signal });
      if (!response.ok) return null;
      return parseLiveSchedule(await response.json());
    } catch {
      return null;
    } finally {
      clearTimeout(abort);
    }
  })();
  shared = { at: now, promise };
  // A failed read must not be remembered, even for the share window.
  void promise.then((value) => {
    if (value === null && shared?.promise === promise) shared = null;
  });
  return promise;
}

/** Test seam. */
export function resetLiveScheduleCache(): void {
  shared = null;
}

export function useLiveSchedule(): LiveScheduleState {
  const [state, setState] = useState<LiveScheduleState>({ status: 'loading', schedule: null, okAt: null });

  useEffect(() => {
    let active = true;
    let settled = false;
    const timeout = window.setTimeout(() => {
      if (!settled && active) {
        settled = true;
        setState({ status: 'bundle', schedule: null, okAt: null });
      }
    }, LIVE_TIMEOUT_MS);

    const load = async (first: boolean) => {
      const schedule = await fetchLiveSchedule();
      if (!active) return;
      if (first) {
        if (settled) return; // timed out already: no late flash
        settled = true;
        window.clearTimeout(timeout);
      }
      // A failed refresh keeps what is on screen, but only for LIVE_MAX_AGE_MS since the last good read.
      const now = Date.now();
      setState((prev) => {
        if (schedule) return { status: 'live', schedule, okAt: now };
        if (prev.status === 'live' && prev.okAt !== null && now - prev.okAt < LIVE_MAX_AGE_MS) return prev;
        return { status: 'bundle', schedule: null, okAt: null };
      });
    };
    void load(true);
    const timer = window.setInterval(() => void load(false), LIVE_REFRESH_MS);
    return () => {
      active = false;
      window.clearTimeout(timeout);
      window.clearInterval(timer);
    };
  }, []);

  return state;
}
