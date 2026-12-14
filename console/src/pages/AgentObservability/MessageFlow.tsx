import { useEffect, useMemo, useRef, useState } from "react";
import { Button, Spin } from "antd";
import { Link, useLocation } from "react-router-dom";
import { request } from "../../api/request";
import { chatApi } from "../../api/modules/chat";
import { copyToClipboard } from "@/utils/clipboard";
import ModelMedia from "./ModelMedia";
import ToolIO from "./ToolIO";
import styles from "./messageFlow.module.less";

type Span = {
  span_id: string;
  attempt_id: string | null;
  parent_span_id?: string | null;
  span_type: string;
  operation: string;
  name: string;
  started_at: string | null;
  status: string | null;
  model_key?: string | null;
  input_tokens?: number | null;
  output_tokens?: number | null;
  model_input_state?: string | null;
  model_output_state?: string | null;
  tool_input_state?: string | null;
  tool_output_state?: string | null;
  subagent?: Record<string, unknown> | null;
  [key: string]: unknown;
};
type Relation = {
  relation_type: string;
  obs_run_id?: string;
  obs_attempt_id?: string;
  obs_span_id?: string;
  target_unavailable?: boolean;
};
type Event = {
  event_id: string;
  event_name: string;
  occurred_at: string | null;
  attempt_id: string | null;
  span_id?: string | null;
  approval_request_id?: string | null;
  content_state?: string | null;
  metadata?: { event_type?: string; links?: Relation[] };
};
type Snapshot = {
  status: string;
  reason?: string;
  payload?: Record<string, unknown>;
};
type EventPage = { items: Event[]; next_cursor: string | null };

const bodyStatus: Record<string, string> = {
  available: "正文已采集",
  pending: "正文写入中",
  not_saved: "正文未留存",
  unavailable: "正文暂不可用",
  oversize: "正文超限",
  compressed: "正文已压缩",
  snapshot_missing: "未找到正文快照",
  write_pending: "正文写入中",
  capture_disabled: "采集已关闭，未保存正文",
  capture_dropped: "正文采集已丢弃",
  capture_context_missing: "缺少正文采集上下文",
  adapter_unsupported: "Provider 正文采集暂不可用",
  storage_unavailable: "正文存储暂不可用",
  document_missing: "未找到正文快照",
  unknown: "缺失原因未知",
  too_large: "正文超过大小上限",
  content_compressed: "正文已压缩",
};

export default function MessageFlow({
  runId,
  chatKey,
  attemptId,
  spans,
  sourceKey,
  hasMoreSpans,
  loadingSpans,
  onLoadMoreSpans,
}: {
  runId: string;
  chatKey?: string | null;
  attemptId: string;
  spans: Span[];
  sourceKey: string;
  hasMoreSpans: boolean;
  loadingSpans: boolean;
  onLoadMoreSpans: () => void;
}) {
  const panel = useRef<HTMLElement>(null);
  const location = useLocation();
  const [events, setEvents] = useState<Event[]>([]);
  const [eventCursor, setEventCursor] = useState<string | null>(null);
  const [loadingEvents, setLoadingEvents] = useState(false);
  const [eventError, setEventError] = useState(false);
  const [eventRetry, setEventRetry] = useState(0);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [fullscreen, setFullscreen] = useState(false);
  const [copyStatus, setCopyStatus] = useState("");
  const [subagentSummaries, setSubagentSummaries] = useState<
    Record<string, string>
  >({});

  useEffect(() => {
    let active = true;
    setSubagentSummaries({});
    if (!chatKey) return;
    chatApi
      .getSubAgentRuns(chatKey)
      .then((snapshot) => {
        if (!active || snapshot.chat_id !== chatKey) return;
        setSubagentSummaries(
          Object.fromEntries(
            snapshot.runs.map((item) => [
              item.run_id,
              item.summary_preview || "",
            ]),
          ),
        );
      })
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, [chatKey]);

  useEffect(() => {
    let active = true;
    setEvents([]);
    setEventCursor(null);
    setEventError(false);
    setExpanded({});
    if (!attemptId) return;
    setLoadingEvents(true);
    const params = new URLSearchParams({ limit: "100" });
    request<EventPage>(
      `/agent-observability/runs/${encodeURIComponent(runId)}/events?${params}`,
    )
      .then((page) => {
        if (!active) return;
        setEvents(page.items.filter((item) => item.attempt_id === attemptId));
        setEventCursor(page.next_cursor);
      })
      .catch(() => {
        if (active) setEventError(true);
      })
      .finally(() => {
        if (active) setLoadingEvents(false);
      });
    return () => {
      active = false;
    };
  }, [runId, attemptId, sourceKey, eventRetry]);

  const loadMoreEvents = async () => {
    if (!eventCursor || loadingEvents) return;
    setLoadingEvents(true);
    setEventError(false);
    const params = new URLSearchParams({ limit: "100", cursor: eventCursor });
    try {
      const page = await request<EventPage>(
        `/agent-observability/runs/${encodeURIComponent(
          runId,
        )}/events?${params}`,
      );
      setEvents((old) => {
        const byId = new Map(old.map((item) => [item.event_id, item]));
        page.items
          .filter((item) => item.attempt_id === attemptId)
          .forEach((item) => byId.set(item.event_id, item));
        return [...byId.values()];
      });
      setEventCursor(page.next_cursor);
    } catch {
      setEventError(true);
    } finally {
      setLoadingEvents(false);
    }
  };

  const rows = useMemo(
    () =>
      [
        ...spans
          .filter((span) => span.attempt_id === attemptId)
          .map((span) => ({
            id: `span:${span.span_id}`,
            at: span.started_at || "",
            kind: "span" as const,
            value: span,
          })),
        ...events.map((event) => ({
          id: `event:${event.event_id}`,
          at: event.occurred_at || "",
          kind: "event" as const,
          value: event,
        })),
      ].sort((a, b) => {
        const aTime = microseconds(a.at);
        const bTime = microseconds(b.at);
        return aTime - bTime || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0);
      }),
    [attemptId, events, spans],
  );

  useEffect(() => {
    if (!fullscreen) return;
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !event.isComposing) {
        event.preventDefault();
        setFullscreen(false);
      }
    };
    document.addEventListener("keydown", closeOnEscape);
    return () => document.removeEventListener("keydown", closeOnEscape);
  }, [fullscreen]);

  const moveFocus = (offset: number) => {
    const entries = panel.current?.querySelectorAll<HTMLElement>(
      '[data-testid="message-flow-entry"]',
    );
    if (!entries?.length) return;
    const current = Array.from(entries).findIndex(
      (entry) => entry === document.activeElement,
    );
    const index = Math.max(0, Math.min(entries.length - 1, current + offset));
    entries[index].focus();
    entries[index].scrollIntoView?.({ block: "nearest" });
  };

  const copyFlow = async () => {
    const list = panel.current?.querySelector<HTMLElement>("ol");
    const text = list?.innerText || list?.textContent || "";
    setCopyStatus((await copyToClipboard(text)) ? "消息流已复制" : "复制失败");
  };

  return (
    <section
      ref={panel}
      className={`${styles.panel} ${fullscreen ? styles.fullscreen : ""}`}
      aria-label="消息流"
      tabIndex={0}
      role="region"
    >
      <div className={styles.toolbar}>
        <strong>消息流（语义视图）</strong>
        <span>Attempt 内按发生时间排列</span>
        <div className={styles.actions}>
          <Button size="small" onClick={() => void copyFlow()}>
            复制
          </Button>
          <Button size="small" onClick={() => setFullscreen((value) => !value)}>
            {fullscreen ? "退出全屏" : "全屏查看"}
          </Button>
        </div>
      </div>
      {copyStatus && (
        <span className={styles.copyStatus} role="status">
          {copyStatus}
        </span>
      )}
      <div className={styles.content}>
        {eventError && (
          <p role="alert" className={styles.error}>
            事件加载失败
            <Button
              size="small"
              onClick={() => setEventRetry((value) => value + 1)}
            >
              重试
            </Button>
          </p>
        )}
        {!rows.length && !loadingEvents && !loadingSpans && (
          <p className={styles.empty}>当前 Attempt 暂无消息流节点</p>
        )}
        <ol className={styles.timeline}>
          {rows.map(({ id, at, kind, value }) => {
            if (kind === "event") {
              const event = value as Event;
              return (
                <EventCard
                  key={id}
                  event={event}
                  runId={runId}
                  locationSearch={location.search}
                />
              );
            }
            const span = value as Span;
            const toggle = () =>
              setExpanded((old) => ({ ...old, [id]: !old[id] }));
            return (
              <li
                key={id}
                tabIndex={-1}
                className={`${styles.card} ${spanClass(span)}`}
                data-testid="message-flow-entry"
              >
                <time className={styles.time}>
                  {at ? new Date(at).toLocaleString() : "时间未记录"}
                </time>
                {span.span_type === "LLM" ? (
                  <ModelCard
                    runId={runId}
                    span={span}
                    sourceKey={sourceKey}
                    expanded={Boolean(expanded[id])}
                    onToggle={toggle}
                  />
                ) : span.span_type === "Tool" || span.tool_key ? (
                  <ToolCard
                    runId={runId}
                    span={span}
                    sourceKey={sourceKey}
                    expanded={Boolean(expanded[id])}
                    onToggle={toggle}
                  />
                ) : (
                  <SummaryCard
                    span={span}
                    resultSummary={
                      subagentSummaries[
                        String(span.subagent?.business_subagent_key || "")
                      ]
                    }
                  />
                )}
              </li>
            );
          })}
        </ol>
        {(loadingEvents || loadingSpans) && <Spin size="small" />}
        {hasMoreSpans && (
          <Button
            size="small"
            disabled={loadingSpans}
            onClick={onLoadMoreSpans}
          >
            加载更多执行节点
          </Button>
        )}
        {eventCursor && (
          <Button
            size="small"
            disabled={loadingEvents}
            onClick={() => void loadMoreEvents()}
          >
            加载更多事件
          </Button>
        )}
      </div>
      <div className={styles.flowActions}>
        <Button size="small" onClick={() => moveFocus(-1)}>
          ↑ 上一条
        </Button>
        <Button size="small" onClick={() => moveFocus(1)}>
          ↓ 下一条
        </Button>
      </div>
    </section>
  );
}

function spanClass(span: Span) {
  if (span.span_type === "LLM") return styles.modelCard;
  if (span.span_type === "Tool" || span.tool_key) return styles.toolCard;
  if (span.span_type === "SubAgent") return styles.subagentCard;
  return styles.operationCard;
}

function contentStatus(status?: string | null, reason?: string | null) {
  if (reason && bodyStatus[reason]) return bodyStatus[reason];
  if (status && bodyStatus[status]) return bodyStatus[status];
  return reason || status || "正文状态未记录";
}

function microseconds(value: string) {
  const milliseconds = Date.parse(value);
  if (!Number.isFinite(milliseconds)) return Number.POSITIVE_INFINITY;
  const fraction = value.match(/\.(\d+)(?:Z|[+-]\d{2}:?\d{2})?$/i)?.[1] || "";
  return milliseconds * 1000 + Number(fraction.padEnd(6, "0").slice(3, 6));
}

function SummaryCard({
  span,
  resultSummary,
}: {
  span: Span;
  resultSummary?: string;
}) {
  return (
    <>
      <header className={styles.cardHead}>
        <span className={styles.icon}>◉</span>
        <div>
          <strong>
            {span.span_type === "SubAgent" ? "SubAgent" : span.name}
          </strong>
          <small>{span.operation || span.span_type}</small>
        </div>
        <span className={styles.status}>{span.status || "状态未记录"}</span>
      </header>
      {span.span_type === "SubAgent" && (
        <div className={styles.cardBody}>
          <span>
            {String(span.subagent?.business_subagent_key || "后台子代理")}
          </span>
          <span>
            状态：
            {String(span.subagent?.result_status || span.status || "未知")}
          </span>
          <span>
            结果摘要：
            {String(
              span.subagent?.result_summary ||
                span.subagent?.summary ||
                resultSummary ||
                "未记录",
            )}
          </span>
        </div>
      )}
    </>
  );
}

function ModelCard({
  runId,
  span,
  sourceKey,
  expanded,
  onToggle,
}: {
  runId: string;
  span: Span;
  sourceKey: string;
  expanded: boolean;
  onToggle: () => void;
}) {
  const [snapshots, setSnapshots] = useState<{
    input?: Snapshot;
    output?: Snapshot;
  }>({});
  const endpoint = `/agent-observability/runs/${encodeURIComponent(
    runId,
  )}/spans/${encodeURIComponent(span.span_id)}/model-io`;
  useEffect(() => {
    let active = true;
    Promise.all(
      (["input", "output"] as const).map(async (direction) => {
        try {
          const snapshot = await request<Snapshot>(
            `${endpoint}?direction=${direction}`,
          );
          return [direction, snapshot] as const;
        } catch {
          return [direction, { status: "unavailable" }] as const;
        }
      }),
    ).then((entries) => {
      if (active) setSnapshots(Object.fromEntries(entries));
    });
    return () => {
      active = false;
    };
  }, [endpoint, sourceKey]);

  const inputPayload = snapshots.input?.payload;
  const rawMessages = Array.isArray(inputPayload?.messages)
    ? inputPayload.messages
    : isRecord(inputPayload?.kwargs) &&
      Array.isArray(inputPayload.kwargs.messages)
    ? inputPayload.kwargs.messages
    : [];
  const messages = rawMessages.filter(isRecord);
  const userMessages = messages.filter((message) => message.role === "user");
  const currentUserMessage = userMessages[userMessages.length - 1];
  const history = messages.filter((message) => message !== currentUserMessage);
  const output = modelOutputText(snapshots.output?.payload);
  const thinking = modelThinking(snapshots.output?.payload);

  return (
    <>
      {history.length > 0 && (
        <details className={styles.disclosure}>
          <summary>系统提示与历史上下文 · {history.length} 条</summary>
          <div className={styles.contextBody}>
            {history.map((message, index) => (
              <article
                className={styles.contextMessage}
                key={`${index}-${String(message.role)}`}
              >
                <strong>{roleLabel(message.role)}</strong>
                <div>{messageText(message.content)}</div>
              </article>
            ))}
          </div>
        </details>
      )}
      <article className={styles.userMessage}>
        <header className={styles.cardHead}>
          <span className={styles.icon}>♙</span>
          <strong>用户消息</strong>
          <span className={styles.status}>
            {currentUserMessage
              ? "来自已采集模型输入"
              : contentStatus(span.model_input_state)}
          </span>
        </header>
        {currentUserMessage && (
          <div className={styles.cardBody}>
            {messageText(currentUserMessage.content)}
            <ModelMedia
              value={currentUserMessage}
              endpoint={`${endpoint}/media?direction=input`}
            />
          </div>
        )}
      </article>
      <article className={styles.assistantMessage}>
        <header className={styles.cardHead}>
          <span className={styles.icon}>✧</span>
          <strong>模型输出</strong>
          <span className={styles.status}>
            {snapshots.output
              ? contentStatus(snapshots.output.status, snapshots.output.reason)
              : contentStatus(span.model_output_state)}
          </span>
          {typeof span.output_tokens === "number" && (
            <span className={styles.tokenBadge}>
              {span.output_tokens.toLocaleString()} Tokens
            </span>
          )}
        </header>
        {snapshots.output?.payload && (
          <div className={styles.cardBody}>
            {output}
            <ModelMedia
              value={snapshots.output.payload}
              endpoint={`${endpoint}/media?direction=output`}
            />
          </div>
        )}
        {thinking && (
          <details className={styles.disclosure}>
            <summary>思考过程（Thinking）· 可展开查看</summary>
            <div className={styles.contextBody}>{thinking}</div>
          </details>
        )}
        {snapshots.output?.status &&
          snapshots.output.status !== "available" && (
            <div className={styles.state}>
              {contentStatus(snapshots.output.status, snapshots.output.reason)}
            </div>
          )}
        {modelToolCalls(snapshots.output?.payload).length > 0 && (
          <div className={styles.cardBody}>
            <strong>工具调用</strong>
            {modelToolCalls(snapshots.output?.payload).map((tool, index) => (
              <details className={styles.toolSummary} key={index}>
                <summary>
                  {String(
                    tool.name || tool.function?.name || `工具调用 ${index + 1}`,
                  )}
                </summary>
                <pre>
                  {String(
                    tool.function?.arguments || tool.arguments || "参数未记录",
                  )}
                </pre>
              </details>
            ))}
          </div>
        )}
        <Button size="small" onClick={onToggle}>
          {expanded ? "收起本次模型输入" : "展开本次模型输入"}
        </Button>
        {expanded && (
          <details className={styles.disclosure} open>
            <summary>本次调用实际采集的完整输入</summary>
            <div className={styles.contextBody}>
              {snapshots.input?.status === "available" ? (
                <pre>{JSON.stringify(inputPayload, null, 2)}</pre>
              ) : (
                <span>
                  {contentStatus(
                    snapshots.input?.status || span.model_input_state,
                    snapshots.input?.reason,
                  )}
                </span>
              )}
            </div>
          </details>
        )}
      </article>
      <div className={styles.nodeMeta}>
        <span>{span.name}</span>
        <span>{span.model_key || "模型未记录"}</span>
        <span>{span.status || "状态未记录"}</span>
      </div>
    </>
  );
}

function ToolCard({
  runId,
  span,
  sourceKey,
  expanded,
  onToggle,
}: {
  runId: string;
  span: Span;
  sourceKey: string;
  expanded: boolean;
  onToggle: () => void;
}) {
  return (
    <>
      <header className={styles.cardHead}>
        <span className={styles.icon}>⌘</span>
        <div>
          <strong>工具执行 · {String(span.tool_key || span.name)}</strong>
          <small>{span.operation}</small>
        </div>
        <span className={styles.status}>{span.status || "状态未记录"}</span>
      </header>
      <div className={styles.cardBody}>
        参数：
        {contentStatus(span.tool_input_state)}
        {" · "}结果：
        {contentStatus(span.tool_output_state)}
      </div>
      <Button size="small" onClick={onToggle}>
        {expanded ? "收起工具正文" : "展开工具正文"}
      </Button>
      {expanded && (
        <ToolIO runId={runId} spanId={span.span_id} sourceKey={sourceKey} />
      )}
    </>
  );
}

function EventCard({
  event,
  runId,
  locationSearch,
}: {
  event: Event;
  runId: string;
  locationSearch: string;
}) {
  const links = event.metadata?.links || [];
  return (
    <li
      tabIndex={-1}
      className={`${styles.card} ${styles.eventCard}`}
      data-testid="message-flow-entry"
    >
      <time className={styles.time}>
        {event.occurred_at
          ? new Date(event.occurred_at).toLocaleString()
          : "时间未记录"}
      </time>
      <header className={styles.cardHead}>
        <span className={styles.icon}>◇</span>
        <strong>{event.event_name}</strong>
        <span className={styles.status}>
          {event.content_state ? contentStatus(event.content_state) : "事件"}
        </span>
      </header>
      {event.approval_request_id && (
        <ApprovalContent runId={runId} event={event} />
      )}
      {links.map((relation, index) => (
        <SubAgentRelation
          key={`${relation.relation_type}-${index}`}
          relation={relation}
          runId={runId}
          locationSearch={locationSearch}
        />
      ))}
    </li>
  );
}

function ApprovalContent({ runId, event }: { runId: string; event: Event }) {
  const [expanded, setExpanded] = useState(false);
  const [result, setResult] = useState<Snapshot | null>(null);
  const [loading, setLoading] = useState(false);
  const load = async () => {
    if (result) {
      setExpanded((value) => !value);
      return;
    }
    setLoading(true);
    try {
      const value = await request<Snapshot>(
        `/agent-observability/runs/${encodeURIComponent(
          runId,
        )}/events/${encodeURIComponent(event.event_id)}/content`,
      );
      setResult(value);
      setExpanded(true);
    } catch {
      setResult({ status: "unavailable" });
      setExpanded(true);
    } finally {
      setLoading(false);
    }
  };
  return (
    <div className={styles.cardBody}>
      <Button size="small" loading={loading} onClick={() => void load()}>
        {expanded ? "收起审批内容" : "按需读取审批内容"}
      </Button>
      {expanded && result && (
        <div className={styles.state}>
          {result.status === "available" ? (
            <pre>{JSON.stringify(result.payload, null, 2)}</pre>
          ) : (
            contentStatus(result.status, result.reason)
          )}
        </div>
      )}
    </div>
  );
}

function SubAgentRelation({
  relation,
  runId,
  locationSearch,
}: {
  relation: Relation;
  runId: string;
  locationSearch: string;
}) {
  const params = new URLSearchParams();
  if (relation.obs_attempt_id) params.set("attempt", relation.obs_attempt_id);
  if (relation.obs_span_id) params.set("span", relation.obs_span_id);
  if (new URLSearchParams(locationSearch).get("hideMenu") === "true") {
    params.set("hideMenu", "true");
  }
  if (
    relation.target_unavailable ||
    (!relation.obs_run_id && !relation.obs_attempt_id && !relation.obs_span_id)
  ) {
    return <span className={styles.cardBody}>SubAgent 关联目标不可用</span>;
  }
  const query = params.toString();
  return (
    <Link
      className={styles.relationLink}
      to={`/agent-observability/runs/${encodeURIComponent(
        relation.obs_run_id || runId,
      )}${query ? `?${query}` : ""}`}
    >
      SubAgent 状态与结果摘要 · 打开关联详情 ›
    </Link>
  );
}

function isRecord(value: unknown): value is Record<string, any> {
  return Boolean(value && typeof value === "object" && !Array.isArray(value));
}

function roleLabel(role: unknown) {
  const labels: Record<string, string> = {
    system: "系统提示",
    developer: "开发者指令",
    user: "历史用户消息",
    assistant: "历史模型消息",
    tool: "历史工具结果",
  };
  return typeof role === "string" ? labels[role] || role : "上下文消息";
}

function messageText(content: unknown): string {
  if (typeof content === "string") return content;
  if (Array.isArray(content)) {
    return content
      .map((item) => {
        if (typeof item === "string") return item;
        if (isRecord(item) && typeof item.text === "string") return item.text;
        if (isRecord(item) && typeof item.type === "string")
          return `[${item.type}]`;
        return "";
      })
      .filter(Boolean)
      .join("\n");
  }
  return content == null ? "正文未采集" : JSON.stringify(content);
}

function modelOutputText(payload: Record<string, unknown> | undefined) {
  if (!payload) return "";
  if (typeof payload.result === "string") return payload.result;
  const result = isRecord(payload.result) ? payload.result : null;
  if (typeof result?.content === "string") return result.content;
  if (Array.isArray(result?.content)) return messageText(result.content);
  const choices = Array.isArray(result?.choices) ? result.choices : [];
  return choices
    .map((choice) => {
      const message =
        isRecord(choice) && isRecord(choice.message) ? choice.message : null;
      return message ? messageText(message.content) : "";
    })
    .filter(Boolean)
    .join("\n");
}

function modelToolCalls(
  payload: Record<string, unknown> | undefined,
): Record<string, any>[] {
  if (!payload || !isRecord(payload.result)) return [];
  const choices = Array.isArray(payload.result.choices)
    ? payload.result.choices
    : [];
  return choices.flatMap((choice) => {
    const message =
      isRecord(choice) && isRecord(choice.message) ? choice.message : null;
    return message && Array.isArray(message.tool_calls)
      ? message.tool_calls.filter(isRecord)
      : [];
  });
}

function modelThinking(payload: Record<string, unknown> | undefined) {
  if (!payload) return "";
  const result = isRecord(payload.result) ? payload.result : null;
  const choices = Array.isArray(result?.choices) ? result.choices : [];
  const sections = choices.flatMap((choice) => {
    const message =
      isRecord(choice) && isRecord(choice.message) ? choice.message : null;
    if (!message) return [];
    const text = message.reasoning_content || message.thinking;
    if (typeof text === "string") return [text];
    const content = Array.isArray(message.content) ? message.content : [];
    return content.flatMap((block) => {
      if (!isRecord(block)) return [];
      const value = block.thinking || block.reasoning || block.summary;
      return typeof value === "string" ? [value] : [];
    });
  });
  return sections.join("\n");
}
