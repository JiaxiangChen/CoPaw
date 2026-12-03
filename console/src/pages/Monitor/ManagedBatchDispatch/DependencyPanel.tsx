import { useCallback, useEffect, useState } from "react";
import { Alert, Table, Tag } from "antd";
import type { ColumnsType } from "antd/es/table";
import {
  managedBatchBoard,
  type ManagedDependencyCheck,
} from "@/api/modules/managedBatchBoard";
import { timeText } from "./format";

const REASON_LABEL: Record<string, string> = {
  not_ready: "未就绪",
  timeout: "超时",
  http_error: "HTTP 错误",
  invalid_json: "响应无法解析",
  missing_path: "判定路径不存在",
  value_mismatch: "取值不匹配",
  unavailable: "依赖不可用",
};

export function DependencyPanel({
  source,
  batchId,
}: {
  source: string;
  batchId: string;
}) {
  const [rows, setRows] = useState<ManagedDependencyCheck[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = useCallback(
    async (signal?: AbortSignal) => {
      setLoading(true);
      setError("");
      try {
        const data = await managedBatchBoard.dependencies(
          source,
          batchId,
          page,
          pageSize,
          signal,
        );
        setRows(data.items);
        setTotal(data.total);
      } catch (failure) {
        if (!signal?.aborted) {
          setError(
            failure instanceof Error ? failure.message : "依赖明细加载失败",
          );
        }
      } finally {
        if (!signal?.aborted) setLoading(false);
      }
    },
    [batchId, page, pageSize, source],
  );

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => controller.abort();
  }, [load]);

  const columns: ColumnsType<ManagedDependencyCheck> = [
    {
      title: "检查时间",
      dataIndex: "checked_at",
      width: 180,
      render: (value: string | null) => timeText(value),
    },
    {
      title: "依赖",
      dataIndex: "dependency_id",
      render: (value: string) => <code>{value}</code>,
    },
    {
      title: "结果",
      dataIndex: "ready",
      width: 100,
      render: (value: boolean) =>
        value ? <Tag color="success">就绪</Tag> : <Tag color="warning">未就绪</Tag>,
    },
    {
      title: "HTTP",
      dataIndex: "http_status",
      width: 90,
      render: (value: number | null) => value ?? "—",
    },
    {
      title: "耗时",
      dataIndex: "latency_ms",
      width: 100,
      render: (value: number | null) => (value == null ? "—" : `${value}ms`),
    },
    {
      title: "原因",
      dataIndex: "reason",
      width: 140,
      render: (value: string | null) =>
        value ? REASON_LABEL[value] ?? value : "—",
    },
    {
      title: "响应摘要",
      dataIndex: "response_digest",
      ellipsis: true,
      render: (value: string) => value || "—",
    },
  ];

  return (
    <div>
      {error ? <Alert type="error" showIcon message={error} /> : null}
      <Table<ManagedDependencyCheck>
        rowKey="check_id"
        size="small"
        loading={loading}
        columns={columns}
        dataSource={rows}
        locale={{ emptyText: "暂无依赖检查记录" }}
        pagination={{
          current: page,
          pageSize,
          total,
          showSizeChanger: true,
          onChange: (nextPage, nextSize) => {
            setPage(nextPage);
            setPageSize(nextSize);
          },
        }}
      />
    </div>
  );
}
