import { sessionFetch, sessionHeaders } from './session';
import { isPublicDemo, isHostedApi } from './runtime-mode';
import { apiUrl } from './health';
export type HistoricalIncident = {
  id: string;
  title: string;
  service_name: string;
  symptoms: string;
  error_type: string | null;
  error_message: string | null;
  root_cause: string | null;
  resolution: string | null;
  technology: string[];
  severity: string | null;
  incident_date: string | null;
  source_ref: string;
  runbook: string[] | null;
  code_context: string | null;
  http_status: number | null;
  source: 'synthetic' | 'real' | 'imported' | 'resolved_incident';
  summary: string | null;
  category: string;
  url: string | null;
};
export type KnowledgeStatus = {
  status: 'ready' | 'empty' | 'unavailable';
  mode: string;
  collection: string;
  indexed_incidents: number | null;
  indexed_chunks: number | null;
  source_count: number | null;
  last_indexed_at: string | null;
  embedding_model: string;
  dimension: number;
  embedding_loaded: boolean;
  message: string;
};
export type HistoricalMatch = {
  incident: HistoricalIncident;
  similarity_score: number;
  rank_score: number;
  matched_chunk: string;
  source_ref: string;
  ranking_signals: string[];
};
export type SearchResponse = {
  items: HistoricalMatch[];
  total: number;
  ranking: string;
  duration_ms: number;
  notice: string;
};
export async function searchKnowledge(
  path: string,
  body: object,
  signal: AbortSignal,
): Promise<SearchResponse> {
  if (isPublicDemo || isHostedApi)
    throw new Error('Semantic search is local-only. Browse the bundled synthetic examples.');
  const response = await sessionFetch(apiUrl + path, {
    method: 'POST',
    headers: sessionHeaders(),
    body: JSON.stringify(body),
    cache: 'no-store',
    signal: AbortSignal.any([signal, AbortSignal.timeout(60000)]),
  });
  if (!response.ok)
    throw new Error(
      response.status === 422
        ? 'Check your search query and filters.'
        : 'Historical retrieval is unavailable. Check the knowledge index and local model configuration.',
    );
  const data = await response.json();
  if (!data || !Array.isArray(data.items)) throw new Error('Unexpected retrieval response');
  return data;
}
