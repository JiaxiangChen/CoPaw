import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { request } from "@/api/request";
import { useIframeStore } from "@/stores/iframeStore";
import SchedulerCronJobsPage from "./index";
import type { ManagedJob } from "@/api/types/schedulerCron";
import { Modal } from "antd";

vi.mock("@/api/request", () => ({ request: vi.fn() }));
vi.mock("@agentscope-ai/design", async (original) => {
  const [design, antd] = await Promise.all([
    original<object>(),
    import("antd"),
  ]);
  return { ...design, Dropdown: antd.Dropdown, Drawer: antd.Drawer };
});
vi.mock("@/api", () => ({
  default: {
    listSweSkills: vi.fn().mockResolvedValue({ skills: [] }),
    getUserTimezone: vi.fn().mockResolvedValue({ timezone: "Asia/Shanghai" }),
  },
}));
vi.mock("@/hooks/useAppMessage", () => ({
  useAppMessage: () => ({
    message: {
      success: showSuccess,
      error: vi.fn(),
      warning: showWarning,
      info: vi.fn(),
    },
  }),
}));
const { showSuccess, showWarning } = vi.hoisted(() => ({
  showSuccess: vi.fn(),
  showWarning: vi.fn(),
}));
vi.mock("@/hooks/useExecutionModelOptions", async (original) => ({
  ...(await original<object>()),
  useExecutionModelOptions: () => ({
    options: [],
    loading: false,
    tenantDefaultLabel: "默认模型",
  }),
}));
vi.mock("@/components/PageHeader", () => ({
  PageHeader: ({ extra }: { extra: React.ReactNode }) => (
    <header>定时任务（新）{extra}</header>
  ),
}));
const job = {
  id: "new-job",
  name: "新版任务",
  enabled: false,
  tenant_id: "alice",
  source_id: "bank",
  agent_id: "default",
  definition_version: 3,
  management_version: 5,
  management_status: "ready",
  management_owner: "scheduler",
  dispatch_state: "ordinary",
  deleted: false,
  schedule: { type: "cron", cron: "0 9 * * *", timezone: "Asia/Shanghai" },
  task_type: "text",
  text: "测试",
  dispatch: {
    type: "channel",
    channel: "console",
    target: { user_id: "alice", session_id: "session" },
  },
} as ManagedJob;
const operation = {
  operation_id: "op",
  job_id: job.id,
  action: "enable",
  status: "completed",
  stage: "completed",
  version: 1,
  expected_version: 5,
  logical_delete_applied: false,
};
afterEach(() => {
  cleanup();
  Modal.destroyAll();
  vi.restoreAllMocks();
});
beforeEach(() => {
  vi.clearAllMocks();
  useIframeStore.setState({
    userId: "alice",
    source: "bank",
    manager: false,
    isSuperManager: false,
  });
  vi.mocked(request).mockImplementation(async (url) => {
    if (url.includes("/operations/")) return operation;
    if (url.includes("/enabled")) return { operation };
    return { items: [job], next_cursor: null };
  });
});

it("工具栏组合筛选并在清除后恢复完整列表", async () => {
  const enabled = {
    ...job,
    id: "other-ID",
    name: "批次日报",
    enabled: true,
    dispatch_state: "batch_paused",
  } as const;
  vi.mocked(request).mockResolvedValue({
    items: [job, enabled],
    next_cursor: null,
  });
  render(<SchedulerCronJobsPage />);
  await screen.findByText("批次日报");
  const filters = screen.getByRole("group", { name: "定时任务筛选" });
  const search = within(filters).getByRole("textbox", {
    name: "搜索任务名称或 ID",
  });
  const select = within(filters).getByRole("combobox", { name: "任务开关" });
  fireEvent.mouseDown(select.closest(".ant-select-selector")!);
  fireEvent.click(await screen.findByText("已启用", { exact: true }));
  expect(screen.queryByText("新版任务")).toBeNull();
  fireEvent.change(search, { target: { value: "other-id" } });
  expect(screen.getByText("批次日报")).toBeVisible();
  fireEvent.change(search, { target: { value: "未匹配" } });
  fireEvent.click(screen.getByRole("button", { name: "清除筛选" }));
  expect(screen.getByText("新版任务")).toBeVisible();
  expect(search).toHaveValue("");
}, 20000);

it("编辑读取最新详情后同步列表排程，不保留旧列表10点而表单9点", async () => {
  const listed = { ...job, schedule: { ...job.schedule, cron: "0 10 * * *" } };
  vi.mocked(request).mockImplementation(async (url) => {
    if (url.includes("/broadcast/children")) return { items: [] };
    if (url.includes("/new-job?"))
      return {
        ...job,
        spec: { ...job, schedule: { ...job.schedule, cron: "0 9 * * *" } },
      };
    return { items: [listed], next_cursor: null };
  });
  render(<SchedulerCronJobsPage />);
  await screen.findByText(/ 10:00$/);
  fireEvent.click(screen.getByRole("button", { name: "更多操作 新版任务" }));
  fireEvent.click(await screen.findByText("任务设置", { exact: true }));
  await screen.findByDisplayValue("09:00");
  await waitFor(() => expect(screen.queryByText(/ 10:00$/)).toBeNull());
  expect(screen.getByText(/ 09:00$/)).toBeInTheDocument();
});

it("页头在任务导航上方，任务列表操作区可开启和关闭已删除任务筛选", async () => {
  render(<SchedulerCronJobsPage />);
  await screen.findByText("新版任务");
  const header = screen.getByRole("banner");
  const tabList = screen.getByRole("tablist");
  expect(
    header.compareDocumentPosition(tabList) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  const actions = screen.getByRole("group", { name: "定时任务操作" });
  const filter = within(actions).getByRole("button", {
    name: "包含已删除任务（查看清理进度）",
  });
  expect(
    within(actions).getByRole("button", { name: /刷\s*新/ }),
  ).toBeVisible();
  expect(
    within(actions).getByRole("button", {
      name: /cronJobs.createJob|创建任务/,
    }),
  ).toBeVisible();
  expect(filter).toHaveAttribute("aria-pressed", "false");
  filter.focus();
  expect(filter).toHaveFocus();
  fireEvent.click(filter);
  await waitFor(() =>
    expect(vi.mocked(request).mock.lastCall?.[0]).toContain(
      "include_deleted=true",
    ),
  );
  expect(filter).toHaveAttribute("aria-pressed", "true");
  fireEvent.click(filter);
  await waitFor(() =>
    expect(vi.mocked(request).mock.lastCall?.[0]).toContain(
      "include_deleted=false",
    ),
  );
  expect(filter).toHaveAttribute("aria-pressed", "false");
});

it("新页完整列表和启用动作只走 Scheduler，携带管理版本和真实用户 Header", async () => {
  render(<SchedulerCronJobsPage />);
  await screen.findByText("新版任务");
  expect(screen.getByText("普通调度")).toBeInTheDocument();
  expect(screen.queryByText("批调度")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "启用本任务" }));
  await waitFor(() =>
    expect(
      vi.mocked(request).mock.calls.some(([url]) => url.endsWith("/enabled")),
    ).toBe(true),
  );
  const [, options] = vi
    .mocked(request)
    .mock.calls.find(([url]) => url.endsWith("/enabled"))!;
  expect(JSON.parse(String(options?.body))).toMatchObject({
    expected_management_version: 5,
    enabled: true,
  });
  expect(options?.headers).toMatchObject({
    "X-User-Id": "alice",
    "X-Tenant-Id": "alice",
    "X-Agent-Id": "default",
    "X-Source-Id": "bank",
  });
  expect(
    vi
      .mocked(request)
      .mock.calls.every(([url]) => url.startsWith("/scheduler/cron/jobs")),
  ).toBe(true);
});

it("已停用任务不能直接执行，但可以单独编辑、分发及查看三态", async () => {
  render(<SchedulerCronJobsPage />);
  await screen.findByText("新版任务");
  expect(screen.getByRole("button", { name: "立即执行" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "更多操作 新版任务" }));
  await screen.findByText("分发");
  expect(screen.queryByText("调度方式 / 批调度配置")).toBeNull();
  expect(screen.getByText("任务设置")).toBeInTheDocument();
  expect(screen.queryByRole("menuitem", { name: "运行整批" })).toBeNull();
});

it.each([false, true])(
  "父任务确认后复用外部整批接口，已有批次冲突 %s",
  async (active) => {
    const confirm = Modal.confirm;
    vi.spyOn(Modal, "confirm").mockImplementation((options) =>
      confirm({ ...options, transitionName: "", maskTransitionName: "" }),
    );
    const path = "/scheduler/external/cron/batch/run";
    const parent = {
      ...job,
      dispatch_state: "batch_enabled",
      has_distributed_children: true,
      tenant_id: "parent-owner",
      agent_id: "parent-agent",
    };
    vi.mocked(request).mockImplementation(async (url) => {
      if (url !== path) return { items: [parent], next_cursor: null };
      if (active) {
        throw Object.assign(new Error("Conflict"), {
          data: {
            detail: {
              code: "cron_batch_already_active",
              batch_id: "in-flight",
            },
          },
        });
      }
      return { batch_id: "batch-1", enqueued_intents: 2 };
    });
    const openConfirmation = async () => {
      fireEvent.click(
        screen.getByRole("button", { name: "更多操作 新版任务" }),
      );
      fireEvent.click(
        await screen.findByRole("menuitem", { name: "运行整批" }),
      );
      return screen.findByRole("dialog", { name: /运行.*整批/ });
    };
    const sent = () =>
      vi.mocked(request).mock.calls.filter(([url]) => url === path);
    render(<SchedulerCronJobsPage />);
    await screen.findByText("新版任务");
    const confirmation = await openConfirmation();
    expect(sent()).toHaveLength(0);
    fireEvent.click(
      within(confirmation).getByRole("button", {
        name: /取\s*消|cronJobs.cancelText/,
      }),
    );
    await waitFor(() => expect(confirmation).not.toBeInTheDocument());
    expect(sent()).toHaveLength(0);
    const next = await openConfirmation();
    fireEvent.click(within(next).getByRole("button", { name: "运行整批" }));
    await waitFor(() => expect(sent()).toHaveLength(1));
    const [, options] = sent()[0];
    expect(options?.method).toBe("POST");
    expect(JSON.parse(String(options?.body))).toEqual({ jobId: job.id });
    expect(options?.headers).toMatchObject({
      "X-User-Id": "alice",
      "X-Tenant-Id": "parent-owner",
      "X-Agent-Id": "parent-agent",
    });
    if (active) {
      expect(
        await screen.findByText(/已有未结束批次.*in-flight/),
      ).toBeVisible();
      expect(showSuccess).not.toHaveBeenCalled();
    } else {
      await waitFor(() =>
        expect(showSuccess).toHaveBeenCalledWith(
          expect.stringContaining("2 条"),
        ),
      );
    }
  },
);

it("立即执行需确认，取消不发请求，确认仍按新版版本提交", async () => {
  const confirm = Modal.confirm;
  // jsdom 不执行 CSS 动画；保留真实确认框交互，仅关闭退出动画。
  vi.spyOn(Modal, "confirm").mockImplementation((options) =>
    confirm({ ...options, transitionName: "", maskTransitionName: "" }),
  );
  vi.mocked(request).mockImplementation(async (url) => {
    if (url.endsWith("/run"))
      return {
        execution: { execution_id: "exec", job_id: job.id, status: "queued" },
        reused: false,
      };
    if (url.includes("/executions/"))
      return {
        execution_id: "exec",
        job_id: job.id,
        status: "success",
        settled_status: "success",
      };
    if (url.endsWith("/operations/pending")) return { operation: null };
    return { items: [{ ...job, enabled: true }], next_cursor: null };
  });
  render(<SchedulerCronJobsPage />);
  await screen.findByText("新版任务");
  fireEvent.click(screen.getByRole("button", { name: "立即执行" }));
  expect(
    vi.mocked(request).mock.calls.some(([url]) => url.endsWith("/run")),
  ).toBe(false);
  const confirmation = await screen.findByRole("dialog", {
    name: /立即执行任务|cronJobs.executeNowTitle/,
  });
  fireEvent.click(
    within(confirmation).getByRole("button", {
      name: /取消|cronJobs.cancelText/,
    }),
  );
  await waitFor(
    () =>
      expect(
        screen.queryByRole("dialog", {
          name: /立即执行任务|cronJobs.executeNowTitle/,
        }),
      ).toBeNull(),
    { timeout: 4000 },
  );
  expect(
    vi.mocked(request).mock.calls.some(([url]) => url.endsWith("/run")),
  ).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "立即执行" }));
  const next = await screen.findByRole("dialog", {
    name: /立即执行任务|cronJobs.executeNowTitle/,
  });
  fireEvent.click(
    within(next).getByRole("button", {
      name: /^立即执行$|cronJobs.executeNowConfirm/,
    }),
  );
  await waitFor(() =>
    expect(
      vi.mocked(request).mock.calls.filter(([url]) => url.endsWith("/run")),
    ).toHaveLength(1),
  );
  const [path, options] = vi
    .mocked(request)
    .mock.calls.find(([url]) => url.endsWith("/run"))!;
  expect(path).toBe("/scheduler/cron/jobs/new-job/run");
  expect(JSON.parse(String(options?.body))).toMatchObject({
    expected_definition_version: 3,
  });
}, 20000);

async function pushTemp() {
  fireEvent.click(screen.getByRole("button", { name: "更多操作 新版任务" }));
  fireEvent.click(
    await screen.findByRole("menuitem", { name: "推入临时队列" }),
  );
  const dialog = await screen.findByRole("dialog", { name: /推入临时队列/ });
  fireEvent.click(within(dialog).getByRole("button", { name: /^推\s*入$/ }));
}

it("操作菜单按任务身份推入临时队列并提示入队批次", async () => {
  const confirm = Modal.confirm;
  vi.spyOn(Modal, "confirm").mockImplementation((options) =>
    confirm({ ...options, transitionName: "", maskTransitionName: "" }),
  );
  vi.mocked(request).mockImplementation(async (url) => {
    if (url === "/scheduler/cron/temp-queue/items")
      return {
        outcome: "enqueued",
        reason: null,
        batch_id: "temp-batch",
        execution_id: "temp-run",
        execution_status: "queued",
        attempt: 1,
      };
    return { items: [{ ...job, enabled: true }], next_cursor: null };
  });
  render(<SchedulerCronJobsPage />);
  await screen.findByText("新版任务");
  await pushTemp();
  await waitFor(() =>
    expect(showSuccess).toHaveBeenCalledWith("已推入临时队列，批次 temp-batch"),
  );
  const [path, options] = vi
    .mocked(request)
    .mock.calls.find(([url]) => url === "/scheduler/cron/temp-queue/items")!;
  expect(path).toBe("/scheduler/cron/temp-queue/items");
  expect(options?.method).toBe("POST");
  expect(JSON.parse(String(options?.body))).toMatchObject({
    tenant_id: "alice",
    source_id: "bank",
    agent_id: "default",
    job_id: "new-job",
  });
  expect(JSON.parse(String(options?.body)).request_id).toEqual(
    expect.any(String),
  );
}, 20000);

it("临时队列丢弃时提示已有在途执行而不是成功", async () => {
  const confirm = Modal.confirm;
  vi.spyOn(Modal, "confirm").mockImplementation((options) =>
    confirm({ ...options, transitionName: "", maskTransitionName: "" }),
  );
  vi.mocked(request).mockImplementation(async (url) => {
    if (url === "/scheduler/cron/temp-queue/items")
      return {
        outcome: "dropped",
        reason: "in_flight",
        batch_id: "temp-batch",
        execution_id: "temp-run",
        execution_status: "queued",
        attempt: 1,
      };
    return { items: [{ ...job, enabled: true }], next_cursor: null };
  });
  render(<SchedulerCronJobsPage />);
  await screen.findByText("新版任务");
  await pushTemp();
  await waitFor(() =>
    expect(showWarning).toHaveBeenCalledWith(
      "该任务已有在途执行，本次未重复入队",
    ),
  );
  expect(showSuccess).not.toHaveBeenCalled();
}, 20000);

it("推入临时队列的已知拒绝显示中文原因", async () => {
  const confirm = Modal.confirm;
  vi.spyOn(Modal, "confirm").mockImplementation((options) =>
    confirm({ ...options, transitionName: "", maskTransitionName: "" }),
  );
  vi.mocked(request).mockImplementation(async (url) => {
    if (url === "/scheduler/cron/temp-queue/items")
      throw new Error("cron_job_disabled");
    return { items: [{ ...job, enabled: true }], next_cursor: null };
  });
  render(<SchedulerCronJobsPage />);
  await screen.findByText("新版任务");
  await pushTemp();
  expect(
    await screen.findByText("任务已停用或暂停，请先启用后重试"),
  ).toBeVisible();
  expect(showSuccess).not.toHaveBeenCalled();
}, 20000);
