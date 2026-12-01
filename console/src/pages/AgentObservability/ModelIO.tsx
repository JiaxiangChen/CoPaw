import { useEffect, useRef, useState } from "react";
import { Button, Spin } from "antd";
import { request } from "../../api/request";
import styles from "./evidence.module.less";

type Result = { status: string; payload?: Record<string, unknown> };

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
    const version = ++generation.current;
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
      generation.current++;
    };
  }, [identity, runId, spanId, direction, retry]);

  const labels: Record<string, string> = {
    pending: "待写入",
    not_saved: "未留存",
    unavailable: "暂不可用",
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
        <p>
          <Spin size="small" /> 正在加载模型
          {direction === "input" ? "输入" : "输出"}
        </p>
      )}
      {!loading && result && result.status !== "available" && (
        <p role="status">
          {labels[result.status] || "状态未知"}{" "}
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
          {direction === "output" && result.payload?.result == null ? (
            <p>模型返回空内容</p>
          ) : (
            <details open>
              <summary>正文</summary>
              <pre>{JSON.stringify(result.payload, null, 2)}</pre>
            </details>
          )}
        </>
      )}
    </section>
  );
}
