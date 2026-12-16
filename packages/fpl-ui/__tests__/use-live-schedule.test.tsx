/**
 * @jest-environment jsdom
 */
/** useLiveSchedule: loading -> live | bundle, no late flash, a failed refresh keeps what is shown. */
import { act, renderHook } from '@testing-library/react';
import { LIVE_REFRESH_MS, LIVE_TIMEOUT_MS, resetLiveScheduleCache, useLiveSchedule } from '@/lib/use-live-schedule';

const good = { fetched_at: '2026-12-15T14:05:00Z', fixtures: [{ event: 1, team_h: 1, team_a: 2, team_h_difficulty: 3, team_a_difficulty: 3, started: false }] };
const mockFetch = jest.fn();
(global as unknown as Record<string, unknown>).fetch = mockFetch;
const ok = (body: unknown) => Promise.resolve({ ok: true, json: () => Promise.resolve(body) });

beforeEach(() => {
  jest.useFakeTimers();
  mockFetch.mockReset();
  resetLiveScheduleCache();
});
afterEach(() => jest.useRealTimers());

test('starts loading, then live when FPL answers', async () => {
  mockFetch.mockReturnValue(ok(good));
  const { result } = renderHook(() => useLiveSchedule());
  expect(result.current.status).toBe('loading');
  await act(async () => { await Promise.resolve(); await Promise.resolve(); });
  expect(result.current.status).toBe('live');
  expect(result.current.schedule?.fetched_at).toBe(good.fetched_at);
});

test('a bad or failed answer goes to the bundle straight away', async () => {
  mockFetch.mockReturnValue(Promise.resolve({ ok: false, json: () => Promise.resolve({}) }));
  const { result } = renderHook(() => useLiveSchedule());
  await act(async () => { await Promise.resolve(); await Promise.resolve(); });
  expect(result.current.status).toBe('bundle');
});

test('no answer in time -> bundle, and a late answer is not applied to this mount', async () => {
  let release!: (v: unknown) => void;
  mockFetch.mockReturnValue(new Promise((r) => { release = r; }));
  const { result } = renderHook(() => useLiveSchedule());
  await act(async () => { jest.advanceTimersByTime(LIVE_TIMEOUT_MS + 1); });
  expect(result.current.status).toBe('bundle');
  await act(async () => { release(await ok(good)); await Promise.resolve(); await Promise.resolve(); });
  expect(result.current.status).toBe('bundle');
});

test('a failed refresh keeps the live schedule already on screen', async () => {
  mockFetch.mockReturnValueOnce(ok(good));
  const { result } = renderHook(() => useLiveSchedule());
  await act(async () => { await Promise.resolve(); await Promise.resolve(); });
  expect(result.current.status).toBe('live');
  mockFetch.mockReturnValue(Promise.reject(new Error('down')));
  await act(async () => { jest.advanceTimersByTime(LIVE_REFRESH_MS + 1); await Promise.resolve(); await Promise.resolve(); });
  expect(result.current.status).toBe('live');
});
