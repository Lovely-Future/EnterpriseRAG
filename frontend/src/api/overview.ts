import type { components } from '../types/api'
import { request } from './client'

export type StageTelemetry = {
  node: string
  runs: number
  pass_rate: number
}

export type ModeTelemetry = {
  mode: string
  runs: number
  avg_latency_ms: number | null
  p95_latency_ms: number | null
  answer_rate: number
}

export type IntentStat = {
  intent: string
  count: number
}

export type RecentTrace = {
  public_id: string
  mode: string
  query_text: string
  intent: string | null
  refused: boolean
  latency_ms: number
  citation_count: number
  created_at: string
}

export type Telemetry = {
  total_queries: number
  answered_queries: number
  refused_queries: number
  avg_latency_ms: number | null
  p95_latency_ms: number | null
  total_tokens: number
  latency_series: number[]
  token_series: number[]
  stages: StageTelemetry[]
  mode_stats: ModeTelemetry[]
  intents: IntentStat[]
  recent_traces: RecentTrace[]
}

export type Overview = Omit<components['schemas']['DashboardOverview'], 'evaluations'> & {
  evaluations: Array<
    components['schemas']['DashboardOverview']['evaluations'][number] & {
      acl_cases?: number | null
    }
  >
  latest_acl_alert?: boolean
  telemetry?: Telemetry
}
export type Network = components['schemas']['GraphOverview']
export type GraphNode = Network['nodes'][number]
export const dashboard = () => request<Overview>('/dashboard/overview')
export const graphOverview = (kb: string, limit = 80) =>
  request<Network>('/kbs/' + encodeURIComponent(kb) + '/graph/overview?limit=' + limit)
