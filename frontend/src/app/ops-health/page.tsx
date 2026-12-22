'use client';
import { Activity, AlarmClock, CheckCheck, Layers, Target } from 'lucide-react';
import { usePolling } from '@/components/monitoring-provider';
import { useAccount } from '@/components/session';
import { Panel, StatCard, LoadingState } from '@/components/ui';

type Health = {
  acknowledge_seconds: number | null;
  resolve_seconds: number | null;
  events_per_incident: number | null;
  incidents_per_day: Record<string, number>;
  ingest: {
    queue_depth: number;
    dropped: number;
    accepted: number;
    written: number;
    duplicates: number;
    last_batch_ms: number;
  };
  feedback: { accuracy: number | null; predictions: number; hits: number };
};
function duration(s: number | null) {
  if (s === null) return '—';
  return s < 60
    ? Math.round(s) + 's'
    : s < 3600
      ? (s / 60).toFixed(1) + 'm'
      : (s / 3600).toFixed(1) + 'h';
}
export default function OpsHealth() {
  const user = useAccount();
  const { data: h, error } = usePolling<Health>(user ? '/api/ops-health' : null);
  if (!user) return null;
  if (error) return <p role="alert">{error}</p>;
  if (!h) return <LoadingState />;
  const days = Object.entries(h.incidents_per_day);
  const peak = Math.max(1, ...Object.values(h.incidents_per_day));
  const q = h.ingest;
  return (
    <div className="account-stack">
      <div className="ops-grid">
        <StatCard
          label="Time to acknowledge"
          icon={<AlarmClock />}
          value={duration(h.acknowledge_seconds)}
          detail="Mean to first investigation status"
        />
        <StatCard
          label="Time to resolve"
          icon={<CheckCheck />}
          value={duration(h.resolve_seconds)}
          detail="Mean to first resolution"
        />
        <StatCard
          label="Noise ratio"
          icon={<Layers />}
          value={h.events_per_incident?.toFixed(2) ?? '—'}
          detail="Events per incident, all time"
        />
        <StatCard
          label="Root-cause accuracy"
          icon={<Target />}
          value={h.feedback.accuracy === null ? '—' : (100 * h.feedback.accuracy).toFixed(1) + '%'}
          detail={
            h.feedback.hits + ' correct of ' + h.feedback.predictions + ' reviewed predictions'
          }
        />
      </div>
      <Panel title="Incidents per day" description="Last 30 days · UTC · includes today">
        <div className="ops-days">
          {days.map(([day, n]) => (
            <div key={day} title={day + ' · ' + n} aria-label={day + ' · ' + n}>
              <strong>{n}</strong>
              <span style={{ height: Math.max(1, (118 * n) / peak) }} />
              <small>{day.slice(8)}</small>
            </div>
          ))}
        </div>
      </Panel>
      <Panel
        title="Ingest queue"
        description="Since backend startup · refreshed every five seconds"
      >
        <div className="account-row">
          <Activity size={18} />
          <strong>{q.queue_depth} waiting</strong>
          <span>{q.accepted} accepted</span>
          <span>{q.written} written</span>
          <span>{q.duplicates} duplicates</span>
          <strong style={{ color: q.dropped ? '#ff937e' : 'var(--teal)' }}>
            {q.dropped} dropped
          </strong>
          <span>{q.last_batch_ms} ms last batch</span>
        </div>
      </Panel>
      <p className="muted">
        Response times start when OpsGuard creates the incident. Only recorded transitions count. A
        dash means there are no observations yet.
      </p>
    </div>
  );
}
