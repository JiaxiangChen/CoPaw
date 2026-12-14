import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import { Button, Checkbox, Modal, Spin } from "antd";
import { Copy, Maximize2 } from "lucide-react";
import { request } from "../../api/request";
import { copyToClipboard } from "@/utils/clipboard";
import styles from "./snapshotViewer.module.less";

export type Direction = "input" | "output";
type Summary = { label: string; value: string | number }[];

type Result = {
  status: string;
  reason?: string;
  capture?: string;
  payload?: Record<string, unknown>;
};

const reasons: Record<string, string> = {
  write_pending: "正文仍在等待写入",
  adapter_unsupported: "Provider 正文采集暂不可用",
  capture_disabled: "采集已关闭，未保存正文",
  capture_dropped: "正文采集已丢弃（队列或写入失败）",
  capture_context_missing: "缺少正文采集上下文",
  storage_unavailable: "正文存储暂不可用",
  snapshot_missing: "已尝试写入，但未读到快照",
  document_missing: "未读到正文快照",
  unknown: "缺失原因未知",
};

function statusText(result: Result) {
  if (result.reason === "oversize") return "内容超过单文档上限，未留存";
  if (result.capture === "unsupported" && !result.reason)
    return "Provider 正文采集暂不可用";
  const labels: Record<string, string> = {
    pending: "待写入",
    not_saved: "未留存",
    unavailable: "正文暂不可用",
  };
  const label = labels[result.status] ?? "状态未知";
  return result.reason
    ? `${label} · ${reasons[result.reason] ?? result.reason}`
    : label;
}

function RawSnapshot({
  value,
  wrap,
  onWrap,
}: {
  value: unknown;
  wrap: boolean;
  onWrap: (value: boolean) => void;
}) {
  const text = useMemo(() => JSON.stringify(value, null, 2), [value]);
  const [feedback, setFeedback] = useState("");
  if (text === undefined) return <p role="status">快照没有正文</p>;
  return (
    <>
      <div className={styles.toolbar}>
        <Checkbox
          checked={wrap}
          onChange={(event) => onWrap(event.target.checked)}
        >
          自动换行
        </Checkbox>
        <Button
          size="small"
          icon={<Copy size={14} />}
          onClick={async () => {
            try {
              setFeedback(
                (await copyToClipboard(text)) ? "已复制原始正文" : "复制失败",
              );
            } catch {
              setFeedback("复制失败");
            }
          }}
        >
          复制
        </Button>
        <span role="status">{feedback}</span>
      </div>
      <pre className={wrap ? styles.wrapped : styles.unwrapped}>{text}</pre>
    </>
  );
}

export default function SnapshotViewer({
  endpoint,
  kind,
  summary = [],
  children,
}: {
  endpoint: string;
  kind: "模型" | "工具";
  summary?: Summary;
  children: (value: unknown, direction: Direction) => ReactNode;
}) {
  const [direction, setDirection] = useState<Direction>("input");
  const raw = true;
  const [wrap, setWrap] = useState(true);
  const [expanded, setExpanded] = useState(false);
  const [retry, setRetry] = useState(0);
  const url = `${endpoint}?direction=${direction}`;
  const [loaded, setLoaded] = useState<{
    url: string;
    retry: number;
    result: Result;
  }>();
  const result =
    loaded?.url === url && loaded.retry === retry ? loaded.result : undefined;
  useEffect(() => {
    let active = true;
    request<Result>(url)
      .then(
        (value) => value,
        () => ({ status: "unavailable" }),
      )
      .then((result) => {
        if (active) setLoaded({ url, retry, result });
      });
    return () => {
      active = false;
    };
  }, [url, retry]);

  const [container] = useState(() => document.createElement("div"));
  const body = useRef<HTMLDivElement>(null);
  const position = useRef({ top: 0, left: 0 });
  const expandButton = useRef<HTMLButtonElement>(null);
  const attach = useCallback(
    (host: HTMLDivElement | null) => {
      if (!host) return;
      host.appendChild(container);
      if (body.current) {
        body.current.scrollTop = position.current.top;
        body.current.scrollLeft = position.current.left;
      }
    },
    [container],
  );
  const changeSize = useCallback((value: boolean) => {
    if (body.current) {
      position.current = {
        top: body.current.scrollTop,
        left: body.current.scrollLeft,
      };
    }
    setExpanded(value);
  }, []);

  useEffect(() => {
    if (!expanded) return;
    // The node inspector can itself be a drawer with an Escape handler.
    const closeReader = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.isComposing) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      changeSize(false);
    };
    document.addEventListener("keydown", closeReader, true);
    return () => document.removeEventListener("keydown", closeReader, true);
  }, [expanded, changeSize]);

  const value = kind === "工具" ? result?.payload?.payload : result?.payload;
  const title = `${kind}输入输出`;
  const content = (
    <section className={styles.viewer} aria-label={title}>
      {summary.length > 0 && (
        <div className={styles.summary} aria-label="节点摘要">
          {summary.map(({ label, value }) => (
            <div key={label}>
              <span>{label}</span>
              <strong>{value}</strong>
            </div>
          ))}
        </div>
      )}
      <div className={styles.toolbar}>
        <div className={styles.segment} role="group" aria-label="快照方向">
          {(["input", "output"] as const).map((option) => (
            <button
              key={option}
              type="button"
              aria-pressed={direction === option}
              onClick={() => setDirection(option)}
            >
              {option === "input" ? "输入" : "输出"}
            </button>
          ))}
        </div>
        {!expanded && (
          <Button
            ref={expandButton}
            size="small"
            icon={<Maximize2 size={14} />}
            onClick={() => changeSize(true)}
          >
            展开查看
          </Button>
        )}
      </div>
      <div
        ref={body}
        className={styles.body}
        data-expanded={expanded}
        tabIndex={0}
        role="region"
        aria-label="快照正文"
      >
        {!result ? (
          <div className={styles.state} role="status">
            <Spin size="small" /> 正在加载{kind}
            {direction === "input" ? "输入" : "输出"}
          </div>
        ) : result.status !== "available" ? (
          <div className={styles.state} role="status">
            {statusText(result)}
            {(result.status === "unavailable" ||
              result.status === "pending") && (
              <Button size="small" onClick={() => setRetry((n) => n + 1)}>
                {result.status === "pending" ? "刷新" : "重试"}
              </Button>
            )}
          </div>
        ) : (
          <>
            {kind === "模型" && result.payload?.completeness === "partial" && (
              <p className={styles.notice} role="status">
                部分输出
              </p>
            )}
            {raw ? (
              <RawSnapshot
                key={url}
                value={value}
                wrap={wrap}
                onWrap={setWrap}
              />
            ) : (
              children(value, direction)
            )}
          </>
        )}
      </div>
    </section>
  );

  return (
    <>
      {!expanded && <div ref={attach} />}
      {createPortal(content, container)}
      <Modal
        title={title}
        open={expanded}
        footer={null}
        keyboard={false}
        width={960}
        focusTriggerAfterClose={false}
        afterClose={() => expandButton.current?.focus()}
        onCancel={() => changeSize(false)}
      >
        {expanded && <div ref={attach} />}
      </Modal>
    </>
  );
}
