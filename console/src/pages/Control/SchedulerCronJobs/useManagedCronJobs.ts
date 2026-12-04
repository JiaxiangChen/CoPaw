import { useCallback, useEffect, useRef, useState } from "react";
import {
  schedulerCronApi,
  targetManagedContext,
} from "@/api/modules/schedulerCron";
import type {
  ManagedCronContext,
  ManagedCronSpec,
  ManagedExecution,
  ManagedJob,
  ManagedOperation,
  ManagedTempPushResult,
} from "@/api/types/schedulerCron";
import { isDatePause } from "./dateRange";

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : "新版任务请求失败";
}

const BATCH_RUN_ERRORS: Record<string, string> = {
  cron_job_not_found: "父任务不存在、已删除或无权操作",
  cron_batch_run_requires_parent: "请选择批调度父任务",
  job_not_in_batch_mode: "任务尚未开启批调度",
  batch_paused: "批入口已暂停",
  job_outside_date_range: "当前日期不在任务可执行区间",
  job_not_eligible: "当前没有符合条件的批成员",
  job_not_ready: "任务尚未就绪",
  cron_broadcast_in_progress: "子任务分发中，请在分发结束后重试",
  cron_batch_delete_in_progress: "子任务删除中，请在删除处理结束后重试",
  cron_managed_runtime_not_ready: "Scheduler 后台未就绪",
  cron_batch_run_unavailable: "批调度服务暂不可用",
  cron_dependency_not_ready: "任务依赖尚未就绪",
  cron_dependency_reference_unavailable: "任务引用的依赖已停用或不可用",
  cron_batch_manager_required: "需要任务管理权限",
};

function batchRunMessage(error: unknown): string {
  const data =
    error && typeof error === "object" && "data" in error ? error.data : null;
  const detail =
    data && typeof data === "object" && "detail" in data ? data.detail : null;
  if (
    detail &&
    typeof detail === "object" &&
    "code" in detail &&
    detail.code === "cron_batch_already_active"
  ) {
    const id =
      "batch_id" in detail && typeof detail.batch_id === "string"
        ? detail.batch_id
        : "";
    return `该父任务已有未结束批次${id ? `（${id}）` : ""}`;
  }
  const message = messageOf(error);
  return BATCH_RUN_ERRORS[message] ?? message;
}

const TEMP_PUSH_ERRORS: Record<string, string> = {
  cron_job_not_found: "任务不存在、已删除或无权操作",
  cron_temp_task_not_found: "该任务不在新版调度管理中",
  cron_job_deleted: "任务已删除，不能推入临时队列",
  cron_job_disabled: "任务已停用或暂停，请先启用后重试",
  cron_job_not_ready: "任务尚未就绪，请稍后重试",
  cron_definition_version_conflict: "任务定义已更新，请刷新后重试",
  cron_temp_definition_changed: "任务定义已更新，请刷新后重试",
  cron_batch_manager_required: "需要任务管理权限",
  cron_temp_queue_unavailable: "临时队列暂不可用，请稍后重试",
  cron_managed_runtime_not_ready: "Scheduler 后台未就绪",
};

function tempPushMessage(error: unknown): string {
  const message = messageOf(error);
  return TEMP_PUSH_ERRORS[message] ?? message;
}

function operationFromError(error: unknown): ManagedOperation | null {
  if (!error || typeof error !== "object" || !("data" in error)) return null;
  const data = error.data;
  if (!data || typeof data !== "object" || !("operation" in data)) return null;
  const operation = data.operation;
  if (
    !operation ||
    typeof operation !== "object" ||
    !("operation_id" in operation) ||
    !("job_id" in operation) ||
    !("status" in operation)
  )
    return null;
  return typeof operation.operation_id === "string" &&
    typeof operation.job_id === "string" &&
    typeof operation.status === "string"
    ? (operation as ManagedOperation)
    : null;
}

/** 页面只缓存展示结果；身份变化清空旧视图，所有写入仍以服务器版本校验为准。 */
export function useManagedCronJobs(
  context: ManagedCronContext,
  includeDeleted = false,
  permissionRevision = "",
) {
  const scopeKey = JSON.stringify([
    context.actor_id,
    context.tenant_id,
    context.source_id,
    context.agent_id,
    permissionRevision,
    includeDeleted,
  ]);
  const contextRef = useRef(context);
  contextRef.current = context;
  const currentKey = useRef(scopeKey);
  currentKey.current = scopeKey;
  const mounted = useRef(false);
  const sequence = useRef(0);
  const writeLock = useRef<string | null>(null);
  const [jobs, setJobs] = useState<ManagedJob[]>([]);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [operation, setOperation] = useState<ManagedOperation | null>(null);
  const [execution, setExecution] = useState<ManagedExecution | null>(null);

  const reload = useCallback(
    async (signal?: AbortSignal) => {
      const serial = ++sequence.current;
      const snapshot = { ...contextRef.current };
      setLoading(true);
      try {
        const data = await schedulerCronApi.listAll(snapshot, {
          includeDeleted,
          signal,
        });
        if (
          mounted.current &&
          currentKey.current === scopeKey &&
          serial === sequence.current
        ) {
          setJobs(data);
          setError(null);
        }
      } catch (failure) {
        if (
          !signal?.aborted &&
          mounted.current &&
          currentKey.current === scopeKey &&
          serial === sequence.current
        )
          setError(messageOf(failure));
      } finally {
        if (
          mounted.current &&
          currentKey.current === scopeKey &&
          serial === sequence.current
        )
          setLoading(false);
      }
    },
    [scopeKey, includeDeleted],
  );

  useEffect(() => {
    mounted.current = true;
    const controller = new AbortController();
    setJobs([]);
    setOperation(null);
    setExecution(null);
    setError(null);
    setBusy(false);
    void reload(controller.signal);
    return () => {
      mounted.current = false;
      controller.abort();
    };
  }, [reload]);

  const perform = useCallback(
    async (
      send: (
        snapshot: ManagedCronContext,
      ) => Promise<{ operation: ManagedOperation }>,
    ) => {
      if (
        !mounted.current ||
        currentKey.current !== scopeKey ||
        writeLock.current === scopeKey
      )
        return null;
      writeLock.current = scopeKey;
      setBusy(true);
      setError(null);
      try {
        const result = await send({ ...contextRef.current });
        if (mounted.current && currentKey.current === scopeKey) {
          await reload();
          if (currentKey.current === scopeKey) setOperation(result.operation);
        }
        return result.operation;
      } catch (failure) {
        const progress = operationFromError(failure);
        if (mounted.current && currentKey.current === scopeKey) {
          await reload();
          if (currentKey.current === scopeKey) {
            setOperation(progress);
            setError(messageOf(failure));
          }
        }
        return progress;
      } finally {
        if (writeLock.current === scopeKey) writeLock.current = null;
        if (mounted.current && currentKey.current === scopeKey) setBusy(false);
      }
    },
    [reload, scopeKey],
  );

  const runExecution = useCallback(
    async <T>(
      send: (snapshot: ManagedCronContext) => Promise<T>,
      {
        record,
        errorMessage = messageOf,
      }: {
        record?: (result: T) => void;
        errorMessage?: (error: unknown) => string;
      } = {},
    ) => {
      const key = scopeKey;
      if (
        !mounted.current ||
        currentKey.current !== key ||
        writeLock.current === key
      )
        return null;
      writeLock.current = key;
      setBusy(true);
      setError(null);
      try {
        const result = await send({ ...contextRef.current });
        if (!mounted.current || currentKey.current !== key) return null;
        record?.(result);
        await reload();
        return mounted.current && currentKey.current === key ? result : null;
      } catch (failure) {
        if (mounted.current && currentKey.current === key)
          setError(errorMessage(failure));
        return null;
      } finally {
        if (writeLock.current === key) writeLock.current = null;
        if (mounted.current && currentKey.current === key) setBusy(false);
      }
    },
    [scopeKey, reload],
  );

  /** 编辑读取最新详情后同步旧列表快照，不额外发一次可能滞后的列表请求。 */
  const reconcileJob = useCallback(
    (fresh: ManagedJob) => {
      if (!mounted.current || currentKey.current !== scopeKey) return;
      ++sequence.current;
      setLoading(false);
      setJobs((previous) =>
        previous.map((item) =>
          item.id === fresh.id &&
          item.tenant_id === fresh.tenant_id &&
          item.source_id === fresh.source_id &&
          item.agent_id === fresh.agent_id &&
          item.definition_version <= fresh.definition_version
            ? fresh
            : item,
        ),
      );
    },
    [scopeKey],
  );

  return {
    jobs,
    loading,
    busy,
    error,
    operation,
    execution,
    reload,
    reconcileJob,
    setOperation,
    setExecution,
    create: (spec: ManagedCronSpec, requestId: string) =>
      perform((ctx) => schedulerCronApi.create(ctx, spec, requestId)),
    update: (
      job: ManagedJob,
      spec: ManagedCronSpec,
      requestId: string,
      syncChildren?: boolean,
    ) =>
      perform((ctx) =>
        schedulerCronApi.update(
          targetManagedContext(ctx, job),
          job.id,
          spec,
          job.definition_version,
          requestId,
          syncChildren === undefined
            ? undefined
            : {
                sync_children: syncChildren,
                expected_management_version: job.management_version,
              },
        ),
      ),
    remove: (job: ManagedJob, requestId: string) =>
      perform((ctx) =>
        schedulerCronApi.remove(
          targetManagedContext(ctx, job),
          job.id,
          job.definition_version,
          requestId,
        ),
      ),
    pause: (job: ManagedJob, requestId: string) =>
      perform((ctx) =>
        schedulerCronApi.pause(
          targetManagedContext(ctx, job),
          job.id,
          job.definition_version,
          requestId,
        ),
      ),
    toggle: (job: ManagedJob, requestId: string) =>
      perform((ctx) => {
        if (!job.management_version)
          throw new Error("任务状态缺失，请先刷新并核对数据库");
        return schedulerCronApi.setEnabled(
          targetManagedContext(ctx, job),
          job.id,
          (Boolean(job.task?.is_paused) &&
            !isDatePause(job.task?.pause_reason)) ||
            !job.enabled,
          job.management_version,
          requestId,
        );
      }),
    retry: (job: ManagedJob, operationId: string) =>
      perform((ctx) =>
        schedulerCronApi.retry(
          targetManagedContext(ctx, job),
          job.id,
          operationId,
        ),
      ),
    run: (job: ManagedJob, requestId: string, ignoreDependencies = false) =>
      runExecution(
        async (ctx) => {
          const result = await schedulerCronApi.run(
            targetManagedContext(ctx, job),
            job.id,
            job.definition_version,
            requestId,
            ignoreDependencies,
          );
          return result.execution;
        },
        { record: setExecution, errorMessage: batchRunMessage },
      ),
    runBatch: (job: ManagedJob, ignoreDependencies = false) =>
      runExecution(
        (ctx) =>
          schedulerCronApi.runBatch(
            targetManagedContext(ctx, job),
            job.id,
            ignoreDependencies,
          ),
        { errorMessage: batchRunMessage },
      ),
    pushTemp: (job: ManagedJob, requestId: string) =>
      runExecution<ManagedTempPushResult>(
        (ctx) =>
          schedulerCronApi.pushTemp(
            targetManagedContext(ctx, job),
            job.id,
            requestId,
          ),
        { errorMessage: tempPushMessage },
      ),
  };
}
