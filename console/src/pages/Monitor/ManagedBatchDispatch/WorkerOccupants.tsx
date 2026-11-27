import { useCallback, useEffect, useState } from "react";
import {
  Alert,
  Button,
  Modal,
  Pagination,
  Select,
  Space,
  Table,
  Tooltip,
} from "antd";
import type { ColumnsType } from "antd/es/table";
import {
  managedBatchBoard,
  type ManagedWorkerOccupant,
  type ManagedWorkerPool,
  type WorkerCleanupTargets,
} from "@/api/modules/managedBatchBoard";
import styles from "../CronBatchDispatch/index.module.less";
import workerStyles from "./workers.module.less";
import { labels, timeText } from "./format";
import { useBoardResource } from "./useBoardResource";

const PAGE_SIZE = 10;
const typeLabels: Record<string, string> = {
  daily_failure_retry: "整点补跑",
  batch_auto_retry: "批自动重试",
  batch_manual_retry: "批人工重跑",
  batch_retry: "批重跑",
  batch: "批首次执行",
  ordinary: "普通定时执行",
  manual: "手动执行",
  legacy_batch: "旧版批执行",
};

const columns: ColumnsType<ManagedWorkerOccupant> = [
  {
    title: "人员",
    width: 105,
    render: (_, row) => (
      <div className={styles.stackCell}>
        <strong title={row.tenant_name ?? undefined}>
          {row.tenant_name || "—"}
        </strong>
        <span title={row.tenant_id}>{row.tenant_id}</span>
      </div>
    ),
  },
  {
    title: "定时任务",
    width: 190,
    render: (_, row) => (
      <div className={styles.stackCell}>
        <strong title={row.job_name ?? undefined}>{row.job_name || "—"}</strong>
        <Tooltip title={row.job_id} trigger={["hover", "focus"]}>
          <span tabIndex={0}>{row.job_id}</span>
        </Tooltip>
      </div>
    ),
  },
  {
    title: "开始时间",
    width: 138,
    render: (_, row) =>
      row.started_at ? timeText(row.started_at) : "尚未开始",
  },
  {
    title: "类型 / 状态",
    width: 110,
    render: (_, row) => (
      <div className={styles.stackCell}>
        <strong>{typeLabels[row.execution_type] ?? row.execution_type}</strong>
        <span>
          {row.status === "waiting_subtasks"
            ? "等待子任务"
            : labels[row.status] ?? row.status}
        </span>
      </div>
    ),
  },
];

const poolKey = (pool: ManagedWorkerPool) =>
  JSON.stringify([pool.provider_id, pool.model_id]);

export default function WorkerOccupants({
  source,
  refresh,
  pools,
  onCleared,
}: {
  source: string;
  refresh: number;
  pools: ManagedWorkerPool[];
  onCleared: () => void;
}) {
  const [pool, setPool] = useState<ManagedWorkerPool>();
  const [page, setPage] = useState(1);
  const [revision, setRevision] = useState(0);
  const [targets, setTargets] = useState<WorkerCleanupTargets>();
  const [preparing, setPreparing] = useState(false);
  const [clearing, setClearing] = useState(false);
  const [notice, setNotice] = useState<{
    type: "success" | "error";
    message: string;
  }>();
  const load = useCallback(
    (signal: AbortSignal) => {
      void refresh;
      void revision;
      return managedBatchBoard.workerOccupants(
        source,
        { ...pool, page, page_size: PAGE_SIZE },
        signal,
      );
    },
    [source, pool, page, refresh, revision],
  );
  const { value, loading, error } = useBoardResource(load);
  const total = value?.total;
  useEffect(() => {
    if (total === undefined) return;
    setPage((current) =>
      Math.min(current, Math.max(1, Math.ceil(total / PAGE_SIZE))),
    );
  }, [total]);
  const poolOptions = new Map(pools.map((item) => [poolKey(item), item]));
  if (pool) poolOptions.set(poolKey(pool), pool);
  const targetCount = targets
    ? targets.managed.length + targets.legacy.length
    : 0;

  const prepareCleanup = async () => {
    setNotice(undefined);
    setPreparing(true);
    try {
      const snapshot = await managedBatchBoard.previewWorkerCleanup(
        source,
        pool,
      );
      if (snapshot.managed.length || snapshot.legacy.length) {
        setTargets(snapshot);
      } else {
        setNotice({ type: "success", message: "当前无可清理的 Worker 占用" });
        onCleared();
      }
    } catch {
      setNotice({ type: "error", message: "获取清理范围失败，请刷新后再试" });
    } finally {
      setPreparing(false);
    }
  };

  const confirmCleanup = async () => {
    if (!targets || clearing) return;
    setNotice(undefined);
    setClearing(true);
    try {
      const result = await managedBatchBoard.cleanupWorkers(source, targets);
      setTargets(undefined);
      setPage(1);
      setNotice({
        type: "success",
        message: `已清理 ${result.cleared} 条占用，跳过 ${result.skipped} 条`,
      });
      onCleared();
    } catch {
      setNotice({
        type: "error",
        message: "清理结果未确认，可重提当前确认范围",
      });
    } finally {
      setClearing(false);
    }
  };

  return (
    <article className={`${styles.panel} ${workerStyles.occupants}`}>
      <div className={styles.panelHeader}>
        <div>
          <h2>当前 Worker 占用{total === undefined ? "" : `（${total}）`}</h2>
          {value && <span>查询时间 {timeText(value.sampled_at)}</span>}
        </div>
        <Space wrap>
          <Button
            size="small"
            loading={loading}
            onClick={() => {
              setPage(1);
              setRevision((current) => current + 1);
            }}
          >
            刷新占用
          </Button>
          <Button
            size="small"
            danger
            loading={preparing}
            disabled={loading || Boolean(error) || !total}
            onClick={() => void prepareCleanup()}
          >
            清理占用
          </Button>
        </Space>
      </div>
      <Select
        aria-label="筛选占用模型池"
        placeholder="全部模型池"
        allowClear
        disabled={preparing || clearing}
        size="small"
        className={workerStyles.poolFilter}
        value={pool ? poolKey(pool) : undefined}
        options={[...poolOptions].map(([key, item]) => ({
          value: key,
          label: `${item.provider_id} / ${item.model_id}`,
        }))}
        onChange={(key) => {
          setPool(poolOptions.get(key));
          setPage(1);
        }}
      />
      {notice && !targets && <Alert {...notice} showIcon />}
      <div className={workerStyles.occupantsBody}>
        {error ? (
          <Alert type="error" message="Worker 占用查询失败，请刷新重试" />
        ) : (
          <Table
            size="small"
            rowKey="id"
            dataSource={value?.items ?? []}
            columns={columns}
            loading={loading}
            pagination={false}
            scroll={{ x: 543 }}
            locale={{ emptyText: loading ? "查询中" : "当前无 Worker 占用" }}
          />
        )}
      </div>
      <Pagination
        aria-label="Worker 占用分页"
        size="small"
        current={page}
        pageSize={PAGE_SIZE}
        total={total}
        onChange={setPage}
        showSizeChanger={false}
        hideOnSinglePage
      />
      <Modal
        title="清理 Worker 占用"
        open={Boolean(targets)}
        okText="确认清理"
        cancelText="取消"
        okButtonProps={{ danger: true }}
        cancelButtonProps={{ disabled: clearing }}
        confirmLoading={clearing}
        closable={!clearing}
        maskClosable={!clearing}
        keyboard={!clearing}
        onCancel={() => setTargets(undefined)}
        onOk={() => void confirmCleanup()}
      >
        <p>
          {pool ? `${pool.provider_id} / ${pool.model_id}` : "本来源全部模型池"}
          ，共 {targetCount} 条占用。
        </p>
        <p>
          仍在占用的执行将标记为失败，原因为「worker清理」，并设为不可重试。已启动的任务可能继续在后台执行。
        </p>
        {notice && <Alert {...notice} showIcon />}
      </Modal>
    </article>
  );
}
