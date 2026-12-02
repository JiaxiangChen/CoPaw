import { request } from "../request";
import type { CronDispatchWorkersResponse } from "./monitor";

export interface ManagedBatch {
  batch_id: string;
  origin?: "cron" | "temp_queue";
  cancelable?: boolean;
  tenant_id: string;
  source_id: string;
  agent_id: string;
  job_id: string;
  job_name: string | null;
  status: string;
  member_count: number;
  done_count: number;
  failed_count: number;
  success_count?: number;
  skipped_count?: number;
  provider_id?: string | null;
  model_id?: string | null;
  dispatch_paused?: boolean;
  batch_paused?: boolean;
  batch_follow_level?: number | null;
  batch_worker_ratio?: number | null;
  batch_worker_ratio_editable?: boolean;
  dependency_status?: "waiting" | "ready" | "exhausted" | null;
  dependency_ready_at?: string | null;
  dependency_next_check_at?: string | null;
  lock_owner?: string | null;
  active_count: number;
  waiting_count: number;
  completion_rate: number | null;
  logical_fire_at: string;
  physical_fire_at: string;
  created_at: string;
  finished_at?: string | null;
}
export interface ManagedBatchMember {
  member_id: string;
  execution_id: string;
  tenant_id: string;
  agent_id: string;
  job_id: string;
  job_name: string | null;
  business_attempt: number;
  member_role: string;
  member_order: number;
  status: string;
  settled_status: string | null;
  error_code: string | null;
  settled_error_code: string | null;
  error_message?: string;
  error_type?: string | null;
  provider_id: string;
  model_id: string;
  definition_version: number;
  current_definition_version: number;
  dispatch_attempt: number;
  actor_id: string;
  management_status: string;
  dispatch_state: string;
  bbk_id: string | null;
  not_before_at: string | null;
  accepted_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  settled_at: string | null;
  dispatch_priority: Record<string, unknown> | null;
  viewer_heat_score: number | null;
}
export interface ManagedBatchEvent {
  event_id: string;
  event_type: string;
  execution_id: string | null;
  member_id: string | null;
  actor_id: string;
  occurred_at: string;
  details: Record<string, unknown>;
}
export interface ManagedSkippedMember {
  tenant_id: string;
  agent_id: string;
  job_id: string;
  job_name: string | null;
  member_role: "parent" | "child";
  reason: string;
}
export interface ManagedDependencyCheck {
  check_id: number;
  dependency_id: string;
  checked_at: string | null;
  ready: boolean;
  http_status: number | null;
  latency_ms: number | null;
  reason: string | null;
  response_digest: string;
}

export interface ManagedDependencyChecks {
  items: ManagedDependencyCheck[];
  total: number;
  page: number;
  page_size: number;
}

export interface ManagedBatchList {
  items: ManagedBatch[];
  total: number;
  page: number;
  page_size: number;
  stats: {
    total_batches: number;
    total_members: number;
    done_members: number;
    failed_members: number;
    running_batches: number;
  };
}
export interface ManagedBatchDetail {
  batch: ManagedBatch;
  members: ManagedBatchMember[];
  skipped_members?: ManagedSkippedMember[] | null;
  member_total: number;
  member_page: number;
  member_page_size: number;
  events: ManagedBatchEvent[];
  event_total: number;
  event_page: number;
  event_page_size: number;
}
export type ManagedFailureFilters = {
  start_time?: string;
  end_time?: string;
  status?: string;
  has_members?: boolean;
  follow_min?: number;
  follow_max?: number;
  query?: string;
};
export interface ManagedFailureSummary {
  total: number;
  queried_at: string;
  groups: {
    failure_type: string;
    label: string;
    count: number;
    details: { message: string; count: number }[];
    error_types?: { error_type: string | null; count: number }[];
  }[];
}
export interface ManagedMemberAttempt {
  execution_id: string;
  business_attempt: number;
  current: boolean;
  status: string;
  settled_status: string | null;
  started_at: string | null;
  finished_at: string | null;
  error_type: string | null;
  error_message: string;
}
export interface RetryCandidate {
  member_id: string;
  execution_id: string;
  member_version: number;
  execution_version: number;
  definition_version: number;
  business_attempt: number;
}
export interface FailureMember extends RetryCandidate {
  error_type?: string | null;
  error_message?: string;
  error_code?: string | null;
  settled_error_code?: string | null;
  tenant_id: string;
  job_id: string;
  failure_type: string;
  status: string;
  transport_only: boolean;
  retryable?: boolean;
  execution_definition_version: number;
}
export interface ManagedFailurePreview {
  counts: { failure_type: string; label: string; count: number }[];
  items: FailureMember[];
  matched_count: number;
  has_more: boolean;
  offset?: number;
}
export interface ManagedRetryBody {
  request_id: string;
  candidates: RetryCandidate[];
  confirm_stopped: boolean;
}
export interface ManagedRetryResult {
  queued: number;
  skipped: number;
  reused: boolean;
  results: {
    member_id: string;
    execution_id?: string;
    status: string;
    reason?: string;
    transport_only?: boolean;
  }[];
}
export interface ManagedWorkerPool {
  provider_id: string;
  model_id: string;
}
export interface WorkerCleanupTargets {
  managed: string[];
  legacy: { id: string; attempt_count: number; batch_id: string }[];
}

export interface ManagedWorkerOccupant extends ManagedWorkerPool {
  id: string;
  tenant_id: string;
  tenant_name: string | null;
  job_id: string;
  job_name: string | null;
  started_at: string | null;
  status: string;
  execution_type: string;
}

export interface ManagedWorkerOccupancy {
  total: number;
  page: number;
  page_size: number;
  sampled_at: string;
  items: ManagedWorkerOccupant[];
}

export interface ManagedWorkerTrendPoint {
  at: string;
  total: number;
  success: number;
  failed: number;
  requests: number;
  retries: number;
}

export interface ManagedWorkerTrends {
  bucket_seconds: number;
  points: ManagedWorkerTrendPoint[];
}

type Filters = Record<string, string | number | boolean | undefined>;
const MONITOR = "/monitor/cron/managed-dispatch";
const SCHEDULER = "/scheduler/cron/managed-dispatch/batches";
const TEMP_QUEUE = "/scheduler/cron/temp-queue";
const WORKER_CLEANUP = "/scheduler/cron/managed-dispatch/workers/cleanup";
const idPath = (id: string) => encodeURIComponent(id);
function call<T>(
  source: string,
  path: string,
  filters: Filters = {},
  signal?: AbortSignal,
) {
  const params = new URLSearchParams();
  for (const [name, value] of Object.entries(filters))
    if (value !== undefined && value !== "") params.set(name, String(value));
  return request<T>(`${path}?${params}`, {
    headers: { "X-Source-Id": source },
    signal,
  });
}
/** 所有权限 Header 仍由统一认证层实时产生；不从批次记录推导角色。 */
export const managedBatchBoard = {
  dependencies: (
    source: string,
    batch: string,
    page: number,
    pageSize: number,
    signal?: AbortSignal,
  ) =>
    call<ManagedDependencyChecks>(
      source,
      `${MONITOR}/batches/${idPath(batch)}/dependencies`,
      { page, page_size: pageSize },
      signal,
    ),
  memberAttempts: (
    source: string,
    batch: string,
    member: string,
    signal?: AbortSignal,
  ) =>
    call<{ items: ManagedMemberAttempt[] }>(
      source,
      `${MONITOR}/batches/${idPath(batch)}/members/${idPath(member)}/attempts`,
      {},
      signal,
    ),
  pause: (source: string, batch: string, paused: boolean) =>
    request<{ batch_id: string; batch_paused: boolean }>(
      `${SCHEDULER}/${idPath(batch)}/pause`,
      {
        method: "PUT",
        headers: { "X-Source-Id": source },
        body: JSON.stringify({ paused }),
      },
    ),
  follow: (
    source: string,
    batch: string,
    level: number,
    signal?: AbortSignal,
  ) =>
    request<{ batch_id: string; batch_follow_level: number }>(
      `${SCHEDULER}/${idPath(batch)}/follow`,
      {
        method: "PUT",
        headers: { "X-Source-Id": source },
        body: JSON.stringify({ level }),
        signal,
      },
    ),
  setWorkerRatio: (source: string, batch: string, ratio: number) =>
    request<{ batch_id: string; batch_worker_ratio: number }>(
      `${SCHEDULER}/${idPath(batch)}/worker-ratio`,
      {
        method: "PUT",
        headers: { "X-Source-Id": source },
        body: JSON.stringify({ ratio }),
      },
    ),
  failureSummary: (
    source: string,
    filters: ManagedFailureFilters,
    signal?: AbortSignal,
  ) =>
    call<ManagedFailureSummary>(
      source,
      `${MONITOR}/failure-summary`,
      filters,
      signal,
    ),
  batches: (source: string, filters: Filters, signal?: AbortSignal) =>
    call<ManagedBatchList>(source, `${MONITOR}/batches`, filters, signal),
  tempBatches: (source: string, filters: Filters, signal?: AbortSignal) =>
    call<ManagedBatchList>(source, `${MONITOR}/temp-queue`, filters, signal),
  tempControl: (source: string, signal?: AbortSignal) =>
    call<{ paused: boolean; generation: number }>(
      source,
      `${TEMP_QUEUE}/control`,
      {},
      signal,
    ),
  pauseTempQueue: (source: string, paused: boolean) =>
    request<{ paused: boolean; generation: number }>(`${TEMP_QUEUE}/control`, {
      method: "PUT",
      headers: { "X-Source-Id": source },
      body: JSON.stringify({ paused }),
    }),
  clearTempQueue: (source: string) =>
    request<{ clear_generation: number }>(`${TEMP_QUEUE}/clear`, {
      method: "POST",
      headers: { "X-Source-Id": source },
    }),
  cancelTemp: (source: string, batch: string) =>
    request<{ status: string }>(`${TEMP_QUEUE}/items/${idPath(batch)}/cancel`, {
      method: "POST",
      headers: { "X-Source-Id": source },
    }),
  detail: (
    source: string,
    batch: string,
    filters: Filters,
    signal?: AbortSignal,
  ) =>
    call<ManagedBatchDetail>(
      source,
      `${MONITOR}/batches/${idPath(batch)}`,
      filters,
      signal,
    ),
  workers: (source: string, filters: Filters, signal?: AbortSignal) =>
    call<CronDispatchWorkersResponse>(
      source,
      `${MONITOR}/workers`,
      filters,
      signal,
    ),
  workerOccupants: (source: string, filters: Filters, signal?: AbortSignal) =>
    call<ManagedWorkerOccupancy>(
      source,
      `${MONITOR}/workers/occupants`,
      filters,
      signal,
    ),
  previewWorkerCleanup: (source: string, pool?: ManagedWorkerPool) =>
    call<WorkerCleanupTargets>(source, WORKER_CLEANUP, { ...pool }),
  cleanupWorkers: (source: string, targets: WorkerCleanupTargets) =>
    request<{ cleared: number; skipped: number }>(WORKER_CLEANUP, {
      method: "POST",
      headers: { "X-Source-Id": source },
      body: JSON.stringify(targets),
    }),
  workerTrends: (source: string, filters: Filters, signal?: AbortSignal) =>
    call<ManagedWorkerTrends>(
      source,
      `${MONITOR}/workers/trends`,
      filters,
      signal,
    ),
  failures: async (
    source: string,
    batch: string,
    types: string[],
    signal?: AbortSignal,
    offset = 0,
  ) => {
    const params = new URLSearchParams();
    types.forEach((type) => params.append("types", type));
    if (offset > 0) params.set("offset", String(offset));
    const result = await request<ManagedFailurePreview>(
      `${SCHEDULER}/${idPath(batch)}/failures?${params}`,
      { headers: { "X-Source-Id": source }, signal },
    );
    if (offset > 0 && result.offset !== offset)
      throw new Error("接口未返回请求的失败成员范围，请刷新后重试。");
    return result;
  },
  retry: (source: string, batch: string, body: ManagedRetryBody) =>
    request<ManagedRetryResult>(`${SCHEDULER}/${idPath(batch)}/retry`, {
      method: "POST",
      headers: { "X-Source-Id": source },
      body: JSON.stringify(body),
    }),
};

export function retryCandidates(items: FailureMember[]): RetryCandidate[] {
  return items.map(
    ({
      member_id,
      execution_id,
      member_version,
      execution_version,
      definition_version,
      business_attempt,
    }) => ({
      member_id,
      execution_id,
      member_version,
      execution_version,
      definition_version,
      business_attempt,
    }),
  );
}
