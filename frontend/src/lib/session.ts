import { isHostedApi, isPublicDemo } from './runtime-mode';
export type Account = { email: string; role: 'viewer' | 'responder' | 'admin'; csrf: string };
let csrf = '';
export function setCsrf(value: string) {
  csrf = value;
}
export function sessionHeaders() {
  return { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf };
}
export async function sessionFetch(url: string, init: RequestInit = {}) {
  if (isHostedApi || isPublicDemo) return fetch(url, init);
  const response = await fetch(url, {
    ...init,
    credentials: 'include',
    cache: 'no-store',
    redirect: 'error',
  });
  if (response.status === 401 && csrf) window.dispatchEvent(new Event('session-expired'));
  return response;
}
