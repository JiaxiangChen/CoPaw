import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import Page from "./Sessions";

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

const session = {
  chat_id: "chat-1",
  session_id: "session-1",
  title: "会话标题唯一",
  agent_id: "agent-a",
  source_id: "source-a",
  updated_at: "2026-12-01T00:00:00Z",
  status: "idle",
};

function TimelineTarget() {
  const location = useLocation();
  return (
    <div>
      <span>timeline-page</span>
      <span>{location.search}</span>
    </div>
  );
}

function mount(path = "/agent-observability/sessions?hideMenu=true") {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/agent-observability/sessions" element={<Page />} />
        <Route
          path="/agent-observability/sessions/:chatId"
          element={<TimelineTarget />}
        />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  request.mockReset();
  state.manager = true;
  state.isSuperManager = false;
});
afterEach(cleanup);

it("lists authorized chats with source and agent", async () => {
  request.mockResolvedValue({
    items: [session],
    next_cursor: null,
    history_total: 1,
  });
  mount();
  expect(await screen.findByText("会话标题唯一")).toBeInTheDocument();
  expect(screen.getByText("session-1")).toBeInTheDocument();
  expect(screen.getAllByText("source-a").length).toBeGreaterThan(0);
  expect(screen.getByText("agent-a")).toBeInTheDocument();
});

it("opens the unique session match directly", async () => {
  request.mockResolvedValue({
    items: [session],
    next_cursor: null,
    history_total: 1,
  });
  mount("/agent-observability/sessions?session_id=session-1&hideMenu=true");
  expect(await screen.findByText("timeline-page")).toBeInTheDocument();
});

it("keeps a candidate list when multiple chats share the session", async () => {
  request.mockResolvedValue({
    items: [session, { ...session, chat_id: "chat-2", title: "另一个会话" }],
    next_cursor: null,
    history_total: 2,
  });
  mount("/agent-observability/sessions?session_id=session-1");
  expect(await screen.findByText("另一个会话")).toBeInTheDocument();
  expect(screen.queryByText("timeline-page")).not.toBeInTheDocument();
});

it("navigates to a chat timeline when a row is selected", async () => {
  request.mockResolvedValue({
    items: [session],
    next_cursor: null,
    history_total: 1,
  });
  mount();
  const row = await screen.findByRole("row", { name: "打开会话 chat-1" });
  fireEvent.click(row);
  expect(await screen.findByText("timeline-page")).toBeInTheDocument();
});

it("pages the session list with the repository cursor", async () => {
  let pageNumber = 0;
  request.mockImplementation((path: string) => {
    if (path.endsWith("/tenants")) return Promise.resolve({ items: [] });
    pageNumber += 1;
    return Promise.resolve(
      pageNumber === 1
        ? { items: [session], next_cursor: "next-1", history_total: 2 }
        : {
            items: [{ ...session, chat_id: "chat-2", title: "第二页" }],
            next_cursor: null,
            history_total: 2,
          },
    );
  });
  mount();
  const next = await screen.findByRole("button", { name: "下一页" });
  fireEvent.click(next);
  expect(await screen.findByText("第二页")).toBeInTheDocument();
  await waitFor(() =>
    expect(request).toHaveBeenLastCalledWith(
      expect.stringContaining("cursor=next-1"),
    ),
  );
});

it("clears a typed session id when resetting", async () => {
  request.mockResolvedValue({
    items: [session],
    next_cursor: null,
    history_total: 1,
  });
  mount();
  const input = await screen.findByLabelText("会话 ID");
  fireEvent.change(input, { target: { value: "typed-session" } });
  expect(input).toHaveValue("typed-session");
  // antd 会在两个汉字之间插入空格，使用正则匹配。
  fireEvent.click(screen.getByRole("button", { name: /重\s*置/ }));
  expect(input).toHaveValue("");
});

it("denies access without a manager or admin role", async () => {
  state.manager = false;
  state.isSuperManager = false;
  mount();
  expect(await screen.findByText("无权访问智能体观测")).toBeInTheDocument();
  expect(request).not.toHaveBeenCalled();
});

it("opens the selected tenant and agent when chat IDs overlap", async () => {
  request.mockResolvedValue({
    items: [
      { ...session, tenant_id: "tenant-a" },
      { ...session, tenant_id: "tenant-b", agent_id: "agent-b" },
    ],
    next_cursor: null,
    history_total: null,
  });
  mount();
  expect(await screen.findByText("tenant-a")).toBeInTheDocument();
  expect(screen.getByText("tenant-b")).toBeInTheDocument();
  const rows = screen.getAllByRole("row", { name: "打开会话 chat-1" });
  expect(rows).toHaveLength(2);
  fireEvent.click(rows[1]);
  expect(
    await screen.findByText(/tenant_id=tenant-b.*agent_id=agent-b/),
  ).toBeInTheDocument();
});

it("combines tenant, agent, title and local update time filters", async () => {
  request.mockImplementation((path: string) =>
    path.endsWith("/tenants")
      ? Promise.resolve({ items: ["tenant-a"] })
      : Promise.resolve({ items: [], next_cursor: null, history_total: null }),
  );
  mount("/agent-observability/sessions?cursor=old");
  await screen.findByText("没有可查看的会话");
  fireEvent.change(screen.getByLabelText("租户"), {
    target: { value: "tenant-a" },
  });
  fireEvent.change(screen.getByLabelText("Agent"), {
    target: { value: "specialist" },
  });
  fireEvent.change(screen.getByLabelText("标题"), {
    target: { value: "100%" },
  });
  fireEvent.change(screen.getByLabelText("会话更新时间起"), {
    target: { value: "2026-12-01T10:00" },
  });
  fireEvent.click(screen.getByRole("button", { name: /查\s*找/ }));
  await waitFor(() =>
    expect(request).toHaveBeenCalledWith(
      expect.stringMatching(
        /tenant_id=tenant-a.*agent_id=specialist.*title=100%25.*updated_from=/,
      ),
    ),
  );
  expect(request.mock.calls[request.mock.calls.length - 1]?.[0]).not.toContain(
    "cursor=old",
  );
});

it("keeps a unique match visible when returning from the timeline", async () => {
  request.mockImplementation((path: string) =>
    path.endsWith("/tenants")
      ? Promise.resolve({ items: [] })
      : Promise.resolve({
          items: [session],
          next_cursor: null,
          history_total: null,
        }),
  );
  render(
    <MemoryRouter
      initialEntries={[
        {
          pathname: "/agent-observability/sessions",
          search: "?session_id=session-1",
          state: { preventAutoOpen: true },
        },
      ]}
    >
      <Routes>
        <Route path="/agent-observability/sessions" element={<Page />} />
        <Route
          path="/agent-observability/sessions/:chatId"
          element={<div>timeline-page</div>}
        />
      </Routes>
    </MemoryRouter>,
  );
  expect(await screen.findByText("会话标题唯一")).toBeInTheDocument();
  expect(screen.queryByText("timeline-page")).not.toBeInTheDocument();
});

it("ignores a late response from the old filter", async () => {
  let resolveOld!: (value: unknown) => void;
  request.mockImplementation((path: string) => {
    if (path.endsWith("/tenants")) return Promise.resolve({ items: [] });
    if (!path.includes("title="))
      return new Promise((resolve) => {
        resolveOld = resolve;
      });
    return Promise.resolve({
      items: [{ ...session, title: "新结果" }],
      next_cursor: null,
      history_total: null,
    });
  });
  mount();
  fireEvent.change(screen.getByLabelText("标题"), { target: { value: "new" } });
  fireEvent.click(screen.getByRole("button", { name: /查\s*找/ }));
  expect(await screen.findByText("新结果")).toBeInTheDocument();
  resolveOld({ items: [session], next_cursor: null, history_total: null });
  await waitFor(() =>
    expect(screen.queryByText("会话标题唯一")).not.toBeInTheDocument(),
  );
});

it("shows observation states and retries the observed-only filter", async () => {
  let listCalls = 0;
  request.mockImplementation((path: string) => {
    if (path.endsWith("/tenants")) return Promise.resolve({ items: [] });
    listCalls++;
    if (listCalls === 1)
      return Promise.resolve({
        items: [
          { ...session, chat_id: "one", observation_status: "available" },
          { ...session, chat_id: "two", observation_status: "absent" },
          { ...session, chat_id: "three", observation_status: "unknown" },
        ],
        next_cursor: "cursor",
        history_total: null,
      });
    if (listCalls === 2)
      return Promise.reject(
        Object.assign(new Error("unavailable"), { status: 503 }),
      );
    return Promise.resolve({
      items: [],
      next_cursor: null,
      history_total: null,
    });
  });
  mount();
  expect(await screen.findByText("有观测记录")).toBeInTheDocument();
  expect(screen.getByText("暂无观测记录")).toBeInTheDocument();
  expect(screen.getByText("观测状态未知")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("checkbox", { name: "仅看有观测记录" }));
  expect(await screen.findByText("观测筛选暂不可用")).toBeInTheDocument();
  expect(request).toHaveBeenLastCalledWith(
    "/agent-observability/sessions?limit=50&only_observed=true",
  );
  fireEvent.click(screen.getByRole("button", { name: /重\s*试/ }));
  expect(await screen.findByText("没有可查看的会话")).toBeInTheDocument();
});

it("keeps unsubmitted filter drafts when observation filter changes", async () => {
  request.mockImplementation((path: string) =>
    Promise.resolve(
      path.endsWith("/tenants")
        ? { items: ["tenant-a"] }
        : { items: [], next_cursor: null, history_total: null },
    ),
  );
  mount();
  await screen.findByText("没有可查看的会话");
  fireEvent.change(screen.getByLabelText("标题"), {
    target: { value: "invoice" },
  });
  fireEvent.change(screen.getByLabelText("Agent"), {
    target: { value: "agent-x" },
  });
  fireEvent.click(screen.getByRole("checkbox", { name: "仅看有观测记录" }));
  expect(screen.getByLabelText("标题")).toHaveValue("invoice");
  expect(screen.getByLabelText("Agent")).toHaveValue("agent-x");
  fireEvent.click(screen.getByRole("button", { name: /查\s*找/ }));
  await waitFor(() =>
    expect(request).toHaveBeenLastCalledWith(
      expect.stringContaining("only_observed=true"),
    ),
  );
  expect(request).toHaveBeenLastCalledWith(
    expect.stringContaining("title=invoice"),
  );
  expect(request).toHaveBeenLastCalledWith(
    expect.stringContaining("agent_id=agent-x"),
  );
});

it("continues an empty observed-only page", async () => {
  request.mockImplementation((path: string) =>
    Promise.resolve(
      path.includes("cursor=scan-2")
        ? { items: [session], next_cursor: null }
        : { items: [], next_cursor: "scan-2" },
    ),
  );
  mount("/agent-observability/sessions?only_observed=true");
  expect(
    await screen.findByText("本页暂无匹配，可继续查找"),
  ).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "继续查找" }));
  expect(await screen.findByText(session.title)).toBeInTheDocument();
});

it("drops the old Source cursor before fetching under the new Source", async () => {
  let resolveOld!: (value: unknown) => void;
  request.mockImplementation((path: string) => {
    if (path.endsWith("/tenants")) return Promise.resolve({ items: [] });
    if (state.source === "source-a")
      return new Promise((resolve) => {
        resolveOld = resolve;
      });
    expect(path).not.toContain("cursor=");
    return Promise.resolve({
      items: [{ ...session, title: "新 Source" }],
      next_cursor: null,
    });
  });
  function Root() {
    return (
      <MemoryRouter
        initialEntries={[
          "/agent-observability/sessions?cursor=old&previous=&hideMenu=true",
        ]}
      >
        <Page />
      </MemoryRouter>
    );
  }
  const view = render(<Root />);
  await waitFor(() => expect(resolveOld).toBeTypeOf("function"));
  state.source = "source-b";
  try {
    view.rerender(<Root />);
    expect(await screen.findByText("新 Source")).toBeInTheDocument();
    resolveOld({ items: [session], next_cursor: null });
    await waitFor(() =>
      expect(screen.queryByText(session.title)).not.toBeInTheDocument(),
    );
    expect(screen.getByRole("button", { name: "上一页" })).toBeDisabled();
  } finally {
    state.source = "source-a";
  }
});
