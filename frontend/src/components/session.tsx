'use client';
import {
  createContext,
  useContext,
  useState,
  useEffect,
  type ReactNode,
  type FormEvent,
} from 'react';
import { apiUrl } from '@/lib/health';
import { sessionFetch, sessionHeaders, setCsrf, type Account } from '@/lib/session';
import { LoadingState } from './ui';
import Link from 'next/link';
import { Activity, Shield, LogOut } from 'lucide-react';

export const AccountContext = createContext<Account | null>(null);
export function useAccount() {
  return useContext(AccountContext);
}
export function SessionGate({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<Account | null>();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let active = true;
    function expire() {
      setCsrf('');
      setUser(null);
    }
    window.addEventListener('session-expired', expire);
    sessionFetch(apiUrl + '/api/auth/me')
      .then(async (r) => {
        if (!r.ok) {
          if (r.status !== 401) throw Error();
          if (active) expire();
          return;
        }
        const account: Account = await r.json();
        if (active) {
          setCsrf(account.csrf);
          setUser(account);
        }
      })
      .catch(() => {
        if (active) {
          expire();
          setError('Cannot reach the account service.');
        }
      });
    return () => {
      active = false;
      window.removeEventListener('session-expired', expire);
    };
  }, []);
  async function login(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    setBusy(true);
    setError('');
    try {
      const r = await sessionFetch(apiUrl + '/api/auth/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': 'login' },
        body: JSON.stringify(Object.fromEntries(data)),
      });
      if (!r.ok) {
        setError(
          r.status === 429
            ? `Too many attempts. Retry in ${r.headers.get('Retry-After') || '60'} seconds.`
            : 'Sign-in failed. Check your credentials or try again later.',
        );
        return;
      }
      const account: Account = await r.json();
      const check = await sessionFetch(apiUrl + '/api/auth/me');
      if (!check.ok) {
        setError('Session cookie unavailable. Use HTTPS and allow cookies.');
        return;
      }
      setCsrf(account.csrf);
      setUser(account);
    } catch {
      setError('Cannot reach the account service.');
    } finally {
      setBusy(false);
    }
  }
  if (user === undefined) return <LoadingState label="Checking session…" />;
  if (!user)
    return (
      <main className="login-wrap">
        <form className="panel account-form" onSubmit={login}>
          <strong>OpsGuard AI</strong>
          <h1>Sign in</h1>
          <label>
            Email
            <input autoComplete="username" type="email" required name="email" />
          </label>
          <label>
            Password
            <input name="password" autoComplete="current-password" type="password" required />
          </label>
          {error && <p role="alert">{error}</p>}
          <button className="button" disabled={busy}>
            {busy ? 'Signing in…' : 'Sign in'}
          </button>
        </form>
      </main>
    );
  return <AccountContext.Provider value={user}>{children}</AccountContext.Provider>;
}
export function AccountLinks() {
  const user = useAccount();
  const [error, setError] = useState(false);
  if (!user) return null;
  async function logout() {
    try {
      const r = await sessionFetch(apiUrl + '/api/auth/logout', {
        method: 'POST',
        headers: sessionHeaders(),
      });
      if (!r.ok) throw Error();
      setCsrf('');
      window.location.replace('/');
    } catch {
      setError(true);
    }
  }
  return (
    <>
      <Link className="nav-link" href="/ops-health" title="OpsGuard health">
        <Activity size={19} />
        <span>OpsGuard health</span>
      </Link>
      {user.role === 'admin' && (
        <Link className="nav-link" href="/admin" title="Administration">
          <Shield size={19} />
          <span>Administration</span>
        </Link>
      )}
      <button className="nav-link" title={user.email + ' · ' + user.role} onClick={logout}>
        <LogOut size={19} />
        <span>Sign out · {user.role}</span>
      </button>
      {error && <p role="alert">Sign out failed. Retry.</p>}
    </>
  );
}
