import { useCallback, useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Checkbox,
  Select,
  Space,
  Spin,
  Table,
  Tooltip,
} from "antd";
import {
  managedBatchBoard,
  retryCandidates,
  type ManagedRetryBody,
  type ManagedRetryResult,
} from "../../../api/modules/managedBatchBoard";
import { useBoardResource } from "./useBoardResource";

const RETRY_GROUP_SIZE = 200;
// 页大小要整除重试组大小，避免同一页跨组。
const PAGE_SIZES = [5, 10, 20, 50, 100];

function readPending(key: string): ManagedRetryBody | null {
  try {
    return JSON.parse(sessionStorage.getItem(key) || "null");
  } catch {
    return null;
  }
}
function savePending(key: string, value: ManagedRetryBody | null) {
  try {
    if (value) sessionStorage.setItem(key, JSON.stringify(value));
    else sessionStorage.removeItem(key);
  } catch {
    /* 内存中的同一请求仍可重提。 */
  }
}

export default function FailurePanel({
  source,
  batchId,
  actor,
  onQueued,
}: {
  source: string;
  batchId: string;
  actor: string;
  onQueued: (result: ManagedRetryResult) => void;
}) {
  const storageKey = `managed-batch-retry:${JSON.stringify([
    source,
    actor,
    batchId,
  ])}`;
  const [types, setTypes] = useState<string[]>([]);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(PAGE_SIZES[0]);
  const [lastMatchedCount, setLastMatchedCount] = useState(0);
  const [refresh, setRefresh] = useState(0);
  const [stopped, setStopped] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [pending, setPending] = useState(() => readPending(storageKey));
  const [notice, setNotice] = useState<{
    type: "success" | "error";
    text: string;
  } | null>(null);
  const alive = useRef(false);
  const locked = useRef(false);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  const firstRow = (page - 1) * pageSize;
  const offset = Math.floor(firstRow / RETRY_GROUP_SIZE) * RETRY_GROUP_SIZE;
  const load = useCallback(
    (signal: AbortSignal) => {
      void refresh;
      return managedBatchBoard.failures(source, batchId, types, signal, offset);
    },
    [source, batchId, types, refresh, offset],
  );
  const preview = useBoardResource(load);
  const group = preview.value?.items;
  const matchedCount = preview.value?.matched_count ?? lastMatchedCount;
  useEffect(() => {
    if (!preview.value) return;
    const count = preview.value.matched_count;
    setLastMatchedCount(count);
    setPage((current) =>
      Math.min(current, Math.max(1, Math.ceil(count / pageSize))),
    );
  }, [preview.value, pageSize]);

  const startInGroup = firstRow - offset;
  const pageItems = group?.slice(startInGroup, startInGroup + pageSize);
  const retryableItems =
    group?.filter((item) => item.retryable !== false) ?? [];
  const danger = retryableItems.some((item) =>
    [
      "other",
      "outcome_unknown",
      "execution_timeout",
      "subtask_timeout",
    ].includes(item.failure_type),
  );
  const blocked =
    submitting ||
    (!pending &&
      (preview.loading ||
        !types.length ||
        !retryableItems.length ||
        (danger && !stopped)));
  const retryLabel = pending
    ? "核对并重提原请求"
    : `重试本组的 ${retryableItems.length} 个失败成员`;
  const retry = async () => {
    if (blocked || locked.current) return;
    const command = pending || {
      request_id: crypto.randomUUID(),
      candidates: retryCandidates(retryableItems),
      confirm_stopped: stopped,
    };
    locked.current = true;
    setSubmitting(true);
    setPending(command);
    savePending(storageKey, command);
    try {
      const result = await managedBatchBoard.retry(source, batchId, command);
      savePending(storageKey, null);
      if (!alive.current) return;
      setPending(null);
      setStopped(false);
      setNotice({
        type: "success",
        text: `已受理 ${result.queued} 个，跳过 ${result.skipped} 个${
          result.reused ? "（复用原请求结果）" : ""
        }`,
      });
      setRefresh((value) => value + 1);
      onQueued(result);
    } catch (error) {
      if (alive.current)
        setNotice({
          type: "error",
          text: `${
            error instanceof Error ? error.message : "请求未确认"
          }；保留原请求，请点击“核对并重提原请求”。`,
        });
    } finally {
      locked.current = false;
      if (alive.current) setSubmitting(false);
    }
  };
  return (
    <section aria-label="新版失败类型与重试">
      <Space direction="vertical" style={{ width: "100%" }}>
        <strong>失败类型统计（整个批次当前失败的逻辑成员）</strong>
        <Space wrap>
          {preview.value?.counts.map((item) => (
            <span key={item.failure_type}>
              {item.label}：{item.count}
            </span>
          ))}
        </Space>
        {pending && (
          <Alert
            type="warning"
            message="有待核对的人工重试请求，将使用原 request_id 和原候选重提，不根据新预览再次生成执行。"
          />
        )}
        <Select
          aria-label="选择重试失败类型"
          mode="multiple"
          style={{ width: "100%" }}
          placeholder="选择需要重试的失败类型"
          value={types}
          disabled={submitting || !!pending}
          options={preview.value?.counts.map((item) => ({
            value: item.failure_type,
            label: `${item.label} (${item.count})`,
          }))}
          onChange={(value) => {
            setTypes(value);
            setPage(1);
            setLastMatchedCount(0);
            setStopped(false);
          }}
        />
        {preview.error && <Alert type="error" message={preview.error} />}
        {matchedCount > RETRY_GROUP_SIZE && !!group?.length && (
          <Alert
            type="info"
            message={`共 ${matchedCount} 个匹配成员。当前分组为第 ${
              offset + 1
            }–${offset + group.length} 条，每次最多 ${RETRY_GROUP_SIZE} 个。`}
          />
        )}
        <Spin spinning={preview.loading}>
          <Table
            size="small"
            rowKey="member_id"
            dataSource={pageItems}
            pagination={{
              current: page,
              pageSize,
              total: matchedCount,
              pageSizeOptions: PAGE_SIZES,
              showSizeChanger: true,
              showTotal: (total) => `共 ${total} 条`,
              disabled: submitting,
              onChange: (nextPage, nextSize) => {
                const nextFirstRow = (nextPage - 1) * nextSize;
                if (
                  nextFirstRow < offset ||
                  nextFirstRow >= offset + RETRY_GROUP_SIZE
                )
                  setStopped(false);
                setPage(nextPage);
                setPageSize(nextSize);
              },
            }}
            scroll={{ x: 1120, y: 240 }}
            columns={[
              {
                title: "失败分类 / 公开错误码",
                width: 200,
                ellipsis: { showTitle: false },
                render: (_, item) => {
                  const label =
                    preview.value?.counts.find(
                      (value) => value.failure_type === item.failure_type,
                    )?.label || "其他错误";
                  const code =
                    item.settled_error_code || item.error_code || "-";
                  const text = `${label} · ${code}`;
                  return (
                    <Tooltip title={text}>
                      <span>{text}</span>
                    </Tooltip>
                  );
                },
              },
              {
                title: "执行 ID",
                dataIndex: "execution_id",
                width: 150,
                ellipsis: true,
              },
              {
                title: "用户",
                dataIndex: "tenant_id",
                width: 120,
                ellipsis: true,
              },
              {
                title: "重试次数",
                render: (_, item) => Math.max(0, item.business_attempt - 1),
                width: 90,
              },
              {
                title: "error_type",
                dataIndex: "error_type",
                width: 130,
                ellipsis: true,
                render: (value: string | null | undefined) => (
                  <Tooltip title={value ?? "-"}>{value ?? "-"}</Tooltip>
                ),
              },
              {
                title: "原始失败原因",
                width: 260,
                ellipsis: { showTitle: false },
                render: (_, item) => {
                  const message =
                    item.error_message ||
                    item.settled_error_code ||
                    item.error_code ||
                    "-";
                  return (
                    <Tooltip title={message}>
                      <span>{message}</span>
                    </Tooltip>
                  );
                },
              },
              {
                title: "原 / 当前版本",
                width: 120,
                ellipsis: true,
                render: (_, item) =>
                  `${item.execution_definition_version} / ${item.definition_version}`,
              },
              {
                title: "类型",
                width: 180,
                ellipsis: true,
                render: (_, item) => {
                  if (item.retryable === false) return "不可重试";
                  return item.transport_only
                    ? "运输重投（保留快照）"
                    : "业务重试（新快照）";
                },
              },
            ]}
          />
        </Spin>
        {danger && (
          <Checkbox
            checked={stopped}
            disabled={submitting || !!pending}
            onChange={(event) => setStopped(event.target.checked)}
          >
            已核对原执行及其子任务已停止，可重新执行
          </Checkbox>
        )}
        <Space>
          <Button
            type="primary"
            aria-label={retryLabel}
            disabled={Boolean(blocked)}
            loading={submitting}
            onClick={() => void retry()}
          >
            {retryLabel}
          </Button>
          <Button
            disabled={submitting || !!pending}
            onClick={() => {
              setStopped(false);
              setRefresh((value) => value + 1);
            }}
          >
            刷新预览
          </Button>
        </Space>
        {notice && <Alert type={notice.type} message={notice.text} showIcon />}
      </Space>
    </section>
  );
}
