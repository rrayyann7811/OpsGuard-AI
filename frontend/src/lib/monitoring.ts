import { sessionFetch } from './session';
import { publicDemoData } from './public-demo';
import { isPublicDemo } from './runtime-mode';
import { apiUrl } from './health';
export type Change = {
  authored_at?: string;
  id: number;
  service: string;
  kind: 'deploy' | 'config' | 'feature_flag' | 'infra';
  version: string;
  timestamp: string;
  author: string;
  description: string;
  commit_sha: string | null;
  url: string | null;
  source: string;
};
export type Incident = {
  outage_id?: number;
  candidate_services?: string[];
  feedback?: {
    root_cause_service: string;
    category: string;
    resolution: string;
    indexed: boolean;
    exported: boolean;
  };
  suspect_changes?: (Change & {
    score: number;
    label: 'likely' | 'possible';
    service_rank: number | null;
    prior_errors: number;
  })[];
  root_cause_prediction?: {
    label: 'predicted';
    evidence: 'events_only' | 'events_and_metrics';
    services: { service_name: string; confidence: number }[];
    category: string;
    confidence: number;
  } | null;
  id: string;
  service_name: string;
  title: string;
  severity: string;
  status: 'OPEN' | 'INVESTIGATING' | 'RESOLVED';
  template?: string | null;
  recurrence_of?: string | null;
  error_signature: string;
  error_type: string;
  error_message: string;
  stack_trace: string | null;
  endpoint: string | null;
  http_status: number | null;
  first_seen: string;
  last_seen: string;
  occurrence_count: number;
  created_at: string;
  updated_at: string;
};
export type IncidentEvent = {
  event_id: string;
  timestamp: string;
  request_id: string | null;
  schema_version?: '2';
  source?: string;
  severity?: string;
  level?: string | null;
  attributes?: Record<string, string | number | boolean>;
  count?: number;
  error_type: string;
  error_message: string;
  stack_trace: string | null;
  http_status: number | null;
  duration_ms: number | null;
  endpoint: string | null;
};
export type Page<T> = { items: T[]; total: number; page: number; page_size: number };
export type ServiceHealth = {
  display_name?: string;
  monitored?: boolean;
  service_name: string;
  status: 'Healthy' | 'Degraded' | 'Unavailable' | 'Unknown';
  available: boolean | null;
  last_success: string | null;
  last_attempt: string | null;
  latency_ms: number | null;
  failure_reason: string | null;
  consecutive_failures: number;
  incident_summary?: { total: number; active: number; resolved: number };
};
export type Summary = {
  active: number;
  critical: number;
  resolved: number;
  total: number;
  by_severity: Record<string, number>;
  history: { date: string; events: number }[];
};
export const label = (text: string) => text[0]?.toUpperCase() + text.slice(1).toLowerCase();
export const timestamp = (text: string | null) =>
  text ? new Date(text).toISOString().slice(0, 19).replace('T', ' ') + ' UTC' : 'Not checked';
export function incidentPath(filters: {
  query: string;
  severity: string;
  status: string;
  service: string;
  page: number;
}) {
  const params = new URLSearchParams({ page: String(filters.page), page_size: '20' });
  if (filters.query.trim()) params.set('search', filters.query.trim());
  if (filters.severity) params.set('severity', filters.severity);
  if (filters.status) params.set('status', filters.status);
  if (filters.service) params.set('service', filters.service);
  return `/api/incidents?${params}`;
}
export async function getData<T>(path: string, signal: AbortSignal): Promise<T> {
  if (isPublicDemo) return structuredClone(publicDemoData(path)) as T;
  const response = await sessionFetch(apiUrl + path, {
    signal: AbortSignal.any([signal, AbortSignal.timeout(4000)]),
    cache: 'no-store',
  });
  if (!response.ok) throw new Error(`Monitoring API returned HTTP ${response.status}`);
  const data = await response.json();
  if (!data || typeof data !== 'object') throw new Error('Invalid monitoring response');
  return data as T;
}
