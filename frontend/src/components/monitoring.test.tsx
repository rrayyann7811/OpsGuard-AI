// @vitest-environment jsdom
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { FeedbackPanel, Resolution } from './feedback';
import type { Incident } from '../lib/monitoring';
import { ChangesPage } from './changes-page';
import { IncidentDetails, IncidentTable } from './incident-table';
import { MonitoringProvider, MonitoringNotice } from './monitoring-provider';
import { SeverityChart, ServiceIncidentSummary } from './charts';
import { ServiceCards } from './service-cards';
import { incidentPath } from '../lib/monitoring';

const incident = {
  id: 'incident-1',
  title: 'PaymentFailure: payment-service',
  service_name: 'payment-service',
  severity: 'high',
  status: 'OPEN',
  occurrence_count: 2,
  template: 'processor rejected <id>',
  recurrence_of: 'prior',
  first_seen: '2026-11-14T10:00:00Z',
  last_seen: '2026-11-14T10:01:00Z',
  endpoint: '/payments',
  http_status: 502,
  error_message: 'Processor rejected payment',
  stack_trace: 'at process (app.js:10)',
};
const event = {
  event_id: 'event-1',
  request_id: 'request-1',
  timestamp: incident.last_seen,
  error_message: incident.error_message,
  stack_trace: incident.stack_trace,
  http_status: 502,
  duration_ms: 2,
};
let host: HTMLDivElement, root: Root;
let requests: string[];
async function flush() {
  await act(async () => {
    await Promise.resolve();
  });
}
function mockApi() {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      requests.push(url);
      if (url.includes('/summary'))
        return {
          ok: true,
          json: async () => ({
            active: 1,
            critical: 0,
            total: 1,
            resolved: 0,
            by_severity: { high: 1 },
            history: [],
          }),
        };
      if (url.endsWith('/services'))
        return {
          ok: true,
          json: async () => ({
            items: [
              {
                service_name: 'payment-service',
                status: 'Healthy',
                available: true,
                last_attempt: incident.last_seen,
                last_success: incident.last_seen,
                latency_ms: 12,
                consecutive_failures: 0,
                failure_reason: null,
              },
            ],
          }),
        };
      if (url.includes('/events?'))
        return { ok: true, json: async () => ({ items: [event], total: 1 }) };
      if (url.endsWith('/incident-1')) return { ok: true, json: async () => ({ incident }) };
      return { ok: true, json: async () => ({ items: [incident], total: 1 }) };
    }),
  );
}
beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.useFakeTimers();
  requests = [];
  host = document.createElement('div');
  document.body.append(host);
  root = createRoot(host);
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true;
  };
  HTMLDialogElement.prototype.close = function () {
    this.open = false;
    this.dispatchEvent(new Event('close'));
  };
  mockApi();
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});
describe('live incident experience', () => {
  it('renders persisted list, severity/status/service filters and details', async () => {
    await act(async () =>
      root.render(
        <MonitoringProvider>
          <IncidentTable />
        </MonitoringProvider>,
      ),
    );
    await flush();
    expect(host.textContent).toContain(incident.title);
    expect(host.textContent).toContain('2');
    expect(host.textContent).toContain('First: 2026-11-14 10:00:00 UTC');
    expect(host.textContent).toContain('Latest: 2026-11-14 10:01:00 UTC');
    const severity = host.querySelector('[aria-label="Filter severity"]') as HTMLSelectElement;
    await act(async () => {
      severity.value = 'high';
      severity.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await flush();
    expect(requests.at(-1)).toContain('severity=high');
    const status = host.querySelector('[aria-label="Filter status"]') as HTMLSelectElement;
    await act(async () => {
      status.value = 'OPEN';
      status.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await flush();
    expect(requests.at(-1)).toContain('status=OPEN');
    const service = host.querySelector('[aria-label="Filter service"]') as HTMLSelectElement;
    await act(async () => {
      service.value = 'payment-service';
      service.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await flush();
    expect(requests.at(-1)).toContain('service=payment-service');
    await act(async () =>
      (host.querySelector('[aria-label="Inspect incident-1"]') as HTMLButtonElement).click(),
    );
    await flush();
    expect(host.querySelector('dialog')?.open).toBe(true);
    expect(host.textContent).toContain('request-1');
    expect(host.textContent).toContain(incident.template);
    expect(host.querySelector('a[href*=prior]')).toBeTruthy();
    expect(host.textContent).toContain('at process (app.js:10)');
    expect(host.textContent).toContain('Occurrences: 2');
  });
  it('encodes combined search filters safely', () => {
    const params = new URLSearchParams(
      incidentPath({
        query: 'payment & error',
        severity: 'high',
        status: 'OPEN',
        service: 'payment-service',
        page: 2,
      }).split('?')[1],
    );
    expect(params.get('search')).toBe('payment & error');
    expect(params.get('page')).toBe('2');
  });
  it('shows loading and empty states without sample records', async () => {
    let resolve!: (value: unknown) => void;
    vi.stubGlobal(
      'fetch',
      vi.fn(
        () =>
          new Promise((r) => {
            resolve = r;
          }),
      ),
    );
    await act(async () => root.render(<IncidentTable />));
    expect(host.textContent).toContain('Loading persisted incidents');
    await act(async () => resolve({ ok: true, json: async () => ({ items: [], total: 0 }) }));
    await flush();
    expect(host.textContent).toContain('No matching incidents');
    expect(host.textContent).not.toContain('INC-1042');
  });
  it('shows backend offline state and recovers on bounded polling', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        throw new Error('offline');
      }),
    );
    await act(async () => root.render(<IncidentTable />));
    await flush();
    expect(host.textContent).toContain('offline');
    expect(vi.getTimerCount()).toBe(1);
    mockApi();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10000);
    });
    await flush();
    expect(host.textContent).toContain(incident.title);
    expect(host.textContent).not.toContain('offline');
  });
  it('polls without refresh and cleans timers when unmounted', async () => {
    await act(async () => root.render(<IncidentTable />));
    await flush();
    expect(requests.length).toBe(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(requests.length).toBe(2);
    await act(async () => root.render(null));
    expect(vi.getTimerCount()).toBe(0);
  });
  it('renders real service health without uptime claims', async () => {
    await act(async () =>
      root.render(
        <MonitoringProvider>
          <MonitoringNotice />
          <ServiceCards />
        </MonitoringProvider>,
      ),
    );
    await flush();
    expect(host.textContent).toContain('payment-service');
    expect(host.textContent).toContain('Healthy');
    expect(host.textContent).toContain('12 ms');
    expect(host.textContent).not.toContain('99.');
    expect(host.textContent).toContain('Live local monitoring');
  });
  it('details expose actual evidence and paginated event history', async () => {
    await act(async () => root.render(<IncidentDetails id="incident-1" />));
    await flush();
    expect(host.textContent).not.toContain('Predicted root cause');
    expect(host.textContent).toContain('Event event-1');
    expect(host.textContent).toContain('HTTP 502');
    expect(host.textContent).toContain('AI reports are read-only hypotheses');
  });
});

it('debounces search input before sending backend filters', async () => {
  await act(async () => root.render(<IncidentTable />));
  await flush();
  const input = host.querySelector('[aria-label="Search incidents"]') as HTMLInputElement;
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(
      input,
      'payment error',
    );
    input.dispatchEvent(new Event('input', { bubbles: true }));
  });
  expect(requests).toHaveLength(1);
  await act(async () => {
    await vi.advanceTimersByTimeAsync(300);
  });
  expect(requests.at(-1)).toContain('search=payment+error');
});

it('shows detail errors and cleans both detail timers', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => {
      throw new Error('offline');
    }),
  );
  await act(async () => root.render(<IncidentDetails id="incident-1" />));
  await flush();
  expect(host.textContent).toContain('offline');
  expect(vi.getTimerCount()).toBe(2);
  await act(async () => root.render(null));
  expect(vi.getTimerCount()).toBe(0);
});

it('opens the incident list with the selected service from a service-directory link', async () => {
  window.history.replaceState({}, '', '/incidents?service=payment-service');
  try {
    await act(async () =>
      root.render(
        <MonitoringProvider>
          <IncidentTable />
        </MonitoringProvider>,
      ),
    );
    await flush();
    expect((host.querySelector('[aria-label="Filter service"]') as HTMLSelectElement).value).toBe(
      'payment-service',
    );
    expect(requests.at(-1)).toContain('service=payment-service');
  } finally {
    window.history.replaceState({}, '', '/');
  }
});

it('shows a genuine zero-data severity state and service incident summary', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => ({
      ok: true,
      json: async () =>
        url.endsWith('/services')
          ? {
              items: [
                {
                  service_name: 'payment-service',
                  incident_summary: { active: 0, resolved: 0, total: 0 },
                },
              ],
            }
          : {
              by_severity: { high: 0 },
              history: [],
              total: 0,
              active: 0,
              critical: 0,
              resolved: 0,
            },
    })),
  );
  await act(async () =>
    root.render(
      <MonitoringProvider>
        <SeverityChart />
        <ServiceIncidentSummary />
      </MonitoringProvider>,
    ),
  );
  await flush();
  expect(host.textContent).toContain('No incidents yet');
  expect(host.textContent).toContain('failed health checks alone do not create incident records');
  expect(host.querySelector('tbody tr')?.textContent).toBe('payment-service000');
});

it('renders non-HTTP events and registered services', async () => {
  vi.stubGlobal('fetch', async (url: string) => ({
    ok: true,
    json: async () => {
      if (url.endsWith('/services')) return { items: [{ service_name: 'hdfs' }] };
      if (url.includes('/events?'))
        return {
          items: [
            {
              event_id: 'log',
              schema_version: '2',
              source: 'syslog',
              level: 'FATAL',
              count: 42,
              attributes: { node: 'hdfs-node' },
              timestamp: incident.last_seen,
              error_message: 'disk failed',
            },
          ],
          total: 1,
        };
      if (url.endsWith('/incident-1'))
        return { incident: { ...incident, http_status: null, endpoint: null } };
      return { items: [], total: 0 };
    },
  }));
  await act(async () =>
    root.render(
      <MonitoringProvider>
        <IncidentTable />
        <IncidentDetails id="incident-1" />
      </MonitoringProvider>,
    ),
  );
  await flush();
  expect(host.querySelector('option[value="hdfs"]')).toBeTruthy();
  expect(host.textContent).toContain('syslog · FATAL · Count 42');
  expect(host.textContent).toContain('hdfs-node');
  expect(host.textContent).not.toContain('HTTP ');
  expect(host.textContent).not.toContain('Request ');
});

it.each([
  ['events_only', 'recent error events only'],
  ['events_and_metrics', 'error events and request metrics'],
])(
  'labels ranked root cause predictions and category confidence for %s',
  async (evidence, description) => {
    const predicted = {
      ...incident,
      root_cause_prediction: {
        label: 'predicted',
        evidence,
        services: ['order-service', 'payment-service', 'user-service'].map((service_name, i) => ({
          service_name,
          confidence: 0.8 - i * 0.3,
        })),
        category: 'network',
        confidence: 0.72,
      },
    };
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => ({
        ok: true,
        json: async () =>
          url.endsWith('/incident-1') ? { incident: predicted } : { items: [], total: 0 },
      })),
    );
    await act(async () => root.render(<IncidentDetails id="incident-1" />));
    await flush();
    const section = host.querySelector('[aria-label="Predicted root cause"]')!;
    expect(section.textContent).toContain(description);
    expect(section.textContent).toMatch(/network.*72% confidence/i);
    expect([...section.querySelectorAll('li')].map((el) => el.textContent)).toEqual([
      'order-service · 80% confidence',
      'payment-service · 50% confidence',
      'user-service · 20% confidence',
    ]);
  },
);

const change = {
  id: 1,
  service: 'order-service',
  version: 'v15',
  kind: 'deploy',
  source: 'github',
  author: 'ops',
  description: 'New checkout',
  timestamp: '2026-11-14T09:55:00Z',
  url: 'https://example.org/releases/15',
};
it('links suspects and only suggests review for the top-ranked service', async () => {
  const current = {
    ...incident,
    suspect_changes: [
      { ...change, label: 'likely', score: 100 },
      { ...change, id: 2, service: 'payment-service', label: 'likely', score: 80 },
      { ...change, id: 3, label: 'possible', score: 50, prior_errors: 4 },
    ],
    root_cause_prediction: {
      category: 'network',
      confidence: 0.6,
      services: [{ service_name: 'order-service', confidence: 0.9 }],
    },
  };
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => ({
      ok: true,
      json: async () =>
        url.endsWith('/incident-1') ? { incident: current } : { items: [], total: 0 },
    })),
  );
  await act(async () => root.render(<IncidentDetails id="incident-1" />));
  await flush();
  const items = host.querySelectorAll('[aria-label="Suspect changes"] li');
  expect(items[0].textContent).toContain('Started 5 minutes after');
  expect(items[0].querySelector('a')?.href).toBe(change.url);
  expect(items[0].textContent).toContain('Consider rolling back');
  expect(items[1].textContent).not.toContain('Consider rolling back');
  expect(items[2].textContent).toContain('Possible · 50/100');
  expect(items[2].textContent).toContain('4 errors');
  expect(items[2].textContent).not.toContain('Consider rolling back');
});
it('renders a timeline of recorded changes', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => ({ ok: true, json: async () => ({ items: [change], total: 1 }) })),
  );
  await act(async () => root.render(<ChangesPage />));
  await flush();
  expect(host.textContent).toContain('New checkout');
  expect(host.querySelector('time')?.dateTime).toBe(change.timestamp);
});

it('submits confirmed feedback with session CSRF protection and links the draft', async () => {
  const request = vi.fn().mockResolvedValue({ ok: true });
  vi.stubGlobal('fetch', request);
  await act(async () =>
    root.render(
      <Resolution
        incident={{ ...incident, candidate_services: ['payment-service'] } as unknown as Incident}
      />,
    ),
  );
  expect(host.querySelector('a')?.href).toContain('/incident-1/postmortem.md');
  const form = host.querySelector('form')!;
  for (const [field, value] of Object.entries({
    service: 'payment-service',
    category: 'config',
    resolution: 'Reverted',
  }))
    (form.elements.namedItem(field) as HTMLInputElement).value = value;
  await act(async () => {
    form.requestSubmit();
  });
  expect(request).toHaveBeenCalledTimes(2);
  const options = request.mock.calls[1][1];
  expect(options.headers.Authorization).toBeUndefined();
  expect(options.headers).toHaveProperty('X-CSRF-Token');
  expect(JSON.parse(options.body)).toMatchObject({
    status: 'RESOLVED',
    feedback: {
      root_cause_service: 'payment-service',
      change_cause: 'none',
      resolution: 'Reverted',
    },
  });
  expect(form.elements.namedItem('token')).toBeNull();
});
it('reports daily accuracy and likely change confirmations', async () => {
  const total = { feedback: 4, hits: 2, predictions: 4, confirmed: 1, likely: 4 };
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ total, days: [{ date: '2026-12-20', ...total }] }),
    }),
  );
  await act(async () => root.render(<FeedbackPanel />));
  expect(host.textContent).toContain('2026-12-20');
  expect(host.textContent).toContain('50% (2/4)');
  expect(host.textContent).toContain('25% (1/4)');
});
