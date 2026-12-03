import dayjs from "dayjs";
import { Tag } from "antd";
import { Star } from "lucide-react";
import type { ManagedBatch } from "@/api/modules/managedBatchBoard";
import styles from "../CronBatchDispatch/index.module.less";

export const labels: Record<string, string> = {
  received: "已接收",
  pending: "等待处理",
  running: "运行中",
  completed: "已完成",
  failed: "失败",
  queued: "排队中",
  dispatching: "派发中",
  accepted: "已受理",
  success: "主执行成功",
  error: "执行失败",
  dispatch_failed: "派发未确认",
  skipped: "已跳过",
  cancelled: "已取消",
};
export function statusTag(status: string) {
  const colors: Record<string, string> = {
    error: "error",
    failed: "error",
    success: "success",
    completed: "success",
    queued: "processing",
    pending: "processing",
    accepted: "geekblue",
    dispatching: "blue",
    running: "blue",
    dispatch_failed: "warning",
    cancelled: "warning",
  };
  const color = colors[status] || "default";
  return <Tag color={color}>{labels[status] || status}</Tag>;
}
export function batchStatusTag(
  batch: Pick<ManagedBatch, "status" | "dependency_status">,
) {
  if (batch.dependency_status === "waiting") {
    return <Tag color="processing">等待依赖</Tag>;
  }
  if (batch.dependency_status === "exhausted") {
    return <Tag color="error">依赖等待超时</Tag>;
  }
  return statusTag(batch.status);
}
export function settledStatusTag(status: string, settled: string | null) {
  if (settled === "success") return <Tag color="success">子任务成功</Tag>;
  if (settled === "error") return <Tag color="error">子任务失败</Tag>;
  if (!settled && status === "success")
    return <Tag color="processing">等待子任务完成</Tag>;
  return (
    <Tag>
      {settled ? `子任务：${labels[settled] || settled}` : "子任务状态未确认"}
    </Tag>
  );
}
export const timeText = (value?: string | null) =>
  value ? dayjs(value).format("YYYY-MM-DD HH:mm:ss") : "-";

/** 关注等级星标；0 与缺失都表示未关注，不展示。 */
export function followLevelStars(level?: number | null) {
  const raw = typeof level === "number" ? level : 0;
  const value = Math.min(5, Math.max(0, raw));
  if (value < 1) return null;
  return (
    <span
      className={styles.followStars}
      aria-label={`关注等级 ${value}`}
      title={`关注等级 ${value}`}
    >
      {Array.from({ length: value }, (_, index) => (
        <Star
          key={index}
          size={12}
          fill="#f5b301"
          strokeWidth={0}
          aria-hidden="true"
        />
      ))}
    </span>
  );
}

export function batchPriority(level?: number | null, ratio?: number | null) {
  const stars = followLevelStars(level);
  if (typeof ratio !== "number" || ratio === 100) return stars;
  const label = `最大占用 Worker 比例 ${ratio}%`;
  return (
    <span className={styles.batchWorkerRatio}>
      {stars}
      {stars && <span aria-hidden="true"> | </span>}
      <span role="img" aria-label={label} title={label}>
        {ratio}%
      </span>
    </span>
  );
}
