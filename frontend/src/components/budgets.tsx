'use client';
import Link from 'next/link';
import { useState } from 'react';
import { apiUrl } from '@/lib/health';
import { sessionFetch, sessionHeaders } from '@/lib/session';
import { usePolling } from './monitoring-provider';
import { useAccount } from './session';
import { Panel } from './ui';

const fields = {
  availability: 'Availability %',
  latency_ms: 'p95 limit (ms)',
  latency_target: 'Latency target %',
};
type Targets = Record<keyof typeof fields, number> & { min_requests?: number | null };
type Signal = { remaining: number | null; rates: (number | null)[] };
type Item = { service: string; targets: Targets | null; availability?: Signal; latency?: Signal };

function Editor({ item }: { item: Item }) {
  const [message, setMessage] = useState('');
  return (
    <form
      className="account-row"
      onSubmit={async (e) => {
        e.preventDefault();
        const body = Object.fromEntries(new FormData(e.currentTarget));
        setMessage('Saving…');
        try {
          const response = await sessionFetch(apiUrl + '/api/slos/' + item.service, {
            method: 'PUT',
            headers: sessionHeaders(),
            body: JSON.stringify({ ...body, min_requests: body.min_requests || null }),
          });
          setMessage(response.ok ? 'Saved' : 'Could not save. Check targets and permissions.');
        } catch {
          setMessage('Unable to reach OpsGuard.');
        }
      }}
    >
      {Object.entries(fields).map(([key, title]) => (
        <label key={key}>
          {title}
          <input
            required
            name={key}
            type="number"
            min="0.000001"
            max={key === 'latency_ms' ? undefined : 99.999999}
            step="any"
            defaultValue={item.targets?.[key as keyof typeof fields]}
          />
        </label>
      ))}
      <label>
        Minimum requests per window
        <input
          name="min_requests"
          type="number"
          min="1"
          max="2147483647"
          step="1"
          placeholder="Use server default"
          defaultValue={item.targets?.min_requests ?? ''}
        />
      </label>
      <button>Save targets</button>
      <span role="status">{message}</span>
    </form>
  );
}

export function Budgets() {
  const admin = useAccount()?.role === 'admin';
  const { data, error } = usePolling<{ items: Item[]; windows: number[] }>('/api/slos');
  return (
    <Panel
      id="slos"
      title="Error budgets"
      description="Remaining over seven days of available data · Burn rates by window"
      action={
        <Link className="text-link" href="/outages">
          Outages →
        </Link>
      }
    >
      {error && <p>{error}</p>}
      {data?.items?.map((item) => (
        <section className="account-row" key={item.service}>
          <strong>
            {item.service}
            {item.targets?.min_requests != null && (
              <small> · Minimum {item.targets.min_requests} requests</small>
            )}
          </strong>
          {item.targets ? (
            (['availability', 'latency'] as const).map((key) => {
              const signal = item[key];
              return (
                <div key={key}>
                  {key === 'availability'
                    ? 'Availability ' + item.targets?.availability + '%'
                    : 'p95 < ' +
                      item.targets?.latency_ms +
                      ' ms · ' +
                      item.targets?.latency_target +
                      '%'}
                  <br />
                  <strong>
                    {signal?.remaining == null
                      ? 'No samples'
                      : signal.remaining.toFixed(1) + '% remaining'}
                  </strong>
                  <br />
                  <small>
                    {signal?.rates
                      .map(
                        (value, i) =>
                          data.windows[i] / 60 +
                          'm ' +
                          (value == null ? '—' : value.toFixed(2) + '×'),
                      )
                      .join(' · ')}
                  </small>
                </div>
              );
            })
          ) : (
            <span>No targets set</span>
          )}
          {admin && (
            <details>
              <summary>Edit SLO</summary>
              <Editor item={item} />
            </details>
          )}
        </section>
      ))}
    </Panel>
  );
}
