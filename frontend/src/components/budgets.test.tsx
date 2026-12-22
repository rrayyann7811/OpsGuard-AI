// @vitest-environment jsdom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { expect, it, vi } from 'vitest';
import { AccountContext } from './session';
import { Budgets } from './budgets';
import Outages from '@/app/outages/page';

it('shows budgets and timelines to viewers and allows admin edits', async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const host = document.createElement('div');
  const root = createRoot(host);
  const signal = { remaining: 75, rates: [2, 1, 1, 1] };
  const budget = {
    service: 'checkout',
    targets: { availability: 99, latency_ms: 500, latency_target: 99, min_requests: 10 },
    availability: signal,
    latency: signal,
  };
  const fetcher = vi.fn(async (url: string) => ({
    ok: true,
    json: async () =>
      url.endsWith('/outages')
        ? {
            items: [
              {
                id: 1,
                origin: 'checkout',
                members: [
                  {
                    key: 'incident:123',
                    service: 'checkout',
                    time: '2026-12-01T10:00',
                    status: 'OPEN',
                  },
                ],
              },
            ],
          }
        : { items: [budget], windows: [3600, 300, 21600, 1800] },
  }));
  vi.stubGlobal('fetch', fetcher);
  const render = (role: 'admin' | 'viewer') => (
    <AccountContext.Provider value={{ role, email: 'test@example.org', csrf: 'token' }}>
      <Budgets />
      <Outages />
    </AccountContext.Provider>
  );
  try {
    await act(async () => root.render(render('viewer')));
    expect(host.textContent).toContain('75.0% remaining');
    expect(host.textContent).toContain('Minimum 10 requests');
    expect(host.textContent).toContain('incident:123');
    expect(host.textContent).toContain(
      'Services without an SLO can join an outage but cannot start one',
    );
    expect(host.querySelector('a[href="/#slos"]')).not.toBeNull();
    expect(host.querySelector('#slos')).not.toBeNull();
    expect(host.querySelector('form')).toBeNull();
    await act(async () => root.render(render('admin')));
    const minimum = host.querySelector<HTMLInputElement>('input[name="min_requests"]')!;
    expect(minimum.value).toBe('10');
    minimum.value = '';
    await act(async () => host.querySelector('form')!.requestSubmit());
    expect(fetcher).toHaveBeenCalledWith(
      expect.stringContaining('/api/slos/checkout'),
      expect.objectContaining({
        method: 'PUT',
        body: expect.stringContaining('"min_requests":null'),
      }),
    );
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});
