'use client';
import { useAccount } from './session';
import { useState, type FormEvent } from 'react';
import { sessionFetch, sessionHeaders } from '@/lib/session';
import { apiUrl } from '@/lib/health';
import { isHostedApi, isPublicDemo } from '@/lib/runtime-mode';
import type { Incident } from '@/lib/monitoring';
import { usePolling } from './monitoring-provider';
import { Panel } from './ui';

const local = !isHostedApi && !isPublicDemo;
export function Resolution({ incident: i }: { incident: Incident }) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const canAct = useAccount()?.role !== 'viewer';
  if (!local) return null;
  const url = apiUrl + '/api/incidents/' + encodeURIComponent(i.id);
  const saved = i.feedback;
  const resolved = i.status === 'RESOLVED';
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    async function send(path: string, body: unknown) {
      const r = await sessionFetch(url + path, {
        method: path === '/status' ? 'PATCH' : 'POST',
        headers: sessionHeaders(),
        redirect: 'error',
        body: JSON.stringify(body),
      });
      if (!r.ok) throw Error();
    }
    setBusy(true);
    let began = false;
    try {
      if (saved) await send('/feedback/retry', {});
      else {
        const suspect = String(data.get('change'));
        const feedback = {
          root_cause_service: data.get('service'),
          category: data.get('category'),
          resolution: data.get('resolution'),
          prediction_rating: data.get('rating'),
          change_cause: Number(suspect) ? 'yes' : suspect,
          change_id: Number(suspect) || null,
          notes: data.get('notes'),
          action_items: String(data.get('actions'))
            .split('\n')
            .map((x) => x.trim())
            .filter(Boolean),
        };
        if (i.status === 'OPEN') {
          await send('/status', { status: 'INVESTIGATING' });
          began = true;
        }
        if (resolved) await send('/feedback', feedback);
        else await send('/status', { status: 'RESOLVED', feedback });
      }
      form.reset();
      setMessage(saved ? 'Publication retried. Refreshing status…' : 'Feedback saved.');
    } catch {
      setMessage(
        (began ? 'Marked investigating. ' : '') +
          'Request failed. Check permissions, current status and form values.',
      );
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="resolution">
      <a href={url + '/postmortem.md'} download>
        Download postmortem (.md)
      </a>
      {saved && (
        <p>
          Confirmed {saved.root_cause_service} · {saved.category} — {saved.resolution}
        </p>
      )}
      {canAct && (
        <div className="account-row">
          {(i.status === 'OPEN'
            ? ['INVESTIGATING']
            : resolved
              ? ['OPEN']
              : ['OPEN', 'RESOLVED']
          ).map((status) => (
            <button
              key={status}
              className="button secondary"
              disabled={busy}
              onClick={async () => {
                setBusy(true);
                try {
                  const r = await sessionFetch(url + '/status', {
                    method: 'PATCH',
                    headers: sessionHeaders(),
                    body: JSON.stringify({ status }),
                  });
                  setMessage(r.ok ? 'Status updated. Refreshing…' : 'Status change failed.');
                } catch {
                  setMessage('Status change failed.');
                } finally {
                  setBusy(false);
                }
              }}
            >
              {status === 'OPEN'
                ? 'Reopen'
                : status === 'RESOLVED'
                  ? 'Resolve without feedback'
                  : 'Acknowledge'}
            </button>
          ))}
        </div>
      )}
      {canAct && (!saved || (resolved && (!saved.indexed || !saved.exported))) && (
        <details>
          <summary>
            {saved
              ? 'Retry pending indexing or export'
              : resolved
                ? 'Add resolution feedback'
                : 'Resolve with feedback'}
          </summary>
          <form onSubmit={submit}>
            {!saved && (
              <>
                <label>
                  Confirmed service
                  <select name="service" required defaultValue="">
                    <option value="">Choose service</option>
                    {i.candidate_services?.map((s) => (
                      <option key={s}>{s}</option>
                    ))}
                  </select>
                </label>
                <label>
                  Category
                  <select name="category" required defaultValue="">
                    <option value="">Choose category</option>
                    {'config hardware database time conflict code dependency capacity network'
                      .split(' ')
                      .map((s) => (
                        <option key={s}>{s}</option>
                      ))}
                  </select>
                </label>
                <label>
                  Resolution
                  <textarea required name="resolution" maxLength={4000} />
                </label>
                {i.root_cause_prediction && (
                  <label>
                    Was the prediction correct?
                    <select name="rating" required defaultValue="">
                      <option value="">Choose rating</option>
                      <option>correct</option>
                      <option>partly</option>
                      <option>wrong</option>
                    </select>
                  </label>
                )}
                <label>
                  Did a suspect change cause it?
                  <select
                    name="change"
                    required
                    defaultValue={i.suspect_changes?.length ? '' : 'none'}
                  >
                    <option value="">Choose answer</option>
                    <option value="none">None assessed</option>
                    <option value="no">No</option>
                    {i.suspect_changes?.map((c) => (
                      <option key={c.id} value={c.id}>
                        Yes · {c.service} {c.version} ({c.label}) #{c.id}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  Notes
                  <textarea name="notes" maxLength={4000} />
                </label>
                <label>
                  Action items (up to 10 lines, 500 characters each)
                  <textarea name="actions" />
                </label>
              </>
            )}

            <button disabled={busy}>
              {busy
                ? 'Saving…'
                : saved
                  ? 'Retry'
                  : resolved
                    ? 'Save feedback'
                    : i.status === 'OPEN'
                      ? 'Mark investigating and resolve'
                      : 'Resolve incident'}
            </button>
          </form>
        </details>
      )}
      <p role="status">{message}</p>
    </section>
  );
}

type Stats = {
  feedback: number;
  hits: number;
  predictions: number;
  confirmed: number;
  likely: number;
};
function rate(n: number, d: number) {
  return d ? Math.round((100 * n) / d) + '% (' + n + '/' + d + ')' : '—';
}
export function FeedbackPanel() {
  const { data, error } = usePolling<{ total: Stats; days: (Stats & { date: string })[] }>(
    local ? '/api/feedback/summary' : null,
  );
  if (!local) return null;
  return (
    <Panel
      title="Resolution feedback"
      description="Exact top prediction matches and confirmed likely changes by resolution day (UTC)"
    >
      {error ? (
        <p>{error}</p>
      ) : !data?.total?.feedback ? (
        <p>No resolution feedback yet.</p>
      ) : (
        <div className="feedback-history">
          <table>
            <thead>
              <tr>
                <th>Day</th>
                <th>Top service accuracy</th>
                <th>Likely confirmed</th>
              </tr>
            </thead>
            <tbody>
              {[{ ...data.total, date: 'All days' }, ...data.days.slice().reverse()].map((d) => (
                <tr key={d.date}>
                  <th>{d.date}</th>
                  <td>{rate(d.hits, d.predictions)}</td>
                  <td>{rate(d.confirmed, d.likely)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Panel>
  );
}
