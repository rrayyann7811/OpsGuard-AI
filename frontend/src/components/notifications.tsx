'use client';
import { useState, type FormEvent } from 'react';
import { apiUrl } from '@/lib/health';
import { sessionFetch, sessionHeaders } from '@/lib/session';
import { Panel } from './ui';
import { usePolling } from './monitoring-provider';

const labels = {
  slack: 'Slack',
  teams: 'Teams Workflows',
  pagerduty: 'PagerDuty',
  webhook: 'Signed webhook',
};
type Kind = keyof typeof labels;
type Rule = { kinds: string[]; objectives: string[]; services: string[] };
type Channel = {
  id: number;
  name: string;
  kind: Kind;
  enabled: boolean;
  paused_until: string | null;
  rules: Rule[];
  hints: { endpoint?: string; secret?: string };
};
type Delivery = {
  notification_id: number;
  page_key: string | null;
  channel_id: number;
  kind: string;
  entity_id: number;
  action: string;
  status: string;
  attempts: number;
  last_error: string | null;
  next_at: string;
  sent_at: string | null;
};
const all = (): Rule => ({ kinds: [], objectives: [], services: [] });
function defaults(kind: Kind) {
  return kind === 'pagerduty'
    ? [
        { ...all(), kinds: ['outage'] },
        { ...all(), kinds: ['alert'], objectives: ['availability'] },
      ]
    : [all()];
}
async function send(path: string, method: string, data: object) {
  const response = await sessionFetch(apiUrl + '/api/admin/channels' + path, {
    method,
    headers: sessionHeaders(),
    body: JSON.stringify(data),
  });
  if (!response.ok) throw Error();
}
function ChannelForm({ channel }: { channel?: Channel }) {
  const [kind, setKind] = useState<Kind>(channel?.kind ?? 'slack');
  const [rules, setRules] = useState(channel?.rules ?? defaults(kind));
  const [status, setStatus] = useState('');
  const [busy, setBusy] = useState(false);
  function change(index: number, part: Partial<Rule>) {
    setRules(rules.map((rule, i) => (i === index ? { ...rule, ...part } : rule)));
  }
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = e.currentTarget;
    const values = new FormData(form);
    const body = {
      name: values.get('name'),
      enabled: values.has('enabled'),
      rules: rules.map((r) => ({
        ...r,
        services: r.services.map((s) => s.trim()).filter(Boolean),
      })),
      kind: channel ? undefined : kind,
      endpoint: values.get('endpoint') || undefined,
      secret: values.get('secret') || undefined,
    };
    setBusy(true);
    try {
      await send(channel ? '/' + channel.id : '', channel ? 'PATCH' : 'POST', body);
      if (!channel) {
        form.reset();
        setKind('slack');
        setRules(defaults('slack'));
      }
      setStatus('Saved. Channels refresh within five seconds.');
    } catch {
      setStatus('Save failed. Check your settings, credentials and server encryption key.');
    } finally {
      form
        .querySelectorAll<HTMLInputElement>('input[type=password]')
        .forEach((input) => (input.value = ''));
      setBusy(false);
    }
  }
  async function test() {
    if (!channel) return;
    if (
      kind === 'pagerduty' &&
      !window.confirm('Send a real PagerDuty test trigger followed by a resolve?')
    )
      return;
    setBusy(true);
    try {
      await send('/' + channel.id + '/test', 'POST', {});
      setStatus('Test queued. Check delivery history.');
    } catch {
      setStatus('Could not queue test. Check channel status.');
    } finally {
      setBusy(false);
    }
  }
  return (
    <form onSubmit={submit}>
      <div className="account-row">
        <label>
          Name <input required name="name" maxLength={80} defaultValue={channel?.name} />
        </label>
        <select
          aria-label="Channel type"
          disabled={!!channel}
          value={kind}
          onChange={(e) => {
            const value = e.target.value as Kind;
            setKind(value);
            setRules(defaults(value));
          }}
        >
          {Object.entries(labels).map(([id, label]) => (
            <option key={id} value={id}>
              {label}
            </option>
          ))}
        </select>
        <label>
          <input type="checkbox" name="enabled" defaultChecked={channel?.enabled ?? true} /> Enabled
        </label>
        {kind !== 'pagerduty' && (
          <label>
            Webhook URL{' '}
            <input
              type="password"
              autoComplete="new-password"
              name="endpoint"
              required={!channel}
              placeholder={channel ? '••••' + channel.hints.endpoint : 'https://…'}
            />
          </label>
        )}
        {(kind === 'pagerduty' || kind === 'webhook') && (
          <label>
            {kind === 'pagerduty' ? 'Routing key' : 'Signing secret'}{' '}
            <input
              type="password"
              autoComplete="new-password"
              name="secret"
              required={!channel}
              placeholder={channel ? '••••' + channel.hints.secret : ''}
            />
          </label>
        )}
      </div>
      {kind === 'pagerduty' && (
        <p className="account-row">
          Outages use one PagerDuty key. An alert that paged first keeps its key until the outage
          resolves. Standalone availability alerts page independently.
        </p>
      )}
      {rules.map((r, i) => (
        <div key={i} className="account-row">
          <strong>Rule {i + 1}</strong>
          <select
            aria-label="Notification kind"
            value={r.kinds.length === 1 ? r.kinds[0] : ''}
            onChange={(e) => change(i, { kinds: e.target.value ? [e.target.value] : [] })}
          >
            <option value="">All kinds</option>
            <option value="alert">Alert</option>
            <option value="outage">Outage</option>
          </select>
          <select
            aria-label="Objective"
            value={r.objectives.length === 1 ? r.objectives[0] : ''}
            onChange={(e) => change(i, { objectives: e.target.value ? [e.target.value] : [] })}
          >
            <option value="">All objectives</option>
            <option value="availability">Availability</option>
            <option value="latency">Latency</option>
          </select>
          <input
            aria-label="Services"
            placeholder="All services or comma-separated names"
            value={r.services.join(',')}
            onChange={(e) => change(i, { services: e.target.value.split(',') })}
          />
          <button type="button" onClick={() => setRules(rules.filter((_, j) => i !== j))}>
            Remove rule
          </button>
        </div>
      ))}
      <div className="account-row">
        <button type="button" onClick={() => setRules([...rules, all()])}>
          Add rule
        </button>
        <button disabled={busy}>{channel ? 'Save channel' : 'Create channel'}</button>
        {channel && (
          <button disabled={busy || !channel.enabled} type="button" onClick={test}>
            Send test
          </button>
        )}
        <span role="status">{status}</span>
      </div>
    </form>
  );
}
function Pause({ channel }: { channel?: Channel }) {
  return channel?.paused_until ? (
    <strong>Paused until {channel.paused_until.slice(0, 19).replace('T', ' ')} UTC</strong>
  ) : null;
}
export function Notifications() {
  const { data, error } = usePolling<{ channels: Channel[]; deliveries: Delivery[] }>(
    '/api/admin/notifications',
  );
  return (
    <>
      <Panel
        title="Notification channels"
        description="Any matching rule routes the episode. No rules means no new episodes. Leave saved credentials blank to keep them."
      >
        {error && <p>{error}</p>}
        {data?.channels?.map((c) => (
          <details key={c.id}>
            <summary className="account-row">
              {c.name} · {labels[c.kind]} · {c.enabled ? 'Enabled' : 'Disabled'}{' '}
              <Pause channel={c} />
            </summary>
            <ChannelForm channel={c} />
          </details>
        ))}
        <details>
          <summary className="account-row">Add channel</summary>
          <ChannelForm />
        </details>
      </Panel>
      <Panel title="Delivery history" description="Latest 100 deliveries · UTC">
        {!data?.deliveries?.length && <p className="account-row">No deliveries recorded.</p>}
        {data?.deliveries?.map((d) => (
          <div className="account-row" key={d.notification_id + '-' + d.channel_id}>
            <strong>{data.channels.find((c) => c.id === d.channel_id)?.name}</strong>
            <Pause channel={data.channels.find((c) => c.id === d.channel_id)} />
            <span>
              {d.kind} #{d.entity_id} · {d.action}
            </span>
            <span>
              {d.status} · {d.attempts} attempts
              {d.page_key && <small> · PagerDuty key {d.page_key}</small>}
            </span>
            <small>
              {d.last_error}
              {d.status === 'held'
                ? 'Waiting for outage resolution'
                : d.status === 'pending'
                  ? ' · Due ' + d.next_at
                  : d.sent_at}
            </small>
          </div>
        ))}
      </Panel>
    </>
  );
}
