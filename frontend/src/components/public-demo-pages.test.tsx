// @vitest-environment jsdom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { expect, it, vi } from 'vitest';
vi.hoisted(() => vi.stubEnv('NEXT_PUBLIC_API_URL', 'https://opsguard-ai-api.onrender.com'));
const mode = vi.hoisted(() => ({ isPublicDemo: true, isHostedApi: false }));
vi.mock('@/lib/runtime-mode', () => mode);
const path = vi.hoisted(() => vi.fn(() => '/'));
vi.mock('next/navigation', () => ({ usePathname: path }));
import { Shell } from './shell';
import { Dashboard } from './dashboard';
for (const slug of [
  'changes',
  '',
  'incidents',
  'services',
  'investigations',
  'knowledge',
  'analytics',
  'settings',
  'login',
  'admin',
  'outages',
  'ops-health',
]) {
  const hidden = ['login', 'admin', 'outages', 'ops-health'].includes(slug);
  it.each(hidden ? [false, true] : [false])(
    `hosted=%s ${slug || 'overview'} respects public access`,
    async (hosted) => {
      vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
      const fetch = vi.fn(() => {
        throw new Error('Network forbidden');
      });
      vi.stubGlobal('fetch', fetch);
      HTMLDialogElement.prototype.close = function () {
        this.open = false;
      };
      mode.isHostedApi = hosted;
      mode.isPublicDemo = !hosted;
      path.mockReturnValue('/' + slug);
      const host = document.createElement('div');
      document.body.append(host);
      const root = createRoot(host);
      try {
        await act(async () =>
          root.render(
            <Shell>{hidden ? <form>Private content</form> : <Dashboard slug={slug} />}</Shell>,
          ),
        );
        expect(host.textContent).toContain(
          hosted ? 'Hosted read-only API' : 'Public demonstration — synthetic data only',
        );
        expect(host.textContent).not.toContain('Live local monitoring');
        expect(host.textContent).not.toContain('Backend connected');
        expect(host.querySelector('a[href*="127.0.0.1"]')).toBeNull();
        if (slug === 'knowledge')
          expect((host.querySelector('button[type="submit"]') as HTMLButtonElement).disabled).toBe(
            true,
          );
        if (slug === 'settings') {
          expect(host.textContent).toContain('AI execution disabled');
          expect(host.querySelector('input[type="password"]')).toBeNull();
        }
        if (hidden) {
          expect(host.textContent).toContain('Return to overview');
          expect(host.textContent).not.toContain('Private content');
          expect(
            host.querySelector(
              'a[href="/admin"],a[href="/ops-health"],a[href="/login"],a[href="/outages"]',
            ),
          ).toBeNull();
        }
        if (!hosted) expect(fetch).not.toHaveBeenCalled();
      } finally {
        await act(async () => root.unmount());
        host.remove();
        vi.unstubAllGlobals();
      }
    },
  );
}
