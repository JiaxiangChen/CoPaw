import { useEffect, useRef, useState } from "react";
import { request } from "../../api/request";
import styles from "./index.module.less";

const categories: Record<string, { label: string; color: string }> = {
  system: { label: "System Prompt", color: "#3769c8" },
  developer: { label: "Developer 消息", color: "#5965a8" },
  tool_description: { label: "工具描述", color: "#2b8581" },
  user: { label: "用户消息", color: "#bd7c2d" },
  assistant: { label: "Assistant 消息", color: "#8c659f" },
  tool_call: { label: "工具调用", color: "#b55c57" },
  tool_result: { label: "工具结果", color: "#598345" },
  other: { label: "其他", color: "#748197" },
};

export default function InputTokenDistribution({
  runId,
  refreshKey,
}: {
  runId: string;
  refreshKey: number;
}) {
  const [data, setData] = useState<Record<string, number> | null>(null);
  const [failed, setFailed] = useState(false);
  const [hoveredCategory, setHoveredCategory] = useState<string | null>(null);
  const reload = useRef<(() => void) | null>(null);
  const lastRefresh = useRef(refreshKey);
  useEffect(() => {
    let active = true;
    let busy = false;
    let pending = false;
    setData(null);
    const load = async () => {
      if (busy) {
        pending = true;
        return;
      }
      busy = true;
      setFailed(false);
      try {
        const result = await request<{ categories: Record<string, number> }>(
          `/agent-observability/runs/${encodeURIComponent(
            runId,
          )}/input-token-distribution`,
        );
        if (active) setData(result.categories);
      } catch {
        if (active) setFailed(true);
      } finally {
        busy = false;
        if (active && pending) {
          pending = false;
          void load();
        }
      }
    };
    reload.current = () => void load();
    void load();
    return () => {
      active = false;
      reload.current = null;
    };
  }, [runId]);
  useEffect(() => {
    if (lastRefresh.current !== refreshKey) {
      lastRefresh.current = refreshKey;
      reload.current?.();
    }
  }, [refreshKey]);
  const items = Object.entries(data || {})
    .filter(([key, count]) => categories[key] && count > 0)
    .sort((a, b) => b[1] - a[1]);
  const total = items.reduce((sum, [, count]) => sum + count, 0);
  return (
    <section className={styles.tokenDistribution} aria-label="输入 Token 分布">
      <h2>输入 Token 分布</h2>
      {failed ? (
        <p>加载失败，请刷新重试</p>
      ) : data === null ? (
        <p>正在加载</p>
      ) : !total ? (
        <p>暂无数据</p>
      ) : (
        <>
          <div className={styles.tokenBar} aria-hidden="true">
            {items.map(([key, count]) => (
              <span
                key={key}
                className={
                  hoveredCategory === key
                    ? styles.tokenBarSegmentActive
                    : hoveredCategory
                    ? styles.tokenBarSegmentMuted
                    : undefined
                }
                onMouseEnter={() => setHoveredCategory(key)}
                onMouseLeave={() => setHoveredCategory(null)}
                style={{
                  width: `${(count / total) * 100}%`,
                  backgroundColor: categories[key].color,
                }}
              />
            ))}
          </div>
          <ul className={styles.tokenLegend}>
            {items.map(([key, count]) => (
              <li
                key={key}
                className={
                  hoveredCategory === key
                    ? styles.tokenLegendItemActive
                    : hoveredCategory
                    ? styles.tokenLegendItemMuted
                    : undefined
                }
                onMouseEnter={() => setHoveredCategory(key)}
                onMouseLeave={() => setHoveredCategory(null)}
              >
                <span
                  className={styles.tokenSwatch}
                  style={{ backgroundColor: categories[key].color }}
                  aria-hidden="true"
                />
                <span>{categories[key].label}</span>
                <strong>{count.toLocaleString()}</strong>
                <span>{((count / total) * 100).toFixed(1)}%</span>
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
