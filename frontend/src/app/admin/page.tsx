'use client';
import { useState, type FormEvent } from 'react';
import { useAccount } from '@/components/session';
import { usePolling } from '@/components/monitoring-provider';
import { sessionFetch, sessionHeaders } from '@/lib/session';
import { apiUrl } from '@/lib/health';
import { Notifications } from '@/components/notifications';
import { Panel } from '@/components/ui';
type User = { email: string; enabled: boolean; role: string };
type Entry = { id: number; actor: string; action: string; target: string; at: string };
const roles = ['viewer', 'responder', 'admin'].map((role) => <option key={role}>{role}</option>);
export default function Admin() {
  const user = useAccount();
  if (!user) return null;
  return user.role === 'admin' ? (
    <Controls email={user.email} />
  ) : (
    <p>Administrator access required.</p>
  );
}
function Controls({ email }: { email: string }) {
  const [message, setMessage] = useState('');
  const [before, setBefore] = useState<number>();
  const users = usePolling<User[]>('/api/admin/users');
  const settings = usePolling<{ event_retention_days: number; change_retention_days: number }>(
    '/api/admin/settings',
  );
  const audit = usePolling<Entry[]>('/api/admin/audit' + (before ? '?before=' + before : ''));
  const services = usePolling<{ items: { name: string }[] }>('/api/services');
  function submit(path: string, method = 'PATCH') {
    return async (e: FormEvent<HTMLFormElement>) => {
      e.preventDefault();
      const form = e.currentTarget;
      const data = Object.fromEntries(new FormData(form));
      let target = path;
      let body: object = data;
      if (path === 'services') {
        target = 'services/' + encodeURIComponent(String(data.name));
        body = { base_url: data.base_url || null };
      } else if (data.enabled) body = { ...data, enabled: data.enabled === 'true' };
      try {
        const response = await sessionFetch(apiUrl + '/api/' + target, {
          method,
          headers: sessionHeaders(),
          body: JSON.stringify(body),
        });
        if (!response.ok) throw Error();
        if (method === 'POST') form.reset();
        setMessage('Saved. Lists refresh every five seconds.');
      } catch {
        setMessage('Update failed. Check the values and your access.');
      }
    };
  }
  return (
    <div className="account-stack">
      <p role="status">
        {users.error || audit.error || settings.error || services.error || message}
      </p>
      <Notifications />
      <Panel title="Accounts" description="Changing access ends this user’s current sessions.">
        <form className="account-row" onSubmit={submit('admin/users', 'POST')}>
          <input
            name="email"
            type="email"
            placeholder="Email"
            aria-label="New user email"
            required
          />
          <input
            type="password"
            name="password"
            autoComplete="new-password"
            required
            minLength={12}
            maxLength={256}
            placeholder="Password · 12+ characters"
            aria-label="New password"
          />
          <select name="role" aria-label="New role">
            {roles}
          </select>
          <button className="button">Create user</button>
        </form>
        {users.data?.map((u) => (
          <form
            key={u.email + u.role + u.enabled}
            className="account-row"
            onSubmit={submit('admin/users')}
          >
            <input name="email" value={u.email} readOnly aria-label="Account" />
            <select name="role" aria-label="Role" defaultValue={u.role}>
              {roles}
            </select>
            <select name="enabled" aria-label="Access" defaultValue={String(u.enabled)}>
              <option value="true">Enabled</option>
              <option value="false">Disabled</option>
            </select>
            <button disabled={email === u.email} className="button secondary">
              Save access
            </button>
          </form>
        ))}
      </Panel>
      <Panel
        title="Service monitoring"
        description="Enter the new base URL or leave it empty to stop monitoring."
      >
        <form className="account-row" onSubmit={submit('services')}>
          <select required name="name" aria-label="Service">
            {services.data?.items.map((s) => (
              <option key={s.name}>{s.name}</option>
            ))}
          </select>
          <input
            name="base_url"
            type="url"
            placeholder="https://service.example.com"
            aria-label="New base URL"
          />
          <button className="button">Update monitor</button>
        </form>
      </Panel>
      <Panel
        title="Retention"
        description="Overrides deployment defaults. Shortening the window permanently deletes older records on the next cleanup."
      >
        {settings.data && (
          <form className="account-row" onSubmit={submit('admin/settings')}>
            <label>
              Event days{' '}
              <input
                name="event_retention_days"
                type="number"
                required
                min={1}
                max={36500}
                defaultValue={settings.data.event_retention_days}
              />
            </label>
            <label>
              Change days{' '}
              <input
                name="change_retention_days"
                type="number"
                required
                min={1}
                max={36500}
                defaultValue={settings.data.change_retention_days}
              />
            </label>
            <button className="button">Save retention</button>
          </form>
        )}
      </Panel>
      <Panel title="Audit log" description="Most recent first · UTC">
        <div style={{ overflowX: 'auto' }}>
          <table>
            <thead>
              <tr>
                <th>Time</th>
                <th>Actor</th>
                <th>Action</th>
                <th>Target</th>
              </tr>
            </thead>
            <tbody>
              {audit.data?.map((row) => (
                <tr key={row.id}>
                  <td>{row.at}</td>
                  <td>{row.actor}</td>
                  <td>{row.action}</td>
                  <td>{row.target}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="account-row">
          {before && (
            <button className="button secondary" onClick={() => setBefore(undefined)}>
              Latest
            </button>
          )}
          {audit.data?.length === 100 && (
            <button className="button secondary" onClick={() => setBefore(audit.data?.at(-1)?.id)}>
              Older entries
            </button>
          )}
        </div>
      </Panel>
    </div>
  );
}
