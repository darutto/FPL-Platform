/** /api/fpl-fixtures-fdr: reads FPL uncached, trims, stamps the fetch time, caches only at the edge for 30 min. */
const mockFetch = jest.fn<Promise<Response>, [RequestInfo | URL, RequestInit?]>();
(global as unknown as Record<string, unknown>).fetch = mockFetch;

describe('/api/fpl-fixtures-fdr', () => {
  beforeEach(() => mockFetch.mockReset());

  test('fetches fixtures/ only, with no-store, and returns the fetch time', async () => {
    mockFetch.mockResolvedValueOnce(new Response(JSON.stringify([
      { event: 16, team_h: 1, team_a: 2, team_h_difficulty: 3, team_a_difficulty: 4, started: false, id: 9, kickoff_time: 'x', stats: [] },
      { event: null, team_h: 3, team_a: 4, team_h_difficulty: 2, team_a_difficulty: 2, started: null },
    ])));
    const { GET } = await import('../app/api/fpl-fixtures-fdr/route');
    const res = await GET();
    expect(mockFetch).toHaveBeenCalledTimes(1);
    const [url, init] = mockFetch.mock.calls[0];
    expect(String(url)).toBe('https://fantasy.premierleague.com/api/fixtures/');
    expect(init?.cache).toBe('no-store');
    const body = await res.json();
    expect(Number.isNaN(Date.parse(body.fetched_at))).toBe(false);
    expect(body.fixtures).toEqual([
      { event: 16, team_h: 1, team_a: 2, team_h_difficulty: 3, team_a_difficulty: 4, started: false },
      { event: null, team_h: 3, team_a: 4, team_h_difficulty: 2, team_a_difficulty: 2, started: false },
    ]);
  });

  test('the response is cached at most 30 minutes and never served stale', async () => {
    mockFetch.mockResolvedValueOnce(new Response(JSON.stringify([{ event: 1, team_h: 1, team_a: 2, team_h_difficulty: 3, team_a_difficulty: 3, started: false }])));
    const { GET } = await import('../app/api/fpl-fixtures-fdr/route');
    const cc = (await GET()).headers.get('Cache-Control') ?? '';
    expect(cc).toContain('s-maxage=1800');
    expect(cc).toContain('max-age=0');
    expect(cc).not.toMatch(/stale-while-revalidate|stale-if-error/);
  });

  test('FPL failing is a 502, not a cached empty answer', async () => {
    mockFetch.mockResolvedValueOnce(new Response('nope', { status: 500 }));
    const { GET } = await import('../app/api/fpl-fixtures-fdr/route');
    expect((await GET()).status).toBe(502);
    mockFetch.mockRejectedValueOnce(new Error('down'));
    expect((await GET()).status).toBe(502);
  });
});
