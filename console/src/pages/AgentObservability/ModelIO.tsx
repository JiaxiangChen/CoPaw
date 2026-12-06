import { useEffect, useRef, useState } from "react";
import { Button, Spin } from "antd";
import { request } from "../../api/request";
import styles from "./evidence.module.less";
import ModelMedia from "./ModelMedia";

type Result = {
  status: string;
  capture?: string;
  reason?: string;
  model_io_state?: string | null;
  payload?: Record<string, unknown>;
};

function ContentBlock({ label, value }: { label: string; value: unknown }) {
  const [open, setOpen] = useState(false);
  return (
    <details onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>{label}</summary>
      {open && <pre>{JSON.stringify(value, null, 2)}</pre>}
    </details>
  );
}

function Payload({
  payload,
  direction,
  mediaEndpoint,
}: {
  payload: Record<string, unknown>;
  direction: "input" | "output";
  mediaEndpoint: string;
}) {
  if (direction === "input") {
    const kwargs = payload.kwargs;
    const requestMessages =
      typeof kwargs === "object" && kwargs !== null && "messages" in kwargs
        ? kwargs.messages
        : undefined;
    const messages = Array.isArray(payload.messages)
      ? payload.messages
      : Array.isArray(requestMessages)
      ? requestMessages
      : [];
    return (
      <>
        <ModelMedia value={messages} endpoint={mediaEndpoint} />
        {messages.map((message, index) => {
          const role =
            typeof message === "object" && message !== null && "role" in message
              ? String(message.role)
              : "消息";
          return (
            <ContentBlock
              key={index}
              label={`${index + 1}. ${role}`}
              value={message}
            />
          );
        })}
        {payload.args != null && (
          <ContentBlock label="位置参数" value={payload.args} />
        )}
        {payload.kwargs != null && (
          <ContentBlock label="工具与生成参数" value={payload.kwargs} />
        )}
      </>
    );
  }
  const output = payload.result;
  if (output == null)
    return (
      <p>
        {payload.completeness === "partial"
          ? "未收到模型输出"
          : "模型返回空内容"}
      </p>
    );
  const choices =
    typeof output === "object" && "choices" in output
      ? output.choices
      : undefined;
  if (Array.isArray(choices)) {
    if (choices.length === 0) return <p>模型返回空内容</p>;
    return (
      <>
        <ModelMedia value={output} endpoint={mediaEndpoint} />
        {choices.map((choice, index) => (
          <ContentBlock
            key={index}
            label={`结果 ${index + 1}`}
            value={choice}
          />
        ))}
      </>
    );
  }
  const content =
    typeof output === "object" && output !== null && "content" in output
      ? output.content
      : undefined;
  if (Array.isArray(content)) {
    if (content.length === 0) return <p>模型返回空内容</p>;
    return (
      <>
        <ModelMedia value={output} endpoint={mediaEndpoint} />
        {content.map((block, index) => (
          <ContentBlock key={index} label={`内容 ${index + 1}`} value={block} />
        ))}
        <ContentBlock label="完整结果" value={output} />
      </>
    );
  }
  return (
    <>
      <ModelMedia value={output} endpoint={mediaEndpoint} />
      <ContentBlock label="结果" value={output} />
    </>
  );
}

export default function ModelIO({
  runId,
  spanId,
  sourceKey,
}: {
  runId: string;
  spanId: string;
  sourceKey: string;
}) {
  const [direction, setDirection] = useState<"input" | "output">("input");
  const [result, setResult] = useState<Result | null>(null);
  const [loading, setLoading] = useState(false);
  const [retry, setRetry] = useState(0);
  const generation = useRef(0);
  const identity = JSON.stringify([runId, spanId, sourceKey]);

  useEffect(() => {
    setDirection("input");
  }, [identity]);

  useEffect(() => {
    const currentGeneration = generation;
    const version = ++currentGeneration.current;
    setResult(null);
    setLoading(true);
    const base = `/agent-observability/runs/${encodeURIComponent(
      runId,
    )}/spans/${encodeURIComponent(spanId)}/model-io`;
    request<Result>(`${base}?direction=${direction}`)
      .then((value) => {
        if (generation.current === version) setResult(value);
      })
      .catch(() => {
        if (generation.current === version)
          setResult({ status: "unavailable" });
      })
      .finally(() => {
        if (generation.current === version) setLoading(false);
      });
    return () => {
      currentGeneration.current++;
    };
  }, [identity, runId, spanId, direction, retry]);

  const labels: Record<string, string> = {
    pending: "待写入",
    not_saved: "未留存",
    unavailable: "暂不可用",
  };
  const reasons: Record<string, string> = {
    write_pending: "正文仍在等待写入",
    adapter_unsupported: "Provider 正文采集暂不可用",
    capture_disabled: "采集已关闭，未保存正文",
    capture_dropped: "正文采集已丢弃（队列或写入失败）",
    capture_context_missing: "缺少正文采集上下文",
    storage_unavailable: "正文存储暂不可用",
    snapshot_missing: "已尝试写入，但未读到快照",
    unknown: "缺失原因未知",
  };
  return (
    <section aria-label="模型输入输出" className={styles.evidence}>
      <div>
        <Button
          size="small"
          type={direction === "input" ? "primary" : "default"}
          onClick={() => setDirection("input")}
        >
          输入
        </Button>{" "}
        <Button
          size="small"
          type={direction === "output" ? "primary" : "default"}
          onClick={() => setDirection("output")}
        >
          输出
        </Button>
      </div>
      {loading && (
        <div role="status">
          <Spin size="small" /> 正在加载模型
          {direction === "input" ? "输入" : "输出"}
        </div>
      )}
      {!loading && result && result.status !== "available" && (
        <p role="status">
          {result.reason
            ? `${labels[result.status] || "状态未知"} · ${
                reasons[result.reason] || result.reason
              }`
            : result.capture === "unsupported"
            ? "Provider 正文采集暂不可用"
            : labels[result.status] || "状态未知"}{" "}
          {result.status === "unavailable" && (
            <Button size="small" onClick={() => setRetry((value) => value + 1)}>
              重试
            </Button>
          )}
        </p>
      )}
      {!loading && result?.status === "available" && (
        <>
          {result.payload?.completeness === "partial" && <p>部分输出</p>}
          {result.payload && (
            <Payload
              payload={result.payload}
              direction={direction}
              mediaEndpoint={`/agent-observability/runs/${encodeURIComponent(
                runId,
              )}/spans/${encodeURIComponent(
                spanId,
              )}/model-io/media?direction=${direction}`}
            />
          )}
        </>
      )}
    </section>
  );
}
