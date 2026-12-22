// @vitest-environment jsdom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { expect, it, vi } from 'vitest';
import { Notifications } from './notifications';

it('renders masked channels, edits routes and queues a test without reposting secrets', async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const host = document.createElement('div');
  const root = createRoot(host);
  const channel = {
    id: 7,
    name: 'Billing',
    kind: 'slack',
    enabled: true,
    rules: [{ kinds: [], objectives: [], services: [] }],
    hints: { endpoint: 'abcd' },
    paused_until: '2030-05-01T10:12:34+00:00',
  };
  const fetcher = vi.fn<(url: string, init?: RequestInit) => Promise<Partial<Response>>>(
    async () => ({
      ok: true,
      json: async () => ({
        channels: [channel],
        deliveries: [
          {
            notification_id: 15,
            page_key: 'alert:5',
            channel_id: 7,
            action: 'open',
            status: 'dead',
            last_error: 'HTTP 500',
            attempts: 4,
            entity_id: 5,
            kind: 'alert',
          },
        ],
      }),
    }),
  );
  vi.stubGlobal('fetch', fetcher);
  try {
    await act(async () => root.render(<Notifications />));
    expect(host.textContent).toContain('HTTP 500');
    expect(host.textContent?.match(/Paused until 2030-05-01 10:12:34 UTC/g)).toHaveLength(2);
    expect(host.textContent).toContain('PagerDuty key alert:5');
    const form = host.querySelector('form')!;
    expect(form.querySelector<HTMLInputElement>('input[type=password]')!.placeholder).toContain(
      'abcd',
    );
    const kind = form.querySelector<HTMLSelectElement>('[aria-label="Notification kind"]')!;
    await act(async () => {
      kind.value = 'outage';
      kind.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await act(async () => form.requestSubmit());
    const update = fetcher.mock.calls.at(-1)![1]!;
    expect(update.method).toBe('PATCH');
    expect(JSON.parse(String(update.body))).toEqual({
      name: 'Billing',
      enabled: true,
      rules: [{ kinds: ['outage'], services: [], objectives: [] }],
    });
    await act(async () =>
      Array.from(form.querySelectorAll('button'))
        .find((b) => b.textContent === 'Send test')!
        .click(),
    );
    expect(fetcher.mock.calls.at(-1)![0]).toMatch(/channels\/7\/test$/);
  } finally {
    await act(async () => root.unmount());
    vi.unstubAllGlobals();
  }
});
