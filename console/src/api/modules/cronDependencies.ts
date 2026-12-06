import { request } from "../request";
import type {
  CronDependency,
  CronDependencyListParams,
  CronDependencyPage,
  DependencyDebugRequest,
  DependencyDebugResult,
} from "../types/cronDependency";

const ROOT = "/cron/dependencies";
const itemPath = (id: string) => `${ROOT}/${encodeURIComponent(id)}`;

function query(params: CronDependencyListParams): string {
  const search = new URLSearchParams();
  Object.entries(params).forEach(([key, value]) => {
    if (value !== undefined && value !== "") {
      search.set(key, String(value));
    }
  });
  const text = search.toString();
  return text ? `?${text}` : "";
}

export const cronDependencyApi = {
  list: (params: CronDependencyListParams = {}, signal?: AbortSignal) =>
    request<CronDependencyPage>(`${ROOT}${query(params)}`, { signal }),
  create: (payload: Record<string, unknown>) =>
    request<CronDependency>(ROOT, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  update: (id: string, payload: Record<string, unknown>) =>
    request<CronDependency>(itemPath(id), {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  remove: (id: string) =>
    request<null>(itemPath(id), { method: "DELETE" }),
  debug: (id: string, payload: DependencyDebugRequest) =>
    request<DependencyDebugResult>(`${itemPath(id)}/debug`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
};
