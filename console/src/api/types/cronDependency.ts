export type DependencyValueSource = "literal" | "env" | "secret" | "date";

export interface DependencyValueMapping {
  source: DependencyValueSource;
  key?: string;
  value?: unknown;
  prefix?: string;
}

export interface DependencySuccessRule {
  path: (string | number)[];
  equals: unknown;
}

export interface CronDependency {
  dependency_id: string;
  tenant_id: string;
  source_id: string;
  name: string;
  method: "GET" | "POST";
  url: string;
  headers: Record<string, DependencyValueMapping>;
  query: Record<string, DependencyValueMapping>;
  body?: unknown;
  success: DependencySuccessRule;
  timeout_ms: number;
  enabled: boolean;
  version: number;
  created_by: string;
  created_at: string;
  updated_by: string;
  updated_at: string;
  last_trial_at?: string | null;
  last_trial_ok?: boolean | null;
  last_trial_text?: string;
}

export interface CronDependencyPage {
  items: CronDependency[];
  total: number;
  limit: number;
  offset: number;
}

export interface CronDependencyListParams {
  keyword?: string;
  enabled?: boolean;
  limit?: number;
  offset?: number;
}

export interface DependencyDebugResult {
  dependency_id: string;
  ready: boolean;
  http_status?: number | null;
  latency_ms?: number | null;
  reason?: string | null;
  path_value?: unknown;
  response_digest?: string;
}

export interface DependencyDebugRequest {
  overrides?: Record<string, string>;
  business_date?: string;
}

/** 任务 spec 里的依赖引用与批调度等待参数。 */
export interface ManagedDependencyRef {
  dependency_id: string;
  version?: number;
}
