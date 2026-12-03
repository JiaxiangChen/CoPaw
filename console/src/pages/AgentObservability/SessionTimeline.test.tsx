import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import Page from "./SessionTimeline";

const state = vi.hoisted(() => ({
  source: "source-a",
  manager: true,
  isSuperManager: false,
}));
const request = vi.hoisted(() => vi.fn());
vi.mock("../../stores/iframeStore", () => ({
  useIframeStore: (select: (s: typeof state) => unknown) => select(state),
}));
vi.mock("../../api/request", () => ({ request }));

const chat = {
  chat_id: "chat-1",
  session_id: "session-1",
  title: "会话标题",
  agent_id: "agent-a",
  source_id: "source-a",
  updated_at: "2026-12-01T00:00:00Z",
  status: "idle",
};
const turn = {
  question_id: "q1",
  order: 0,
  business_status: "succeeded",
  turn_status: "completed",
  observation_status: "linked",
  question_preview: "帮我分析",
  created_at: "2026-12-01T00:00:00Z",
  runs: [
    {
      obs_run_id: "run-1",
      status: "succeeded",
      quality: "observed",
      capture_enabled: true,
      started_at: "2026-12-01T00:00:00Z",
      ended_at: "2026-12-01T00:01:00Z",
      error_span_count: 1,
      anomalies: ["model_retry"],
    },
  ],
  anomalies: ["model_retry"],
  anomaly_nodes: [] as {
    kind: string;
    name: string;
    duration_us: number | null;
    obs_run_id: string;
    attempt_id: string;
    span_id: string;
  }[],
  policy_blocked: false,
  user_stopped: false,
  has_anomaly: true,
  previous_question_id: null,
  next_question_id: "q2",
};
const page = {
  chat,
  observation_status: "available",
  diagnostics_status: "available",
  items: [turn],
  next_cursor: null,
  total_turn_count: 2,
  filtered_turn_count: 1,
  has_anomaly_filter: false,
  unlinked_run_count: 0,
  generated_at: "2026-12-01T00:00:00Z",
};

function ReturnState() {
  const location = useLocation();
  return <p>{(location.state as { timelineReturn: string }).timelineReturn}</p>;
}

function mount(path = "/agent-observability/sessions/chat-1?hideMenu=true") {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route
          path="/agent-observability/sessions/:chatId"
          element={<Page />}
        />
        <Route
          path="/agent-observability/runs/:runId"
          element={<ReturnState />}
        />
      </Routes>
    </MemoryRouter>,
  );
}

function mockApi(overrides: Partial<typeof page> = {}) {
  request.mockImplementation((path: string) =>
    path.includes("/unlinked-runs")
      ? Promise.resolve({ observation_status: "available", items: [] })
      : Promise.resolve({ ...page, ...overrides }),
  );
}

beforeEach(() => {
  request.mockReset();
  state.manager = true;
  state.isSuperManager = false;
});
afterEach(cleanup);

it("renders a turn with business, observation and anomaly states", async () => {
  mockApi();
  mount();
  expect(await screen.findByText("第 1 轮")).toBeInTheDocument();
  expect(screen.getByText("成功")).toBeInTheDocument();
  expect(screen.getByText("已关联")).toBeInTheDocument();
  expect(screen.getByText("模型重试")).toBeInTheDocument();
  expect(screen.getByText("run-1")).toBeInTheDocument();
  expect(screen.getByText("帮我分析")).toBeInTheDocument();
});

it("separates policy blocks and user stops from technical anomalies", async () => {
  mockApi({
    filtered_turn_count: 0,
    items: [
      {
        ...turn,
        anomalies: [],
        has_anomaly: false,
        policy_blocked: true,
        user_stopped: true,
        runs: [],
      },
    ],
  });
  mount();
  expect(await screen.findByText("策略拦截")).toBeInTheDocument();
  expect(screen.getByText("主动停止")).toBeInTheDocument();
  expect(screen.getByText("成功")).toBeInTheDocument();
  expect(screen.queryByText("模型重试")).not.toBeInTheDocument();
});

it("filters for anomalous turns across the session", async () => {
  mockApi();
  mount();
  await screen.findByText("第 1 轮");
  fireEvent.click(screen.getByRole("checkbox", { name: "只看有异常" }));
  await waitFor(() =>
    expect(request).toHaveBeenCalledWith(
      expect.stringContaining("anomaly=true"),
    ),
  );
});

it("returns to the first page after a focus jump", async () => {
  mockApi();
  mount("/agent-observability/sessions/chat-1?focus=q2&hideMenu=true");
  await screen.findByText("第 1 轮");
  fireEvent.click(screen.getByRole("button", { name: "回到第一页" }));
  await waitFor(() =>
    expect(request).toHaveBeenCalledWith(expect.not.stringContaining("focus=")),
  );
});

it("pages the timeline with the returned cursor", async () => {
  mockApi({ next_cursor: "cursor-1" });
  mount();
  await screen.findByText("第 1 轮");
  fireEvent.click(screen.getByRole("button", { name: "下一页" }));
  await waitFor(() =>
    expect(request).toHaveBeenCalledWith(
      expect.stringContaining("cursor=cursor-1"),
    ),
  );
});

it("focuses the previous and next turn", async () => {
  mockApi();
  mount();
  await screen.findByText("第 1 轮");
  fireEvent.click(screen.getByRole("button", { name: "下一轮" }));
  await waitFor(() =>
    expect(request).toHaveBeenCalledWith(expect.stringContaining("focus=q2")),
  );
});

it("shows unlinked runs separately", async () => {
  request.mockImplementation((path: string) =>
    path.includes("/unlinked-runs")
      ? Promise.resolve({
          observation_status: "available",
          items: [
            {
              obs_run_id: "run-unlinked",
              status: "failed",
              quality: "observed",
              session_id: "session-1",
              question_id: "missing",
              reason: "unmatched_question",
            },
          ],
        })
      : Promise.resolve({
          ...page,
          unlinked_run_count: 1,
          next_cursor: "page-2",
        }),
  );
  mount();
  const open = await screen.findByRole("button", { name: /查看未关联执行/ });
  const unlinkedRequests = () =>
    request.mock.calls.filter(([path]) => path.includes("/unlinked-runs"));
  expect(unlinkedRequests()).toHaveLength(0);
  fireEvent.click(open);
  expect(await screen.findByText("问题标识不匹配")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "下一页" }));
  expect(await screen.findByText("问题标识不匹配")).toBeInTheDocument();
  expect(request).toHaveBeenCalledWith(
    expect.stringMatching(/include_summary=false.*cursor=page-2/),
  );
  expect(unlinkedRequests()).toHaveLength(1);
});

it("shows an explicit unknown state when observation storage is unavailable", async () => {
  mockApi({
    observation_status: "unavailable",
    items: [{ ...turn, observation_status: "unknown", runs: [] }],
  });
  mount();
  expect(
    await screen.findByText("观测存储暂不可用，仅展示已留存的业务轮次。"),
  ).toBeInTheDocument();
  expect(screen.getByText("未知")).toBeInTheDocument();
});

it("warns when diagnostics are truncated or unavailable", async () => {
  mockApi({ diagnostics_status: "truncated" });
  const { unmount } = mount();
  expect(
    await screen.findByText("异常明细数量超过上限，部分轮次的异常可能未展示。"),
  ).toBeInTheDocument();
  unmount();

  mockApi({ diagnostics_status: "unavailable" });
  mount();
  expect(
    await screen.findByText("观测明细暂不可用，异常筛选结果可能不完整。"),
  ).toBeInTheDocument();
});

it("does not claim no anomalies when diagnostics are incomplete", async () => {
  const filtered =
    "/agent-observability/sessions/chat-1?anomaly=true&hideMenu=true";
  for (const status of ["truncated", "unavailable"] as const) {
    mockApi({
      diagnostics_status: status,
      items: [],
      filtered_turn_count: 0,
    });
    const { unmount } = mount(filtered);
    expect(
      await screen.findByText("异常明细不完整，暂时无法确认是否有异常轮次"),
    ).toBeInTheDocument();
    expect(screen.getByText(/异常 0 条（可能不完整）/)).toBeInTheDocument();
    expect(
      screen.queryByText("当前筛选下没有异常轮次"),
    ).not.toBeInTheDocument();
    unmount();
  }

  mockApi({
    diagnostics_status: "available",
    items: [],
    filtered_turn_count: 0,
  });
  const complete = mount(filtered);
  expect(await screen.findByText("当前筛选下没有异常轮次")).toBeInTheDocument();
  expect(screen.getByText(/异常 0 条$/)).toBeInTheDocument();
  complete.unmount();

  // 未开启异常筛选时，诊断状态不影响空态文案。
  mockApi({ diagnostics_status: "truncated", items: [] });
  mount();
  expect(await screen.findByText("此会话暂无已留存轮次")).toBeInTheDocument();
  expect(
    screen.queryByText("异常明细不完整，暂时无法确认是否有异常轮次"),
  ).not.toBeInTheDocument();
});

it("reports a missing chat", async () => {
  request.mockRejectedValue(Object.assign(new Error(), { status: 404 }));
  mount();
  expect(await screen.findByText("未找到此会话")).toBeInTheDocument();
});

it("uses the default workspace for legacy links and preserves coverage across filters", async () => {
  mockApi({ diagnostics_status: "partial" });
  mount(
    "/agent-observability/sessions/chat-1?agent_id=default&focus=q1&hideMenu=true",
  );
  expect(await screen.findByText(/部分轮次的观测记录缺失/)).toBeInTheDocument();
  expect(request).toHaveBeenCalledWith(
    expect.not.stringContaining("agent_id="),
  );
  fireEvent.click(screen.getByRole("checkbox", { name: "只看有异常" }));
  await waitFor(() =>
    expect(request).toHaveBeenCalledWith(
      expect.stringMatching(/include_summary=false.*anomaly=true/),
    ),
  );
});

it("links each anomaly to its run, attempt and span and preserves the timeline location", async () => {
  mockApi({
    items: [
      {
        ...turn,
        anomaly_nodes: [
          {
            kind: "model_timeout",
            name: "模型请求",
            duration_us: 1200,
            obs_run_id: "run-1",
            attempt_id: "a1",
            span_id: "s1",
          },
          {
            kind: "tool_failure",
            name: "工具调用",
            duration_us: 2000,
            obs_run_id: "run-2",
            attempt_id: "a2",
            span_id: "s2",
          },
        ],
      },
    ],
  });
  mount(
    "/agent-observability/sessions/chat-1?anomaly=true&cursor=abc&hideMenu=true",
  );
  const model = await screen.findByRole("link", { name: /模型超时.*模型请求/ });
  const tool = screen.getByRole("link", { name: /工具失败.*工具调用/ });
  expect(model).toHaveAttribute(
    "href",
    "/agent-observability/runs/run-1?attempt=a1&span=s1&hideMenu=true",
  );
  expect(tool).toHaveAttribute(
    "href",
    "/agent-observability/runs/run-2?attempt=a2&span=s2&hideMenu=true",
  );
  fireEvent.click(tool);
  expect(
    await screen.findByText(
      "/agent-observability/sessions/chat-1?anomaly=true&cursor=abc&hideMenu=true&focus=q1",
    ),
  ).toBeInTheDocument();
});

it("shows terminal observations separately from the business result", async () => {
  mockApi({
    diagnostics_status: "partial",
    items: [
      { ...turn, observation_status: "terminal_unobserved" },
      { ...turn, question_id: "q2", order: 1, observation_status: "partial" },
      {
        ...turn,
        question_id: "q3",
        order: 2,
        observation_status: "projection_pending",
      },
    ],
  });
  mount();
  expect(await screen.findByText("Run 终态未观测")).toBeInTheDocument();
  expect(screen.getByText("部分记录")).toBeInTheDocument();
  expect(screen.getByText("等待投影")).toBeInTheDocument();
  expect(screen.getAllByText("成功")).toHaveLength(3);
});

it("returns from a regular Run to its turn on the same page", async () => {
  mockApi();
  mount(
    "/agent-observability/sessions/chat-1?cursor=next&anomaly=true&hideMenu=true",
  );
  fireEvent.click(await screen.findByRole("link", { name: /run-1/ }));
  const returned = await screen.findByText(/focus=q1/);
  expect(returned).toHaveTextContent("cursor=next");
  expect(returned).toHaveTextContent("anomaly=true");
});
