'use client';
import { useState } from 'react';
import Link from 'next/link';
import { ArrowUpRight } from 'lucide-react';
import { timestamp, label, type Change, type Incident, type Page } from '@/lib/monitoring';
import { isHostedApi, isPublicDemo } from '@/lib/runtime-mode';
import { usePolling } from './monitoring-provider';
import { Panel, EmptyState, ErrorMessage, LoadingState } from './ui';

function ChangeLink({ change, compact = false }: { change: Change; compact?: boolean }) {
  const title = (
    <>
      {change.service} · {label(change.kind.replaceAll('_', ' '))} {change.version}
    </>
  );
  if (change.url && /^https?:\/\//i.test(change.url))
    return (
      <a className="text-link" href={change.url} target="_blank" rel="noopener noreferrer">
        {title}
        <ArrowUpRight size={14} />
      </a>
    );
  return compact ? (
    <Link className="text-link" href="/changes">
      {title}
    </Link>
  ) : (
    <strong>{title}</strong>
  );
}

export function SuspectChanges({ incident }: { incident: Incident }) {
  const changes = incident.suspect_changes;
  if (!changes?.length) return null;
  const top = incident.root_cause_prediction?.services[0]?.service_name;
  return (
    <section aria-label="Suspect changes">
      <h3>Suspect changes</h3>
      <small>Timing alone does not establish cause. Verify each change against the errors.</small>
      <ol className="change-list">
        {changes.map((change) => {
          const minutes = Math.floor(
            (Date.parse(incident.first_seen) - Date.parse(change.timestamp)) / 60000,
          );
          return (
            <li key={change.id}>
              <strong>
                {label(change.label)} · {change.score}/100
              </strong>
              <br />
              Started {minutes} {minutes === 1 ? 'minute' : 'minutes'} after{' '}
              <ChangeLink change={change} compact />
              {change.prior_errors >= 3 && (
                <p>
                  {change.prior_errors} errors were already recorded in the minute before this
                  change.
                </p>
              )}
              {change.label === 'likely' && change.service === top && (
                <p>
                  Consider rolling back this change after verifying the evidence. It affects the
                  top-ranked service.
                </p>
              )}
            </li>
          );
        })}
      </ol>
    </section>
  );
}

export function ChangesPage() {
  const [page, setPage] = useState(1);
  const disabled = isHostedApi || isPublicDemo;
  const result = usePolling<Page<Change>>(
    disabled ? null : `/api/changes?page=${page}&page_size=25`,
  );
  if (disabled)
    return (
      <EmptyState
        title="Changes unavailable"
        description="The change timeline requires the full OpsGuard API."
      />
    );
  return (
    <Panel title="Change timeline" description="Newest first · All services">
      {result.loading && <LoadingState label="Loading changes…" />}
      {result.error && <ErrorMessage message={result.error} />}
      {result.data && (
        <>
          {result.data.items.length ? (
            <ol className="change-list">
              {result.data.items.map((change) => (
                <li key={change.id}>
                  <time dateTime={change.timestamp}>{timestamp(change.timestamp)}</time>
                  <ChangeLink change={change} />
                  {change.description && <p>{change.description}</p>}
                  <small>
                    {[change.source, change.author, change.commit_sha?.slice(0, 12)]
                      .filter(Boolean)
                      .join(' · ')}
                  </small>
                </li>
              ))}
            </ol>
          ) : (
            <EmptyState
              title="No recorded changes"
              description="Connect a GitHub webhook or submit a deployment to the changes API."
            />
          )}
          <div className="table-footer">
            <button disabled={page === 1} onClick={() => setPage(page - 1)}>
              Previous
            </button>
            <span>
              Page {page} · {result.data.total} changes
            </span>
            <button disabled={page * 25 >= result.data.total} onClick={() => setPage(page + 1)}>
              Next
            </button>
          </div>
        </>
      )}
    </Panel>
  );
}
