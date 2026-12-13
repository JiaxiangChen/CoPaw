import { useEffect, useMemo, useState } from "react";
import { Button, Spin } from "antd";
import { Link } from "react-router-dom";
import { request } from "../../api/request";

type Span = {
  span_id: string;
  attempt_id: string | null;
  span_type: string;
  operation: string;
  name: string;
  started_at: string | null;
  status: string | null;
  [key: string]: unknown;
};
type Event = {
  event_id: string;
  event_name: string;
  occurred_at: string | null;
  attempt_id: string | null;
  span_id?: string | null;
  approval_request_id?: string | null;
  content_state?: string | null;
  metadata?: {
    links?: {
      relation_type: string;
      obs_run_id?: string;
      target_unavailable?: boolean;
    }[];
  };
};

export default function MessageFlow({
  runId,
  attemptId,
  spans,
  sourceKey,
}: {
  runId: string;
  attemptId: string;
  spans: Span[];
  sourceKey: string;
}) {
  const [events, setEvents] = useState<Event[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(false);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  useEffect(() => {
    let active = true;
    setEvents([]);
    setError(false);
    if (!attemptId) return;
    setLoading(true);
    request<{ items: Event[]; next_cursor: string | null }>(
      `/agent-observability/runs/${encodeURIComponent(runId)}/events?limit=500`,
    )
      .then((page) => {
        if (active)
          setEvents(page.items.filter((item) => item.attempt_id === attemptId));
      })
      .catch(() => {
        if (active) setError(true);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [runId, attemptId, sourceKey]);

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
        const aTime = Date.parse(a.at);
        const bTime = Date.parse(b.at);
        return (
          (Number.isFinite(aTime) ? aTime : Number.POSITIVE_INFINITY) -
            (Number.isFinite(bTime) ? bTime : Number.POSITIVE_INFINITY) ||
          a.id.localeCompare(b.id)
        );
      }),
    [attemptId, events, spans],
  );

  return (
    <section
      aria-label="消息流"
      style={{ maxHeight: "65vh", overflow: "auto", minWidth: 0, padding: 16 }}
    >
      {loading && <Spin />}
      {error && <p role="alert">消息流暂不可用</p>}
      {!loading && !error && !rows.length && <p>当前 Attempt 暂无消息流节点</p>}
      <ol style={{ listStyle: "none", padding: 0, margin: 0 }}>
        {rows.map(({ id, at, kind, value }) => {
          const span = kind === "span" ? (value as Span) : null;
          const event = kind === "event" ? (value as Event) : null;
          const node = span
            ? `${span.span_type} · ${span.name}`
            : event!.event_name;
          const relation = event?.metadata?.links?.find(
            (link) => link.relation_type === "starts_subagent",
          );
          return (
            <li
              key={id}
              style={{
                borderLeft: "2px solid #cbd5e1",
                margin: "0 0 12px 8px",
                padding: "0 12px 12px",
              }}
            >
              <time>{at ? new Date(at).toLocaleString() : "时间未记录"}</time>
              <h3>{node}</h3>
              {span && (
                <p>
                  {span.status || "状态未记录"}
                  {typeof span.model_key === "string"
                    ? ` · ${span.model_key}`
                    : ""}
                </p>
              )}
              {span?.span_type === "LLM" && (
                <p>
                  输入正文：{String(span.model_input_state || "未记录")} ·
                  输出正文：
                  {String(span.model_output_state || "未记录")}
                </p>
              )}
              {event?.content_state && <p>正文状态：{event.content_state}</p>}
              {event?.approval_request_id && (
                <ApprovalBody runId={runId} eventId={event.event_id} />
              )}
              {relation &&
                (relation.obs_run_id && !relation.target_unavailable ? (
                  <Link
                    to={`/agent-observability/runs/${encodeURIComponent(
                      relation.obs_run_id,
                    )}`}
                  >
                    打开 SubAgent Run
                  </Link>
                ) : (
                  <span>SubAgent 目标不可用</span>
                ))}
              {span && span.span_type === "LLM" && (
                <>
                  <Button
                    size="small"
                    onClick={() =>
                      setExpanded((old) => ({ ...old, [id]: !old[id] }))
                    }
                  >
                    {expanded[id] ? "收起模型内容" : "展开已采集模型内容"}
                  </Button>
                  {expanded[id] && <ModelContent runId={runId} span={span} />}
                </>
              )}
            </li>
          );
        })}
      </ol>
    </section>
  );
}

function ModelContent({ runId, span }: { runId: string; span: Span }) {
  const [values, setValues] = useState<
    Record<string, { status: string; reason?: string; payload?: unknown }>
  >({});
  useEffect(() => {
    let active = true;
    const base = `/agent-observability/runs/${encodeURIComponent(
      runId,
    )}/spans/${encodeURIComponent(span.span_id)}/model-io`;
    Promise.all(
      ["input", "output"].map(async (direction) => {
        try {
          const result = await request<{
            status: string;
            reason?: string;
            payload?: unknown;
          }>(`${base}?direction=${direction}`);
          return [direction, result] as const;
        } catch {
          return [direction, { status: "unavailable" }] as const;
        }
      }),
    ).then((entries) => {
      if (active) setValues(Object.fromEntries(entries));
    });
    return () => {
      active = false;
    };
  }, [runId, span.span_id]);
  return (
    <div>
      {(["input", "output"] as const).map((direction) => {
        const result = values[direction];
        const stateKey =
          direction === "input" ? "model_input_state" : "model_output_state";
        return (
          <details key={direction}>
            <summary>
              {direction === "input" ? "模型输入" : "模型输出"} ·{" "}
              {result
                ? result.status === "available"
                  ? "已读取"
                  : result.reason || result.status
                : String(span[stateKey] || "未读取")}
            </summary>
            {result?.status === "available" && (
              <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
                {JSON.stringify(result.payload, null, 2)}
              </pre>
            )}
          </details>
        );
      })}
    </div>
  );
}

function ApprovalBody({ runId, eventId }: { runId: string; eventId: string }) {
  const [body, setBody] = useState("");
  const [status, setStatus] = useState("");
  const load = async () => {
    try {
      const result = await request<{
        status: string;
        reason?: string;
        payload?: unknown;
      }>(
        `/agent-observability/runs/${encodeURIComponent(
          runId,
        )}/events/${encodeURIComponent(eventId)}/content`,
      );
      setStatus(result.reason || result.status);
      if (result.status === "available")
        setBody(JSON.stringify(result.payload, null, 2));
    } catch {
      setStatus("暂不可用");
    }
  };
  return (
    <div>
      <Button size="small" onClick={() => void load()}>
        按需读取审批内容
      </Button>
      {status && <p role="status">{status}</p>}
      {body && <pre>{body}</pre>}
    </div>
  );
}
