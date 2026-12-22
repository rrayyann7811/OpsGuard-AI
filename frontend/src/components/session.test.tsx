// @vitest-environment jsdom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { expect, it, vi } from 'vitest';
import { SessionGate, AccountLinks } from './session';
import { sessionHeaders } from '@/lib/session';
import OpsHealth from '@/app/ops-health/page';
it('gates the workspace, loads viewer health and drops the session on expiry', async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const host = document.createElement('div');
  const root = createRoot(host);
  const account = { email: 'viewer@example.org', role: 'viewer', csrf: 'session-value' };
  const requests = vi
    .fn()
    .mockResolvedValueOnce({ ok: false, status: 401 })
    .mockResolvedValueOnce({ ok: false, status: 429, headers: new Headers({ 'Retry-After': '8' }) })
    .mockResolvedValueOnce({ ok: true, json: async () => account })
    .mockResolvedValueOnce({ ok: true, json: async () => account })
    .mockResolvedValue({
      ok: true,
      json: async () => ({
        acknowledge_seconds: 10,
        resolve_seconds: 120,
        events_per_incident: 2,
        incidents_per_day: { '2026-12-01': 1 },
        ingest: { queue_depth: 7, dropped: 0 },
        feedback: { accuracy: 0.75, hits: 3, predictions: 4 },
      }),
    });
  vi.stubGlobal('fetch', requests);
  try {
    await act(async () =>
      root.render(
        <SessionGate>
          <AccountLinks />
          <OpsHealth />
        </SessionGate>,
      ),
    );
    expect(host.textContent).toContain('Sign in');
    expect(host.textContent).not.toContain('Ingest queue');
    await act(async () => {
      host
        .querySelector('form')!
        .dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    expect(host.textContent).toContain('Retry in 8 seconds');
    await act(async () => {
      host
        .querySelector('form')!
        .dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    expect(requests.mock.calls[1][1]).toMatchObject({
      credentials: 'include',
      headers: { 'X-CSRF-Token': 'login' },
    });
    expect(sessionHeaders()['X-CSRF-Token']).toBe(account.csrf);
    expect(host.textContent).toContain('75.0%');
    expect(host.textContent).toContain('7 waiting');
    expect(host.textContent).not.toContain('Administration');
    await act(async () => {
      window.dispatchEvent(new Event('session-expired'));
    });
    expect(host.textContent).toContain('Sign in');
    expect(sessionHeaders()['X-CSRF-Token']).toBe('');
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});
