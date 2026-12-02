import { useMemo, useRef, useState } from "react";
import { Alert, DatePicker, Empty, Input, Select, Space, Tabs } from "antd";
import dayjs from "dayjs";
import { Button, Card, Table } from "@agentscope-ai/design";
import { useTranslation } from "react-i18next";
import type { ManagedCronContext, ManagedJob } from "@/api/types/schedulerCron";
import { targetManagedContext } from "@/api/modules/schedulerCron";
import { PageHeader } from "@/components/PageHeader";
import { useExecutionModelOptions } from "@/hooks/useExecutionModelOptions";
import { useAppMessage } from "@/hooks/useAppMessage";
import { useAgentStore } from "@/stores/agentStore";
import { useIframeStore } from "@/stores/iframeStore";
import { DEFAULT_SOURCE_ID } from "@/constants/identity";
import { getUserId } from "@/utils/identity";
import {
  createManagedColumns,
  type ManagedJobAction,
  type ManagedJobPanel,
} from "./columns";
import { useManagedCronJobs } from "./useManagedCronJobs";
import { ManagedJobEditor } from "./ManagedJobEditor";
import { ManagedBroadcastModal } from "./ManagedBroadcastModal";
import { ManagedChildrenModal } from "./ManagedChildrenModal";
import { ManagedProgressModal } from "./ManagedProgressModal";
import { ManagedRechecksTable } from "./ManagedRechecksTable";
import { failureMessage, MODE_LABELS, RequestIdentity } from "./helpers";
import {
  beijingDay,
  filterManagedJobs,
  SCHEDULING_STATES,
  type ManagedListFilters,
} from "./presentation";
import styles from "../CronJobs/index.module.less";
import managementStyles from "./management.module.less";

type Panel =
  | ManagedJobPanel
  | { kind: "create" }
  | { kind: "sync-progress"; job: ManagedJob; taskId: string }
  | null;

const SCHEDULING_OPTIONS = [
  {
    label: "当前调度状态",
    options: SCHEDULING_STATES.map((label) => ({ label, value: label })),
  },
  {
    label: "调度方式",
    options: Object.entries(MODE_LABELS).map(([mode, label]) => ({
      label,
      value: `mode:${mode}`,
    })),
  },
];

function SchedulerCronWorkspace({
  context,
  canForceDependencies,
}: {
  context: ManagedCronContext;
  canForceDependencies: boolean;
}) {
  const { t } = useTranslation();
  const { message } = useAppMessage();
  const [includeDeleted, setIncludeDeleted] = useState(false);
  const data = useManagedCronJobs(context, includeDeleted);
  const [filters, setFilters] = useState<ManagedListFilters>({});
  const [page, setPage] = useState(1);
  const today = beijingDay();
  const jobs = useMemo(
    () => filterManagedJobs(data.jobs, filters, today),
    [data.jobs, filters, today],
  );
  const hasFilters = Boolean(
    filters.keyword?.trim() ||
      filters.enabled ||
      filters.scheduling ||
      filters.created,
  );
  const changeFilters = (values: ManagedListFilters) => {
    setFilters((current) => ({ ...current, ...values }));
    setPage(1);
  };
  const models = useExecutionModelOptions(true);
  const [panel, setPanel] = useState<Panel>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const requests = useRef(new Map<string, RequestIdentity>());
  const refresh = () => void data.reload();
  const close = () => setPanel(null);
  const perform = async (
    kind: ManagedJobAction,
    job: ManagedJob,
    ignoreDependencies = false,
  ) => {
    setActionError(null);
    if (kind === "runBatch") {
      const result = await data.runBatch(job, ignoreDependencies);
      if (result)
        message.success(
          `${result.dependency_forced_by ? "强制运行" : "整批运行"}已受理，已登记 ${result.enqueued_intents} 条执行`,
        );
      return;
    }
    if (kind === "pushTemp") {
      const key = `pushTemp:${job.tenant_id}:${job.source_id}:${job.agent_id}:${job.id}`;
      const identity = requests.current.get(key) ?? new RequestIdentity();
      requests.current.set(key, identity);
      const result = await data.pushTemp(job, identity.for({ job_id: job.id }));
      if (!result) return;
      identity.reset();
      if (result.outcome === "enqueued") {
        message.success(
          result.batch_id
            ? `已推入临时队列，批次 ${result.batch_id}`
            : "已推入临时队列",
        );
      } else if (result.outcome === "dropped") {
        message.warning("该任务已有在途执行，本次未重复入队");
      }
      return;
    }
    const key = `${kind}:${job.tenant_id}:${job.source_id}:${job.agent_id}:${job.id}`;
    const identity = requests.current.get(key) ?? new RequestIdentity();
    requests.current.set(key, identity);
    try {
      const requestId = identity.for({
          definition: job.definition_version,
          management: job.management_version,
          ...(kind === "run" ? { ignoreDependencies } : {}),
      });
      const result = kind === "run"
        ? await data.run(job, requestId, ignoreDependencies)
        : await data[kind](job, requestId);
      if (result) {
        identity.reset();
        setPanel({ kind: "progress", job });
      }
    } catch (failure) {
      setActionError(failureMessage(failure));
    }
  };
  const columns = createManagedColumns({
    canForceDependencies,
    t,
    models,
    message,
    perform,
    setPanel,
    busy: data.busy,
  });
  const target = useMemo(
    () =>
      panel && "job" in panel
        ? targetManagedContext(context, panel.job)
        : context,
    [context, panel],
  );
  return (
    <>
      <div className={managementStyles.listToolbar}>
        <Space
          className={managementStyles.listFilters}
          role="group"
          aria-label="定时任务筛选"
          wrap
        >
          <Input
            aria-label="搜索任务名称或 ID"
            placeholder="搜索任务名称或 ID"
            allowClear
            className={managementStyles.filterSearch}
            value={filters.keyword ?? ""}
            onChange={(event) => changeFilters({ keyword: event.target.value })}
          />
          <Select
            aria-label="任务开关"
            placeholder="任务开关"
            allowClear
            className={managementStyles.filterSwitch}
            value={filters.enabled}
            options={[
              { label: "已启用", value: "enabled" },
              { label: "已停用", value: "disabled" },
            ]}
            onChange={(enabled) => changeFilters({ enabled })}
          />
          <Select
            aria-label="调度状态"
            placeholder="调度状态"
            allowClear
            virtual={false}
            className={managementStyles.filterScheduling}
            value={filters.scheduling}
            options={SCHEDULING_OPTIONS}
            onChange={(scheduling) => changeFilters({ scheduling })}
          />
          <div role="group" aria-label="创建时间范围">
            <DatePicker.RangePicker
              className={managementStyles.filterDate}
              format="YYYY-MM-DD"
              placeholder={["创建起始日期", "创建结束日期"]}
              allowClear
              value={
                filters.created
                  ? [dayjs(filters.created[0]), dayjs(filters.created[1])]
                  : null
              }
              onChange={(dates) =>
                changeFilters({
                  created:
                    dates?.[0] && dates[1]
                      ? [
                          dates[0].format("YYYY-MM-DD"),
                          dates[1].format("YYYY-MM-DD"),
                        ]
                      : undefined,
                })
              }
            />
          </div>
        </Space>
        <Space
          className={managementStyles.toolbarActions}
          role="group"
          aria-label="定时任务操作"
          wrap
        >
          <Button
            type={includeDeleted ? "primary" : "default"}
            aria-pressed={includeDeleted}
            onClick={() => setIncludeDeleted((current) => !current)}
          >
            包含已删除任务（查看清理进度）
          </Button>
          <Button onClick={refresh} loading={data.loading}>
            刷新
          </Button>
          <Button
            type="primary"
            disabled={data.busy}
            onClick={() => setPanel({ kind: "create" })}
          >
            + {t("cronJobs.createJob")}
          </Button>
        </Space>
      </div>
      {(data.error || actionError) && (
        <Alert type="error" showIcon message={actionError || data.error} />
      )}
      {data.operation && (
        <Alert
          type={data.operation.status === "failed" ? "warning" : "info"}
          message={`操作 ${data.operation.operation_id} · ${
            data.operation.status
          } · ${data.operation.stage}${
            data.operation.error_code ? ` · ${data.operation.error_code}` : ""
          }`}
        />
      )}
      <Card className={styles.tableCard} bodyStyle={{ padding: 0 }}>
        <Table
          columns={columns}
          dataSource={jobs}
          loading={data.loading}
          rowKey={(job) =>
            JSON.stringify([job.tenant_id, job.source_id, job.agent_id, job.id])
          }
          scroll={{ x: 1771 }}
          locale={
            hasFilters
              ? {
                  emptyText: (
                    <Empty
                      image={Empty.PRESENTED_IMAGE_SIMPLE}
                      description="没有符合筛选条件的任务"
                    >
                      <Button
                        type="link"
                        onClick={() => {
                          setFilters({});
                          setPage(1);
                        }}
                      >
                        清除筛选
                      </Button>
                    </Empty>
                  ),
                }
              : undefined
          }
          pagination={{
            current: page,
            onChange: setPage,
            defaultPageSize: 10,
            showSizeChanger: true,
            pageSizeOptions: ["10", "20", "50", "100"],
            showTotal: (total) => `共 ${total} 条`,
          }}
        />
      </Card>
      {(panel?.kind === "create" || panel?.kind === "edit") && (
        <ManagedJobEditor
          key={panel.kind === "edit" ? panel.job.id : "create"}
          context={target}
          job={panel.kind === "edit" ? panel.job : null}
          saving={data.busy}
          onLoaded={data.reconcileJob}
          onClose={close}
          onChanged={refresh}
          onSave={(job, spec, id, syncChildren) =>
            job
              ? data.update(job, spec, id, syncChildren)
              : data.create(spec, id)
          }
          onSyncStarted={(job, taskId) =>
            setPanel({ kind: "sync-progress", job, taskId })
          }
        />
      )}
      {(panel?.kind === "broadcast" || panel?.kind === "sync-progress") && (
        <ManagedBroadcastModal
          context={target}
          job={panel.job}
          onClose={close}
          syncTaskId={panel.kind === "sync-progress" ? panel.taskId : undefined}
        />
      )}
      {panel?.kind === "children" && (
        <ManagedChildrenModal
          context={target}
          job={panel.job}
          onClose={close}
          onChanged={refresh}
          onEdit={(job) => setPanel({ kind: "edit", job })}
          onProgress={(job) => setPanel({ kind: "progress", job })}
        />
      )}
      {panel?.kind === "progress" && (
        <ManagedProgressModal
          context={target}
          job={panel.job}
          onClose={close}
          onChanged={refresh}
          initialOperation={
            data.operation?.job_id === panel.job.id ? data.operation : null
          }
          initialExecution={
            data.execution?.job_id === panel.job.id ? data.execution : null
          }
        />
      )}
    </>
  );
}

/** 工作区和角色变化时整体卸载子页面，旧弹窗不会借用新身份提交。 */
export default function SchedulerCronJobsPage() {
  const { t } = useTranslation();
  const user = useIframeStore((store) => store.userId);
  const source = useIframeStore((store) => store.source);
  const manager = useIframeStore((store) => store.manager);
  const admin = useIframeStore((store) => store.isSuperManager);
  const agent = useAgentStore((store) => store.selectedAgent);
  const actor = user || getUserId();
  const context = useMemo(
    () => ({
      actor_id: actor,
      tenant_id: actor,
      source_id: source || DEFAULT_SOURCE_ID,
      agent_id: agent,
    }),
    [actor, source, agent],
  );
  return (
    <div className={styles.cronJobsPage}>
      <PageHeader
        items={[{ title: t("nav.runCenter") }, { title: "定时任务（新）" }]}
      />
      <Tabs
        key={JSON.stringify([context, manager, admin])}
        className={managementStyles.workspaceTabs}
        size="small"
        tabBarStyle={{ marginBottom: 12 }}
        defaultActiveKey="jobs"
        destroyOnHidden
        items={[
          {
            key: "jobs",
            label: "定时任务",
            children: (
              <SchedulerCronWorkspace
                context={context}
                canForceDependencies={manager || admin}
              />
            ),
          },
          {
            key: "rechecks",
            label: "回检任务",
            children: <ManagedRechecksTable context={context} />,
          },
        ]}
      />
    </div>
  );
}
