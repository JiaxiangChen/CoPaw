import { useEffect, useRef, useState } from "react";
import { Alert, Button, Input, Select, Spin, Table, Tag } from "antd";
import { Database, RefreshCw, Search } from "lucide-react";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";
import { request } from "../../api/request";
import { useIframeStore } from "../../stores/iframeStore";
import { useAgentStore } from "../../stores/agentStore";
import { DEFAULT_SOURCE_ID } from "../../constants/identity";
import ObservabilityNav from "./ObservabilityNav";
import { formatListDuration, formatListTokens } from "./formatListMetrics";
import styles from "./index.module.less";
import AttemptView from "./AttemptView";
import RunOverview from "./RunOverview";
import InputTokenDistribution from "./InputTokenDistribution";

type Run = {
  run_id: string;
  agent_key: string | null;
  tenant_key?: string | null;
  chat_key?: string | null;
  session_key?: string | null;
  root_question_key?: string | null;
  started_at: string | null;
  status: string | null;
  duration_us: number | null;
  llm_calls: number | null;
  request_attempt_count?: number | null;
  tool_calls: number | null;
  error_span_count?: number | null;
  input_tokens: number | null;
  output_tokens: number | null;
};
type RunList = {
  capture_enabled: boolean;
  items: Run[];
  next_cursor: string | null;
  window_start?: string;
  window_end?: string;
};
type Detail = {
  capture_enabled: boolean;
  run: Run;
  attempts?: React.ComponentProps<typeof AttemptView>["attempts"];
};
const value = (v: string | number | null | undefined) => v ?? "—";
const duration = (v: number | null | undefined) =>
  v == null ? "—" : `${(v / 1_000_000).toFixed(2)} 秒`;
const calls = (run: Run) =>
  `模型 ${value(run.llm_calls)} / 工具 ${value(run.tool_calls)}`;
const observedTokens = (count: number | null) =>
  count == null ? "未记录" : `已观测 ${count.toLocaleString()}`;
const date = (v: string | null) => (v ? new Date(v).toLocaleString() : "—");
const statuses = [
  "accepted",
  "running",
  "waiting_approval",
  "succeeded",
  "failed",
  "cancelled",
  "timed_out",
  "rejected",
];
let returnPosition: {
  scope: string;
  search: string;
  runId: string;
  scrollY: number;
} | null = null;

const runStatuses: Record<string, { color: string; label: string }> = {
  running: { color: "processing", label: "执行中" },
  waiting_approval: { color: "warning", label: "等待审批" },
  succeeded: { color: "success", label: "成功" },
  failed: { color: "error", label: "失败" },
  timed_out: { color: "error", label: "超时" },
  cancelled: { color: "default", label: "已取消" },
};

function RunStatus({ status }: { status: string | null | undefined }) {
  const presentation = status ? runStatuses[status] : undefined;
  return (
    <Tag
      color={presentation?.color}
      title={status || undefined}
      className={styles.runStatus}
    >
      <span aria-hidden="true" />
      {presentation?.label ?? value(status)}
    </Tag>
  );
}

export default function AgentObservability() {
  const source = useIframeStore((s) => s.source);
  const userId = useIframeStore((s) => s.userId);
  const manager = useIframeStore((s) => s.manager);
  const admin = useIframeStore((s) => s.isSuperManager);
  const selectedAgent = useAgentStore((s) => s.selectedAgent);
  const location = useLocation();
  const navigate = useNavigate();
  const scope = JSON.stringify([source, userId, manager, admin, selectedAgent]);
  const previousScope = useRef(scope);
  useEffect(() => {
    if (previousScope.current !== scope) {
      previousScope.current = scope;
      returnPosition = null;
      const params = new URLSearchParams(location.search);
      params.delete("cursor");
      params.delete("previous");
      params.delete("window_start");
      params.delete("window_end");
      navigate(
        { pathname: location.pathname, search: params.toString() },
        { replace: true },
      );
    }
  }, [scope, location.pathname, location.search, navigate]);
  if (previousScope.current !== scope) return null;
  return (
    <ObservabilityView
      key={scope}
      scope={scope}
      allowed={manager || admin}
      source={source || DEFAULT_SOURCE_ID}
    />
  );
}

function ObservabilityView({
  allowed,
  source,
  scope,
}: {
  allowed: boolean;
  source: string;
  scope: string;
}) {
  const [exceptionRequest, setExceptionRequest] = useState(0);
  const { runId } = useParams();
  const location = useLocation();
  const navigate = useNavigate();
  const pageRef = useRef<HTMLElement>(null);
  const params = new URLSearchParams(location.search);
  const [draft, setDraft] = useState(() => ({
    idType: params.get("idType") || "run_id",
    id: params.get("id") || "",
    start: params.get("start") || "",
    end: params.get("end") || "",
    status: params.get("status") || "",
    min_duration_ms: params.get("min_duration_ms") || "",
    sort_by: params.get("sort_by") || "started_at",
  }));
  useEffect(() => {
    const p = new URLSearchParams(location.search);
    setDraft({
      idType: p.get("idType") || "run_id",
      id: p.get("id") || "",
      start: p.get("start") || "",
      end: p.get("end") || "",
      status: p.get("status") || "",
      min_duration_ms: p.get("min_duration_ms") || "",
      sort_by: p.get("sort_by") || "started_at",
    });
  }, [location.search]);
  const embedded =
    new URLSearchParams(location.search).get("hideMenu") === "true"
      ? "?hideMenu=true"
      : "";
  const [list, setList] = useState<RunList | null>(null);
  const [detail, setDetail] = useState<Detail | null>(null);
  const [distributionRefresh, setDistributionRefresh] = useState(0);
  const [error, setError] = useState<
    "missing" | "invalid" | "forbidden" | "unavailable" | "range" | null
  >(null);
  const [retry, setRetry] = useState(0);
  const fetchSearch = runId ? "" : location.search;
  useEffect(() => {
    if (!allowed) return;
    let active = true;
    setList(null);
    setDetail(null);
    setError(null);
    const query = new URLSearchParams(fetchSearch);
    const apiQuery = new URLSearchParams({
      limit: "50",
      sort_by: query.get("sort_by") || "started_at",
    });
    for (const key of ["start", "end", "status", "min_duration_ms", "cursor"]) {
      const v =
        query.get(key) ||
        (key === "start"
          ? query.get("window_start")
          : key === "end"
          ? query.get("window_end")
          : null);
      if (
        v &&
        (key === "start" || key === "end") &&
        Number.isNaN(new Date(v).getTime())
      ) {
        setError("invalid");
        return () => {
          active = false;
        };
      }
      if (v)
        apiQuery.set(
          key,
          (key === "start" || key === "end") &&
            !/(?:Z|[+-]\d{2}:\d{2})$/i.test(v)
            ? new Date(v).toISOString()
            : v,
        );
    }
    const id = query.get("id");
    const idType = query.get("idType");
    if (id && idType && ["run_id", "attempt_id", "session_id"].includes(idType))
      apiQuery.set(idType, id);
    const path = runId
      ? `/agent-observability/runs/${encodeURIComponent(runId)}`
      : `/agent-observability/runs?${apiQuery}`;
    request<Detail | RunList>(path)
      .then((v) => {
        if (!active) return;
        if (runId) setDetail(v as Detail);
        else setList(v as RunList);
      })
      .catch((e: Error & { status?: number; data?: { detail?: string } }) => {
        if (active)
          setError(
            e.data?.detail === "range_too_large" ||
              e.message === "range_too_large"
              ? "range"
              : runId && e.status === 404
              ? "missing"
              : e.status === 400
              ? "invalid"
              : e.status === 403
              ? "forbidden"
              : "unavailable",
          );
      });
    return () => {
      active = false;
    };
  }, [allowed, runId, retry, fetchSearch]);
  useEffect(() => {
    if (
      !runId &&
      list &&
      returnPosition?.scope === scope &&
      returnPosition.search === location.search
    ) {
      const target = document.getElementById(`run-${returnPosition.runId}`);
      const container = pageRef.current?.closest(".page-content");
      if (container) container.scrollTop = returnPosition.scrollY;
      else window.scrollTo(0, returnPosition.scrollY);
      target?.focus({ preventScroll: true });
      returnPosition = null;
    }
  }, [runId, list, scope, location.search]);
  const listSearch =
    returnPosition?.scope === scope ? returnPosition.search : embedded;
  const openRun = (id: string) => {
    returnPosition = {
      scope,
      search: location.search,
      runId: id,
      scrollY:
        pageRef.current?.closest(".page-content")?.scrollTop ?? window.scrollY,
    };
    navigate(`/agent-observability/runs/${encodeURIComponent(id)}${embedded}`);
  };
  const updateQuery = (next: URLSearchParams) =>
    navigate({
      pathname: "/agent-observability/runs",
      search: next.toString(),
    });
  const reset = () => updateQuery(new URLSearchParams(embedded));
  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    const next = new URLSearchParams(embedded);
    Object.entries(draft).forEach(([key, v]) => {
      if (v && !(key === "idType" && !draft.id)) next.set(key, v);
    });
    updateQuery(next);
  };
  const timelineReturn = (location.state as { timelineReturn?: string } | null)
    ?.timelineReturn;
  const back = timelineReturn ? (
    <Link to={timelineReturn}>返回会话诊断</Link>
  ) : (
    <Link to={`/agent-observability/runs${listSearch}`}>返回执行记录</Link>
  );
  if (!allowed)
    return (
      <main className={styles.page}>
        <Alert type="warning" message="无权访问 Agent 可观测" />
      </main>
    );
  return (
    <main ref={pageRef} className={styles.page}>
      <ObservabilityNav
        embedded={embedded}
        source={source}
        active={timelineReturn ? "sessions" : undefined}
      />
      {runId && (
        <div className={styles.breadcrumb}>
          {back}
          <span aria-hidden="true">/</span>执行详情
        </div>
      )}
      <div className={styles.sectionHead}>
        <div>
          <div className={styles.eyebrow}>
            {runId ? "RUN DETAIL · EXECUTION TRACE" : "EXECUTION EXPLORER"}
          </div>
          <h1>{runId ? "Run 执行详情" : "执行记录"}</h1>
          {detail && (
            <p className={styles.subtitle}>
              <code>{detail.run.run_id}</code> · Agent：
              {value(detail.run.agent_key)} · 开始 {date(detail.run.started_at)}
            </p>
          )}
          {!runId && (
            <p className={styles.subtitle}>按完整 ID、状态或时间查找 Run</p>
          )}
        </div>
        {!runId && (
          <Button
            icon={<RefreshCw size={14} />}
            onClick={() => setRetry((count) => count + 1)}
          >
            刷新
          </Button>
        )}
      </div>
      {(list ?? detail)?.capture_enabled === false && (
        <Alert
          type="info"
          showIcon
          message="当前采集已关闭，仍可查询历史记录。"
        />
      )}
      {!runId && (
        <>
          <div className={styles.scopeBar} aria-label="当前查询范围">
            <Database size={15} aria-hidden="true" />
            <strong>当前范围</strong>
            <span>Source：{source}</span>
            <span>
              {params.get("id")
                ? `完整 ID：${params.get("id")}`
                : list?.window_start && list.window_end
                ? `${date(list.window_start)} 至 ${date(list.window_end)}`
                : "默认最近 24 小时"}
            </span>
          </div>
          <form
            className={`${styles.resultsPanel} ${styles.filters}`}
            onSubmit={submit}
          >
            <h2 className={styles.filterHeading}>
              <Search size={16} aria-hidden="true" />
              执行查询
            </h2>
            <label>
              标识类型
              <Select
                aria-label="标识类型"
                value={draft.idType}
                onChange={(v) => setDraft({ ...draft, idType: v })}
                options={["run_id", "attempt_id", "session_id"].map((v) => ({
                  value: v,
                  label: v
                    .replace("_id", " ID")
                    .replace(/^./, (c) => c.toUpperCase()),
                }))}
              />
            </label>
            <label>
              完整 ID
              <Input
                value={draft.id}
                onChange={(e) => setDraft({ ...draft, id: e.target.value })}
              />
            </label>
            <label>
              Run 状态
              <Select
                aria-label="Run 状态"
                value={draft.status}
                onChange={(v) => setDraft({ ...draft, status: v })}
                options={[
                  { value: "", label: "全部" },
                  ...statuses.map((v) => ({ value: v, label: v })),
                ]}
              />
            </label>
            <div className={styles.actions}>
              <Button type="primary" htmlType="submit">
                查询
              </Button>
              <Button onClick={reset}>重置</Button>
            </div>
            <details
              className={styles.moreFilters}
              open={
                Boolean(
                  params.get("start") ||
                    params.get("end") ||
                    params.get("min_duration_ms") ||
                    params.get("sort_by") === "duration_us",
                ) || undefined
              }
            >
              <summary>时间、耗时与排序</summary>
              <div className={styles.advancedFields}>
                <label>
                  开始时间
                  <Input
                    type="datetime-local"
                    value={draft.start}
                    onChange={(e) =>
                      setDraft({ ...draft, start: e.target.value })
                    }
                  />
                </label>
                <label>
                  结束时间
                  <Input
                    type="datetime-local"
                    value={draft.end}
                    onChange={(e) =>
                      setDraft({ ...draft, end: e.target.value })
                    }
                  />
                </label>
                <label>
                  最短已知耗时（ms）
                  <Input
                    type="number"
                    min={0}
                    step={1}
                    value={draft.min_duration_ms}
                    onChange={(e) =>
                      setDraft({ ...draft, min_duration_ms: e.target.value })
                    }
                  />
                </label>
                <label>
                  排序
                  <Select
                    aria-label="排序"
                    value={draft.sort_by}
                    onChange={(v) => setDraft({ ...draft, sort_by: v })}
                    options={[
                      { value: "started_at", label: "开始时间倒序" },
                      { value: "duration_us", label: "已知耗时倒序" },
                    ]}
                  />
                </label>
              </div>
            </details>
          </form>
        </>
      )}
      {error === "missing" ? (
        <div className={styles.state}>
          <p>未找到此 Run</p>
          {back}
        </div>
      ) : error === "range" ? (
        <div className={styles.state}>
          <p>候选记录过多，请缩小时间范围或使用完整 ID 查询。</p>
          <Button onClick={reset}>清除筛选</Button>
        </div>
      ) : error === "invalid" || error === "forbidden" ? (
        <div className={styles.state}>
          <p>{error === "invalid" ? "请求参数无效" : "无权访问可观测数据"}</p>
          {!runId && error === "invalid" && (
            <Button onClick={reset}>清除筛选</Button>
          )}
          {runId && back}
        </div>
      ) : error === "unavailable" ? (
        <div className={styles.state}>
          <p>可观测存储或查询暂不可用</p>
          <Button onClick={() => setRetry((n) => n + 1)}>重试</Button>
        </div>
      ) : !list && !detail ? (
        <div className={styles.state}>
          <Spin tip="正在加载" />
        </div>
      ) : detail ? (
        <>
          <section className={styles.summary} aria-label="Run 摘要">
            <div>
              <span>状态</span>
              <RunStatus status={detail.run.status} />
            </div>
            <div>
              <span>已知耗时</span>
              <strong>{duration(detail.run.duration_us)}</strong>
            </div>
            <div className={styles.modelCounts}>
              <div>
                <span>模型逻辑调用</span>
                <strong>{value(detail.run.llm_calls)}</strong>
              </div>
              <div>
                <span>模型请求次数</span>
                <strong>{value(detail.run.request_attempt_count)}</strong>
              </div>
            </div>
            <div>
              <span>工具调用</span>
              <strong>{value(detail.run.tool_calls)}</strong>
            </div>
            <div>
              <span>Tokens</span>
              <small>
                <span>输入 Tokens</span>
                <b>{observedTokens(detail.run.input_tokens)}</b>
              </small>
              <small>
                <span>输出 Tokens</span>
                <b>{observedTokens(detail.run.output_tokens)}</b>
              </small>
            </div>
            <div>
              <span>异常节点</span>
              <strong>{value(detail.run.error_span_count)}</strong>
            </div>
          </section>
          <InputTokenDistribution
            runId={detail.run.run_id}
            refreshKey={distributionRefresh}
          />
          <div className={styles.summaryActions}>
            <Button danger onClick={() => setExceptionRequest((n) => n + 1)}>
              查看异常列表
            </Button>
            {detail.run.chat_key && (
              <Button
                onClick={() => {
                  const query = new URLSearchParams(embedded);
                  if (detail.run.tenant_key && detail.run.agent_key) {
                    query.set("tenant_id", detail.run.tenant_key);
                    query.set("agent_id", detail.run.agent_key);
                  }
                  if (detail.run.root_question_key)
                    query.set("focus", detail.run.root_question_key);
                  navigate(
                    `/agent-observability/sessions/${encodeURIComponent(
                      detail.run.chat_key || "",
                    )}?${query}`,
                  );
                }}
              >
                打开会话时间线
              </Button>
            )}
          </div>
          {detail.run.status === "waiting_approval" && (
            <Alert showIcon type="warning" message="Run 正在等待审批" />
          )}
          <AttemptView
            runId={detail.run.run_id}
            chatKey={detail.run.chat_key}
            attempts={detail.attempts}
            sourceKey={scope}
            exceptionRequest={exceptionRequest}
            runStatus={detail.run.status}
            onRunRefresh={(run, attempts) => {
              setDetail((old) =>
                old ? { ...old, run: run as Run, attempts } : old,
              );
              setDistributionRefresh((current) => current + 1);
            }}
          />
        </>
      ) : (
        <>
          <RunOverview
            source={source}
            start={list?.window_start || ""}
            end={list?.window_end || ""}
          />
          <section className={styles.resultsPanel} aria-label="Run 列表">
            <div className={styles.tableBar}>
              <strong>Run 查询结果</strong>
              <span>
                {params.get("sort_by") === "duration_us"
                  ? "已知耗时倒序"
                  : "开始时间倒序"}
              </span>
              <span>本页 {list?.items.length || 0} 条</span>
            </div>
            <Table<Run>
              rowKey="run_id"
              dataSource={list?.items}
              onRow={(run) => ({
                tabIndex: 0,
                "aria-label": `打开 Run ${run.run_id}`,
                className: styles.runRow,
                onClick: () => openRun(run.run_id),
                onKeyDown: (event) => {
                  if (event.target !== event.currentTarget) return;
                  if (event.key === "Enter" || event.key === " ") {
                    event.preventDefault();
                    openRun(run.run_id);
                  }
                },
              })}
              pagination={false}
              scroll={{ x: 960 }}
              locale={{
                emptyText: (
                  <span>
                    当前时间范围内暂无执行记录{" "}
                    <Button onClick={reset}>清除筛选</Button>
                  </span>
                ),
              }}
              columns={[
                {
                  title: "Run ID",
                  render: (_, r) => (
                    <div className={styles.runIdentity}>
                      <Link
                        className={styles.mono}
                        id={`run-${r.run_id}`}
                        onClick={(event) => {
                          event.preventDefault();
                          event.stopPropagation();
                          openRun(r.run_id);
                        }}
                        to={`/agent-observability/runs/${encodeURIComponent(
                          r.run_id,
                        )}${embedded}`}
                      >
                        {r.run_id}
                      </Link>
                      {r.session_key && (
                        <span className={styles.mono} title={r.session_key}>
                          {r.session_key}
                        </span>
                      )}
                    </div>
                  ),
                },
                { title: "开始时间", render: (_, r) => date(r.started_at) },
                {
                  title: "状态",
                  render: (_, r) => <RunStatus status={r.status} />,
                },
                {
                  title: "耗时",
                  className: styles.metricColumn,
                  render: (_, r) => formatListDuration(r.duration_us),
                },
                { title: "调用", render: (_, r) => calls(r) },
                {
                  title: "Tokens",
                  className: styles.metricColumn,
                  render: (_, r) =>
                    formatListTokens(r.input_tokens, r.output_tokens),
                },
              ]}
            />
            <div className={styles.pagination}>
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
                disabled={!list?.next_cursor}
                onClick={() => {
                  const next = new URLSearchParams(location.search);
                  next.append("previous", next.get("cursor") || "");
                  if (!next.get("id")) {
                    if (!next.get("start") && list?.window_start)
                      next.set("window_start", list.window_start);
                    if (!next.get("end") && list?.window_end)
                      next.set("window_end", list.window_end);
                  }
                  next.set("cursor", list!.next_cursor!);
                  updateQuery(next);
                }}
              >
                下一页
              </Button>
            </div>
          </section>
        </>
      )}
    </main>
  );
}
