'use client';
import Link from 'next/link';
import { usePolling } from '@/components/monitoring-provider';
import { Panel } from '@/components/ui';
import { isHostedApi, isPublicDemo } from '@/lib/runtime-mode';
type Outage = {
  id: number;
  origin: string;
  ranked: boolean;
  resolved: string | null;
  members: { time: string; service: string; key: string; status: string; objective?: string }[];
};
export default function Outages() {
  const live = !isHostedApi && !isPublicDemo;
  const { data, error, loading } = usePolling<{ items: Outage[] }>(live ? '/api/outages' : null);
  return (
    <>
      <Link href="/" className="text-link">
        ← Overview
      </Link>
      <h1>Outages</h1>
      {live && (
        <p>
          An outage opens when an SLO burn alert is firing and a directly connected service is also
          affected. Services without an SLO can join an outage but cannot start one.{' '}
          <Link className="text-link" href="/#slos">
            Set SLOs on the overview (admins)
          </Link>
        </p>
      )}
      {!live && <p>Outages require the full deployment.</p>}
      {loading && <p>Loading outages…</p>}
      {error && <p>{error}</p>}
      {data?.items.length === 0 && <p>No outages recorded.</p>}
      {data?.items.map((g) => (
        <article id={'outage-' + g.id} key={g.id}>
          <Panel
            title={'#' + g.id + ' · ' + (g.resolved ? 'Resolved' : 'Open')}
            description={
              'Probable origin · ' + g.origin + (g.ranked ? ' (ranker)' : ' (dependency timing)')
            }
          >
            <ol className="change-list">
              {g.members.map((m) => (
                <li key={m.key}>
                  <time>{m.time.replace('T', ' ')} UTC</time> · <strong>{m.service}</strong> ·{' '}
                  {m.objective || m.key} · {m.status}
                </li>
              ))}
              {g.resolved && <li>{g.resolved.replace('T', ' ')} UTC · Outage resolved</li>}
            </ol>
          </Panel>
        </article>
      ))}
    </>
  );
}
