import { useEffect, useRef, useState } from "react";
import { Alert, Button, Checkbox, Spin, Tag } from "antd";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";
import { request } from "../../api/request";
import { useIframeStore } from "../../stores/iframeStore";
import { DEFAULT_SOURCE_ID } from "../../constants/identity";
import styles from "./index.module.less";

type SessionItem = {
  chat_id: string;
  session_id: string;
  title: string;
  tenant_id: string;
  agent_id: string;
  source_id: string;
  updated_at: string;
  status: string;
};
type TurnRun = {
  obs_run_id: string;
  status: string | null;
  quality: string | null;
  capture_enabled: boolean;
  started_at: string | null;
  ended_at: string | null;
  error_span_count: number | null;
  anomalies: string[];
};
type TurnItem = {
  question_id: string;
  order: number;
  business_status: string;
  turn_status: string;
  observation_status: string;
  question_preview: string | null;
  created_at: string | null;
  runs: TurnRun[];
  anomalies: string[];
  anomaly_nodes?: {
    kind: string;
    name: string;
    duration_us: number | null;
    obs_run_id: string;
    attempt_id: string;
    span_id: string;
  }[];
  policy_blocked: boolean;
  user_stopped: boolean;
  has_anomaly: boolean;
  previous_question_id: string | null;
  next_question_id: string | null;
};
type TurnPage = {
  chat: SessionItem;
  observation_status: "available" | "unavailable";
  diagnostics_status: "available" | "unavailable" | "truncated" | "partial";
  items: TurnItem[];
  next_cursor: string | null;
  total_turn_count: number | null;
  filtered_turn_count: number | null;
  has_anomaly_filter: boolean;
  unlinked_run_count: number | null;
  coverage_status?: TurnPage["diagnostics_status"] | null;
  generated_at: string;
};
type UnlinkedRun = {
  obs_run_id: string;
  status: string | null;
  quality: string | null;
  session_id: string | null;
  question_id: string | null;
  reason: string;
};
type UnlinkedRuns = {
  observation_status: string;
  items: UnlinkedRun[];
  next_cursor?: string | null;
};

const BUSINESS_LABEL: Record<string, string> = {
  succeeded: "成功",
  failed: "失败",
  timed_out: "超时",
  rejected: "已拒绝",
  cancelled: "已停止",
  running: "执行中",
  unknown: "未知",
};
const OBSERVATION_LABEL: Record<string, string> = {
  linked: "已关联",
  not_collected: "未关联",
  capture_disabled: "采集关闭",
  pending: "等待结束",
  running: "执行中",
  terminal_unobserved: "Run 终态未观测",
  projection_pending: "等待投影",
  partial: "部分记录",
  unknown: "未知",
};
const ANOMALY_LABEL: Record<string, string> = {
  business_failed: "业务失败",
  model_timeout: "模型超时",
  model_retry: "模型重试",
  model_error: "模型错误",
  tool_timeout: "工具超时",
  tool_failure: "工具失败",
  hook_failure: "Hook 异常",
  guard_failure: "Guard 异常",
  run_failed: "执行失败",
  subagent_failure: "子代理失败",
};
const REASON_LABEL: Record<string, string> = {
  unmatched_question: "问题标识不匹配",
  session_mismatch: "会话标识不匹配",
  missing_question_identity: "缺少问题标识",
};
const date = (v: string | null) => (v ? new Date(v).toLocaleString() : "—");

export default function SessionTimeline() {
  const source = useIframeStore((s) => s.source);
  const userId = useIframeStore((s) => s.userId);
  const manager = useIframeStore((s) => s.manager);
  const admin = useIframeStore((s) => s.isSuperManager);
  const { chatId } = useParams();
  const location = useLocation();
  const params = new URLSearchParams(location.search);
  const scopeKey = JSON.stringify([
    chatId,
    source,
    userId,
    manager,
    admin,
    params.get("tenant_id"),
    params.get("tenant_id") ? params.get("agent_id") : null,
  ]);
  return (
    <TimelineView
      key={scopeKey}
      allowed={manager || admin}
      source={source || DEFAULT_SOURCE_ID}
    />
  );
}

function TimelineView({
  allowed,
  source,
}: {
  allowed: boolean;
  source: string;
}) {
  const { chatId = "" } = useParams();
  const location = useLocation();
  const navigate = useNavigate();
  const params = new URLSearchParams(location.search);
  const embedded = params.get("hideMenu") === "true" ? "?hideMenu=true" : "";
  const anomaly = params.get("anomaly") === "true";
  const focus = params.get("focus") || "";
  const cursor = params.get("cursor") || "";
  const tenantId = params.get("tenant_id") || "";
  const agentId = tenantId ? params.get("agent_id") || "" : "";
  const [page, setPage] = useState<TurnPage | null>(null);
  const focusedTurn = useRef<HTMLLIElement>(null);
  const unlinkedFocus = params.get("unlinked_focus");
  const focusedUnlinked = useRef<HTMLLIElement>(null);
  const [unlinkedOpen, setUnlinkedOpen] = useState(Boolean(unlinkedFocus));
  const [unlinked, setUnlinked] = useState<UnlinkedRuns | null>(null);
  const [unlinkedCursor, setUnlinkedCursor] = useState(
    params.get("unlinked_cursor") || "",
  );
  useEffect(() => {
    if (unlinked && unlinkedFocus)
      focusedUnlinked.current?.scrollIntoView?.({ block: "nearest" });
  }, [unlinked, unlinkedFocus]);
  const [unlinkedLoading, setUnlinkedLoading] = useState(false);
  const [unlinkedError, setUnlinkedError] = useState(false);
  const [unlinkedRetry, setUnlinkedRetry] = useState(0);
  const [error, setError] = useState<
    "missing" | "invalid" | "forbidden" | "unavailable" | null
  >(null);
  const [retry, setRetry] = useState(0);
  const summary = useRef<{
    retry: number;
    count: number | null;
    total: number | null;
    status: TurnPage["diagnostics_status"] | null;
  } | null>(null);
  useEffect(() => {
    if (!allowed || !chatId) return;
    let active = true;
    setPage(null);
    setError(null);
    const query = new URLSearchParams({ limit: "50" });
    const includeSummary = summary.current?.retry !== retry;
    if (!includeSummary) query.set("include_summary", "false");
    if (anomaly) query.set("anomaly", "true");
    if (focus) query.set("focus", focus);
    if (cursor) query.set("cursor", cursor);
    if (tenantId) query.set("tenant_id", tenantId);
    if (agentId) query.set("agent_id", agentId);
    const base = `/agent-observability/sessions/${encodeURIComponent(chatId)}`;
    request<TurnPage>(`${base}/turns?${query}`)
      .then((value) => {
        if (!active) return;
        if (includeSummary) {
          summary.current = {
            retry,
            count: value.unlinked_run_count,
            total: value.total_turn_count,
            status: value.coverage_status ?? value.diagnostics_status,
          };
        }
        setPage(value);
      })
      .catch((e: Error & { status?: number }) => {
        if (!active) return;
        setError(
          e.status === 404
            ? "missing"
            : e.status === 400 || e.status === 422
            ? "invalid"
            : e.status === 403
            ? "forbidden"
            : "unavailable",
        );
      });
    return () => {
      active = false;
    };
  }, [allowed, anomaly, chatId, cursor, focus, retry, tenantId, agentId]);
  useEffect(() => {
    if (focus && page)
      focusedTurn.current?.scrollIntoView?.({ block: "center" });
  }, [focus, page]);
  const hasUnlinked = (summary.current?.count ?? 0) > 0;
  const diagnosticsStatus =
    page?.diagnostics_status === "available"
      ? summary.current?.status ?? page.diagnostics_status
      : page?.diagnostics_status;
  useEffect(() => {
    if (!allowed || !chatId || !unlinkedOpen) return;
    let active = true;
    setUnlinkedLoading(true);
    setUnlinkedError(false);
    const query = new URLSearchParams({ limit: "100" });
    if (unlinkedCursor) query.set("cursor", unlinkedCursor);
    if (tenantId) query.set("tenant_id", tenantId);
    if (agentId) query.set("agent_id", agentId);
    const base = `/agent-observability/sessions/${encodeURIComponent(chatId)}`;
    request<UnlinkedRuns>(`${base}/unlinked-runs?${query}`)
      .then((value) => {
        if (!active) return;
        if (value.observation_status === "unavailable") {
          setUnlinkedError(true);
          return;
        }
        setUnlinked(value);
      })
      .catch(() => {
        if (active) setUnlinkedError(true);
      })
      .finally(() => {
        if (active) setUnlinkedLoading(false);
      });
    return () => {
      active = false;
    };
  }, [
    allowed,
    chatId,
    unlinkedOpen,
    unlinkedCursor,
    unlinkedRetry,
    tenantId,
    agentId,
  ]);
  const updateQuery = (next: URLSearchParams) => {
    if (tenantId) next.set("tenant_id", tenantId);
    if (agentId) next.set("agent_id", agentId);
    for (const key of ["list_search", "list_focus"]) {
      const value = params.get(key);
      if (value) next.set(key, value);
    }
    navigate({
      pathname: `/agent-observability/sessions/${encodeURIComponent(chatId)}`,
      search: next.toString(),
    });
  };
  const goToTurn = (questionId: string) => {
    const next = new URLSearchParams();
    if (embedded) next.set("hideMenu", "true");
    if (anomaly) next.set("anomaly", "true");
    next.set("focus", questionId);
    updateQuery(next);
  };
  const timelineReturn = (key: "focus" | "unlinked_focus", id: string) => {
    const backQuery = new URLSearchParams(location.search);
    backQuery.set(key, id);
    if (key === "unlinked_focus" && unlinkedCursor)
      backQuery.set("unlinked_cursor", unlinkedCursor);
    else backQuery.delete("unlinked_cursor");
    if (key === "focus") backQuery.delete("unlinked_focus");
    return { timelineReturn: location.pathname + "?" + backQuery };
  };
  const back = (
    <Link
      state={{ preventAutoOpen: true, sessionFocus: params.get("list_focus") }}
      to={`/agent-observability/sessions${
        params.get("list_search") || embedded
      }`}
    >
      返回会话列表
    </Link>
  );
  // 诊断明细缺失或截断时，空结果不能表述成“没有异常”。
  const diagnosticsIncomplete =
    diagnosticsStatus === "unavailable" ||
    diagnosticsStatus === "truncated" ||
    diagnosticsStatus === "partial";
  if (!allowed)
    return (
      <main className={styles.page}>
        <Alert type="warning" message="无权访问智能体观测" />
      </main>
    );
  return (
    <main className={styles.page}>
      {back}
      <p className={styles.viewSwitch}>
        <Link to={`/agent-observability/runs${embedded}`}>执行记录</Link>
        <Link to={`/agent-observability/sessions${embedded}`}>会话列表</Link>
        <span aria-current="page">会话诊断</span>
      </p>
      {error === "missing" ? (
        <div className={styles.state}>
          <p>未找到此会话</p>
          {back}
        </div>
      ) : error === "invalid" ? (
        <div className={styles.state}>
          <p>请求参数无效</p>
          {cursor && (
            <Button
              onClick={() => {
                const first = new URLSearchParams(location.search);
                first.delete("cursor");
                first.delete("previous");
                first.delete("focus");
                updateQuery(first);
              }}
            >
              回到第一页
            </Button>
          )}
          {back}
        </div>
      ) : error === "forbidden" ? (
        <div className={styles.state}>
          <p>无权访问可观测数据</p>
        </div>
      ) : error === "unavailable" ? (
        <div className={styles.state}>
          <p>会话存储或查询暂不可用</p>
          <Button onClick={() => setRetry((n) => n + 1)}>重试</Button>
        </div>
      ) : !page ? (
        <div className={styles.state}>
          <Spin tip="正在加载" />
        </div>
      ) : (
        <>
          <h1>{page.chat.title || "未命名会话"}</h1>
          <p className={styles.sessionMeta}>
            会话 ID：<span className={styles.mono}>{page.chat.session_id}</span>
            {" · "}Source：{page.chat.source_id}
            {" · "}Agent：{page.chat.agent_id}
            {" · "}最近更新：{date(page.chat.updated_at)}
          </p>
          <p>当前 Source：{source}</p>
          {page.observation_status === "unavailable" && (
            <Alert
              type="info"
              showIcon
              message="观测存储暂不可用，仅展示已留存的业务轮次。"
            />
          )}
          {page.observation_status === "available" &&
            diagnosticsStatus === "unavailable" && (
              <Alert
                type="warning"
                showIcon
                message="观测明细暂不可用，异常筛选结果可能不完整。"
              />
            )}
          {diagnosticsStatus === "partial" && (
            <Alert
              type="warning"
              showIcon
              message="部分轮次的观测记录缺失或尚未齐全，异常筛选结果可能不完整。"
            />
          )}
          {diagnosticsStatus === "truncated" && (
            <Alert
              type="warning"
              showIcon
              message="异常明细数量超过上限，部分轮次的异常可能未展示。"
            />
          )}
          <div className={styles.timelineToolbar}>
            <span>
              {(page.total_turn_count ?? summary.current?.total) != null &&
                `业务轮次 ${
                  page.total_turn_count ?? summary.current?.total
                } 条`}
              {anomaly &&
                page.filtered_turn_count != null &&
                ` · 异常 ${page.filtered_turn_count} 条${
                  diagnosticsIncomplete ? "（可能不完整）" : ""
                }`}
            </span>
            <Checkbox
              checked={anomaly}
              onChange={(event) => {
                const next = new URLSearchParams();
                if (embedded) next.set("hideMenu", "true");
                if (event.target.checked) next.set("anomaly", "true");
                updateQuery(next);
              }}
            >
              只看有异常
            </Checkbox>
            <Button onClick={() => setRetry((value) => value + 1)}>
              刷新时间线
            </Button>
          </div>
          {page.items.length === 0 ? (
            <div className={styles.state}>
              <p>
                {!anomaly
                  ? "此会话暂无已留存轮次"
                  : diagnosticsIncomplete
                  ? "异常明细不完整，暂时无法确认是否有异常轮次"
                  : "当前筛选下没有异常轮次"}
              </p>
            </div>
          ) : (
            <ol className={styles.turnList} aria-label="会话诊断时间线">
              {page.items.map((turn) => (
                <li
                  key={turn.question_id}
                  ref={focus === turn.question_id ? focusedTurn : undefined}
                  className={
                    focus === turn.question_id
                      ? `${styles.turn} ${styles.turnFocused}`
                      : styles.turn
                  }
                >
                  <div className={styles.turnHead}>
                    <strong>第 {turn.order + 1} 轮</strong>
                    <span>{date(turn.created_at)}</span>
                    <div className={styles.turnTags}>
                      <Tag
                        title="业务结果"
                        color={
                          turn.business_status === "succeeded"
                            ? "green"
                            : turn.business_status === "rejected"
                            ? "orange"
                            : turn.business_status === "cancelled"
                            ? "default"
                            : "red"
                        }
                      >
                        {BUSINESS_LABEL[turn.business_status] ||
                          turn.business_status}
                      </Tag>
                      <Tag title="观测状态">
                        {OBSERVATION_LABEL[turn.observation_status] ||
                          turn.observation_status}
                      </Tag>
                      {turn.policy_blocked && (
                        <Tag color="orange">策略拦截</Tag>
                      )}
                      {turn.user_stopped && <Tag color="default">主动停止</Tag>}
                      {turn.anomalies.map((kind) => (
                        <Tag key={kind} color="red">
                          {ANOMALY_LABEL[kind] || kind}
                        </Tag>
                      ))}
                    </div>
                  </div>
                  {turn.question_preview && (
                    <p className={styles.turnQuestion}>
                      {turn.question_preview}
                    </p>
                  )}
                  {(turn.anomaly_nodes || []).map((node) => {
                    const query = new URLSearchParams({
                      attempt: node.attempt_id,
                      span: node.span_id,
                    });
                    if (embedded) query.set("hideMenu", "true");
                    return (
                      <p
                        className={styles.anomalyEntry}
                        key={`${node.obs_run_id}-${node.span_id}`}
                      >
                        <Link
                          to={`/agent-observability/runs/${encodeURIComponent(
                            node.obs_run_id,
                          )}?${query}`}
                          state={timelineReturn("focus", turn.question_id)}
                        >
                          <span>
                            {ANOMALY_LABEL[node.kind] || node.kind} ·{" "}
                            {node.name}
                          </span>
                          {node.duration_us != null && (
                            <code>
                              {(node.duration_us / 1000).toFixed(1)} ms
                            </code>
                          )}
                          <span aria-hidden="true">→</span>
                        </Link>
                      </p>
                    );
                  })}
                  <div className={styles.turnRuns}>
                    {turn.runs.length === 0 ? (
                      <span className={styles.muted}>无关联执行</span>
                    ) : (
                      turn.runs.map((run) => (
                        <Link
                          key={run.obs_run_id}
                          className={styles.runLink}
                          state={timelineReturn("focus", turn.question_id)}
                          to={`/agent-observability/runs/${encodeURIComponent(
                            run.obs_run_id,
                          )}${embedded}`}
                        >
                          <span className={styles.mono}>{run.obs_run_id}</span>
                          <Tag>{run.status || "unknown"}</Tag>
                        </Link>
                      ))
                    )}
                  </div>
                  <div className={styles.turnNav}>
                    <Button
                      size="small"
                      disabled={!turn.previous_question_id}
                      onClick={() =>
                        turn.previous_question_id &&
                        goToTurn(turn.previous_question_id)
                      }
                    >
                      上一轮
                    </Button>
                    <Button
                      size="small"
                      disabled={!turn.next_question_id}
                      onClick={() =>
                        turn.next_question_id && goToTurn(turn.next_question_id)
                      }
                    >
                      下一轮
                    </Button>
                  </div>
                </li>
              ))}
            </ol>
          )}
          <div className={styles.pagination}>
            <Button
              disabled={!focus && !cursor}
              onClick={() => {
                const next = new URLSearchParams(location.search);
                next.delete("focus");
                next.delete("cursor");
                next.delete("previous");
                updateQuery(next);
              }}
            >
              回到第一页
            </Button>
            <Button
              disabled={!params.has("previous")}
              onClick={() => {
                const next = new URLSearchParams(location.search);
                const previous = next.getAll("previous");
                const cursor = previous.pop();
                next.delete("previous");
                previous.forEach((v) => next.append("previous", v));
                if (cursor) next.set("cursor", cursor);
                else next.delete("cursor");
                updateQuery(next);
              }}
            >
              上一页
            </Button>
            <Button
              disabled={!page.next_cursor}
              onClick={() => {
                const next = new URLSearchParams(location.search);
                next.append("previous", next.get("cursor") || "");
                next.set("cursor", page.next_cursor || "");
                updateQuery(next);
              }}
            >
              下一页
            </Button>
          </div>
          {hasUnlinked && !unlinkedOpen && (
            <Button onClick={() => setUnlinkedOpen(true)}>
              查看未关联执行（{summary.current?.count}）
            </Button>
          )}
          {unlinkedOpen && (
            <section
              className={styles.unlinked}
              aria-label="未关联到轮次的执行"
            >
              <h2>未关联到轮次的执行</h2>
              <p className={styles.muted}>
                这些 Run 能确认属于当前 Chat，但无法关联到已留存的业务轮次。
              </p>
              <ul>
                {unlinked?.items.map((run) => (
                  <li
                    key={run.obs_run_id}
                    ref={
                      run.obs_run_id === unlinkedFocus
                        ? focusedUnlinked
                        : undefined
                    }
                  >
                    <Link
                      className={styles.runLink}
                      state={timelineReturn("unlinked_focus", run.obs_run_id)}
                      to={`/agent-observability/runs/${encodeURIComponent(
                        run.obs_run_id,
                      )}${embedded}`}
                    >
                      <span className={styles.mono}>{run.obs_run_id}</span>
                    </Link>
                    <Tag>{run.status || "unknown"}</Tag>
                    <Tag color="orange">
                      {REASON_LABEL[run.reason] || run.reason}
                    </Tag>
                  </li>
                ))}
              </ul>
              {unlinkedError && (
                <div role="status">
                  未关联执行暂不可用。
                  <Button
                    onClick={() => setUnlinkedRetry((value) => value + 1)}
                  >
                    重试
                  </Button>
                </div>
              )}
              <Button
                loading={unlinkedLoading}
                onClick={() => setUnlinkedRetry((value) => value + 1)}
              >
                刷新未关联执行
              </Button>
              <Button
                loading={unlinkedLoading}
                disabled={!unlinkedCursor || unlinkedLoading}
                onClick={() => setUnlinkedCursor("")}
              >
                未关联执行首页
              </Button>
              <Button
                loading={unlinkedLoading}
                disabled={
                  !unlinked?.next_cursor || unlinkedLoading || unlinkedError
                }
                onClick={() => setUnlinkedCursor(unlinked?.next_cursor ?? "")}
              >
                下一页未关联执行
              </Button>
            </section>
          )}
        </>
      )}
    </main>
  );
}
