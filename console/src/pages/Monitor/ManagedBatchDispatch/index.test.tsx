import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { CronDispatchCapacityItem } from "@/api/modules/monitor";
import ManagedBatchDispatchPage from "./index";
import WorkerTrendDialog from "./WorkerTrendDialog";

const api = vi.hoisted(() => ({
  batches: vi.fn(),
  detail: vi.fn(),
  workers: vi.fn(),
  workerOccupants: vi.fn(),
  previewWorkerCleanup: vi.fn(),
  cleanupWorkers: vi.fn(),
  workerTrends: vi.fn(),
  failureSummary: vi.fn(),
  failures: vi.fn(),
  follow: vi.fn(),
  setWorkerRatio: vi.fn(),
}));
const context = vi.hoisted(() => ({
  source: "bank",
  userId: "manager",
  manager: true,
  isSuperManager: false,
}));
const chartOptions = vi.hoisted(() => vi.fn());
vi.mock("../../../api/modules/managedBatchBoard", () => ({
  managedBatchBoard: api,
}));
vi.mock("../../../stores/iframeStore", () => ({
  useIframeStore: (selector: (state: typeof context) => unknown) =>
    selector(context),
}));
vi.mock("echarts-for-react", () => ({
  default: ({ option }: { option: unknown }) => {
    chartOptions(option);
    return <div>测试容量曲线</div>;
  },
}));
beforeEach(() => {
  vi.clearAllMocks();
  api.workerOccupants.mockResolvedValue({
    total: 0,
    page: 1,
    page_size: 10,
    sampled_at: "2026-11-12T01:00:00Z",
    items: [],
  });
  context.manager = true;
  api.batches.mockResolvedValue({
    items: [],
    total: 0,
    stats: {
      total_batches: 0,
      total_members: 0,
      done_members: 0,
      failed_members: 0,
      running_batches: 0,
    },
  });
  api.workers.mockResolvedValue({
    source_id: "bank",
    policies: [],
    current_capacity: [],
    capacity_events: [],
    capacity_events_next_cursor: null,
  });
});
afterEach(cleanup);

it("累计执行数等于成功与失败之和，曲线和联动时间轴截断到当前时刻", async () => {
  api.workers.mockResolvedValue({
    source_id: "bank",
    policies: [],
    capacity_events: [],
    current_capacity: [
      {
        id: 1,
        provider_id: "p",
        model_id: "m",
        effective_workers: 4,
        max_workers: 8,
      },
    ],
  });
  api.workerTrends.mockImplementation(
    async (_source, { end_time }: { end_time: string }) => ({
      bucket_seconds: 600,
      points: [
        {
          at: end_time,
          total: 5,
          success: 1,
          failed: 1,
          requests: 3,
          retries: 1,
        },
        {
          at: new Date(Date.parse(end_time) + 3_600_000).toISOString(),
          total: 10,
          success: 1,
          failed: 1,
          requests: 11,
          retries: 1,
        },
      ],
    }),
  );
  render(<ManagedBatchDispatchPage />);
  fireEvent.click(
    await screen.findByRole("button", {
      name: "查看 p / m 的 Worker 调整过程",
    }),
  );
  const dialog = await screen.findByRole("dialog");
  await waitFor(() => expect(api.workerTrends).toHaveBeenCalledOnce());
  const cutoff = Date.parse(api.workerTrends.mock.lastCall?.[1].end_time);
  expect(cutoff).toBeLessThanOrEqual(Date.now());
  const chart = await within(dialog).findByText("测试容量曲线");
  expect(chart).toBeInTheDocument();
  const option = chartOptions.mock.lastCall?.[0] as {
    xAxis: { max: number }[];
    axisPointer: { link: { xAxisIndex: number[] }[] };
    dataZoom: { xAxisIndex: number[] }[];
    tooltip: {
      formatter: (params: { axisIndex: number; axisValue: number }[]) => string;
    };
    series: { name: string; data: [number, number][] }[];
  };
  expect(option.xAxis.map((axis) => axis.max)).toEqual(Array(4).fill(cutoff));
  expect(option.axisPointer.link).toEqual([
    { xAxisIndex: [0, 1] },
    { xAxisIndex: [2, 3] },
  ]);
  expect(option.dataZoom.map((zoom) => zoom.xAxisIndex)).toEqual([
    [0, 1],
    [0, 1],
    [2, 3],
    [2, 3],
  ]);
  const left = option.tooltip.formatter([{ axisIndex: 1, axisValue: cutoff }]);
  expect(left).toContain("有效 Worker");
  expect(left).toContain("待运行任务");
  expect(left).not.toContain("累计执行数");
  expect(left).not.toContain("发起请求总数");
  const right = option.tooltip.formatter([{ axisIndex: 3, axisValue: cutoff }]);
  expect(right).toContain("累计执行数 2");
  expect(right).toContain("累计成功 1");
  expect(right).toContain("累计失败 1");
  expect(right).toContain("发起请求总数 3");
  expect(right).not.toContain("有效 Worker");
  expect(right).not.toContain("待运行任务");
  for (const name of ["累计执行数", "发起请求总数"]) {
    const data = option.series.find((series) => series.name === name)?.data;
    expect(data?.slice(-1)[0]).toEqual([cutoff, name === "累计执行数" ? 2 : 3]);
  }
  expect(api.workerTrends).toHaveBeenCalledWith(
    "bank",
    expect.objectContaining({ provider_id: "p", model_id: "m" }),
    expect.any(AbortSignal),
  );
});

it("整个时间区间在未来时不请求趋势接口", async () => {
  const now = Date.now();
  render(
    <WorkerTrendDialog
      pool={{ provider_id: "p", model_id: "m" } as CronDispatchCapacityItem}
      history={[]}
      scope={{
        source: "bank",
        start: new Date(now + 3_600_000).toISOString(),
        end: new Date(now + 7_200_000).toISOString(),
        refresh: 0,
      }}
      onClose={() => {}}
    />,
  );
  expect(
    await screen.findByText("当前时间范围内暂无趋势记录"),
  ).toBeInTheDocument();
  expect(api.workerTrends).not.toHaveBeenCalled();
});

it("看板顶部不按子任务状态筛选", async () => {
  api.failureSummary.mockResolvedValue({
    total: 0,
    groups: [],
    queried_at: "2026-11-20T03:00:00Z",
  });
  render(<ManagedBatchDispatchPage />);
  const summary = await screen.findByRole("button", {
    name: /查看失败类型及详情/,
  });
  expect(
    screen.queryByRole("combobox", { name: /^子任务状态$/ }),
  ).not.toBeInTheDocument();
  expect(api.batches.mock.lastCall?.[1]).not.toHaveProperty("child_status");
  fireEvent.click(summary);
  await waitFor(() => expect(api.failureSummary).toHaveBeenCalledOnce());
  expect(api.failureSummary.mock.lastCall?.[1]).not.toHaveProperty(
    "child_status",
  );
});
it("非管理员不加载跨用户看板数据", () => {
  context.manager = false;
  render(<ManagedBatchDispatchPage />);
  expect(screen.getByText("仅管理员可访问批调度看板（新）")).toBeTruthy();
  expect(api.batches).not.toHaveBeenCalled();
  expect(api.workers).not.toHaveBeenCalled();
  expect(api.workerOccupants).not.toHaveBeenCalled();
});

it("成员筛选传给批次清单和失败汇总，并回到第一页", async () => {
  api.batches.mockResolvedValue({
    items: [],
    total: 8,
    stats: {
      total_batches: 8,
      total_members: 0,
      done_members: 0,
      failed_members: 0,
      running_batches: 0,
    },
  });
  api.failureSummary.mockResolvedValue({
    total: 0,
    groups: [],
    queried_at: "2026-11-24T01:00:00Z",
  });
  render(<ManagedBatchDispatchPage />);
  fireEvent.click(await screen.findByTitle("2"));
  await waitFor(() =>
    expect(api.batches).toHaveBeenLastCalledWith(
      "bank",
      expect.objectContaining({ page: 2 }),
      expect.any(AbortSignal),
    ),
  );
  const filter = screen.getByRole("combobox", { name: "可执行成员" });
  fireEvent.mouseDown(filter);
  fireEvent.click(await screen.findByText("有可执行成员", { exact: true }));
  await waitFor(() =>
    expect(api.batches).toHaveBeenLastCalledWith(
      "bank",
      expect.objectContaining({ has_members: true, page: 1 }),
      expect.any(AbortSignal),
    ),
  );
  fireEvent.mouseDown(filter);
  fireEvent.click(await screen.findByText("无可执行成员", { exact: true }));
  await waitFor(() =>
    expect(api.batches).toHaveBeenLastCalledWith(
      "bank",
      expect.objectContaining({ has_members: false, page: 1 }),
      expect.any(AbortSignal),
    ),
  );
  fireEvent.click(
    await screen.findByRole("button", { name: /查看失败类型及详情/ }),
  );
  await waitFor(() =>
    expect(api.failureSummary).toHaveBeenCalledWith(
      "bank",
      expect.objectContaining({ has_members: false }),
      expect.any(AbortSignal),
    ),
  );
});

it("当前 Worker 占用独立查询并展示任务明细", async () => {
  api.workerOccupants.mockResolvedValue({
    total: 1,
    page: 1,
    page_size: 10,
    sampled_at: "2026-11-12T01:00:00Z",
    items: [
      {
        id: "managed:one",
        provider_id: "provider",
        model_id: "model",
        tenant_id: "80074361",
        tenant_name: "测试人员",
        job_id: "worker-job",
        job_name: "日报定时任务",
        started_at: null,
        status: "accepted",
        execution_type: "daily_failure_retry",
      },
    ],
  });
  render(<ManagedBatchDispatchPage />);
  expect(
    await screen.findByRole("heading", { name: "当前 Worker 占用（1）" }),
  ).toBeVisible();
  expect(screen.getByText("测试人员")).toBeInTheDocument();
  expect(screen.getByText("80074361")).toBeInTheDocument();
  expect(screen.getByText("日报定时任务")).toBeInTheDocument();
  expect(screen.getByText("worker-job")).toBeInTheDocument();
  expect(screen.getByText("尚未开始")).toBeInTheDocument();
  expect(screen.getByText("整点补跑")).toBeInTheDocument();
  expect(api.workerOccupants).toHaveBeenCalledWith(
    "bank",
    { page: 1, page_size: 10 },
    expect.any(AbortSignal),
  );
});
it("确认后只提交预览快照，并刷新占用和批次", async () => {
  api.workerOccupants.mockResolvedValue({ total: 11, items: [] });
  const targets = {
    managed: ["managed-run"],
    legacy: [{ id: "11", attempt_count: 2, batch_id: "old-batch" }],
  };
  api.previewWorkerCleanup.mockResolvedValue(targets);
  api.cleanupWorkers.mockResolvedValue({ cleared: 1, skipped: 1 });
  render(<ManagedBatchDispatchPage />);
  await screen.findByRole("heading", { name: "当前 Worker 占用（11）" });
  fireEvent.click(screen.getByRole("button", { name: "清理占用" }));
  const dialog = await screen.findByRole("dialog", {
    name: "清理 Worker 占用",
  });
  expect(
    within(dialog).getByText("本来源全部模型池，共 2 条占用。"),
  ).toBeInTheDocument();
  expect(api.previewWorkerCleanup).toHaveBeenCalledWith("bank", undefined);
  expect(api.cleanupWorkers).not.toHaveBeenCalled();
  fireEvent.click(within(dialog).getByRole("button", { name: "确认清理" }));
  expect(await screen.findByText("已清理 1 条占用，跳过 1 条")).toBeVisible();
  expect(api.cleanupWorkers).toHaveBeenCalledWith("bank", targets);
  await waitFor(() => expect(api.workerOccupants).toHaveBeenCalledTimes(2));
  expect(api.batches).toHaveBeenCalledTimes(2);
});
it("零成员不伪造百分之百完成率，空数据没有旧接口回退", async () => {
  render(<ManagedBatchDispatchPage />);
  await waitFor(() => expect(api.batches).toHaveBeenCalled());
  const overview = screen.getByRole("region", { name: "新版批调度概览" });
  await waitFor(() =>
    expect(
      within(overview).getByText("任务完成率").parentElement?.textContent,
    ).toContain("-"),
  );
  expect(within(overview).queryByText("100%")).toBeNull();
  expect(await screen.findByText("当前范围内暂无批次")).toBeTruthy();
  expect(api.detail).not.toHaveBeenCalled();
});
it("共享容量中途失败明确标记不完整，不显示成功曲线", async () => {
  api.workers
    .mockResolvedValueOnce({
      source_id: "bank",
      policies: [],
      current_capacity: [],
      capacity_events: [],
      capacity_events_next_cursor: "next-page",
    })
    .mockRejectedValueOnce(new Error("history_unavailable"));
  render(<ManagedBatchDispatchPage />);
  expect(
    await screen.findByText("容量历史不完整：history_unavailable"),
  ).toBeTruthy();
  expect(screen.queryByText("测试容量曲线")).toBeNull();
});

it("批次列表显示父任务模型、入口暂停、成功失败及跳过数量", async () => {
  const batch = {
    batch_id: "batch",
    job_id: "parent",
    job_name: "日报",
    member_count: 4,
    done_count: 4,
    failed_count: 1,
    success_count: 2,
    skipped_count: 1,
    status: "failed",
    completion_rate: 1,
    dispatch_paused: true,
    provider_id: "provider",
    model_id: "model",
  };
  api.batches.mockResolvedValue({ items: [batch], total: 1, stats: {} });
  api.detail.mockResolvedValue({
    batch,
    members: [],
    member_total: 4,
    events: [],
    event_total: 0,
  });
  render(<ManagedBatchDispatchPage />);
  const row = await screen.findByRole("button", { name: /日报.*parent/ });
  expect(within(row).getByText("provider / model")).toBeInTheDocument();
  expect(within(row).getByText("成功 2 个")).toBeInTheDocument();
  expect(within(row).getByText("失败 1 个")).toBeInTheDocument();
  expect(within(row).getByText("跳过／取消 1 个")).toBeInTheDocument();
});

it("等待依赖的批次只显示一个主状态，下次检查时间单独展示", async () => {
  const batch = {
    batch_id: "batch-dependency",
    job_id: "parent",
    job_name: "等数据的任务",
    status: "pending",
    dependency_status: "waiting",
    dependency_next_check_at: "2026-12-03T08:20:00Z",
    member_count: 3,
    done_count: 0,
    failed_count: 0,
    completion_rate: 0,
  };
  api.batches.mockResolvedValue({ items: [batch], total: 1, stats: {} });
  api.detail.mockResolvedValue({
    batch,
    members: [],
    member_total: 3,
    events: [],
    event_total: 0,
  });
  render(<ManagedBatchDispatchPage />);
  const row = within(
    await screen.findByRole("button", { name: /等数据的任务/ }),
  );
  expect(row.getByText("等待依赖")).toBeVisible();
  expect(row.queryByText("等待处理")).toBeNull();
  expect(row.getByTitle(/^下次检查 /)).toHaveTextContent(/下次 \d\d:\d\d:\d\d/);
  expect(row.getByText("0/3")).toBeVisible();
});

it("运行中批次只提示入口暂停，不误称已入队任务暂停", async () => {
  const batch = {
    batch_id: "batch",
    job_id: "parent",
    job_name: "日报",
    member_count: 4,
    done_count: 1,
    failed_count: 0,
    success_count: 1,
    skipped_count: 0,
    status: "running",
    completion_rate: 0.25,
    dispatch_paused: true,
  };
  api.batches.mockResolvedValue({ items: [batch], total: 1, stats: {} });
  api.detail.mockResolvedValue({
    batch,
    members: [],
    member_total: 4,
    events: [],
    event_total: 0,
  });
  render(<ManagedBatchDispatchPage />);
  expect(await screen.findByText("批调度入口已暂停")).toBeInTheDocument();
  expect(screen.queryByText("后续调度已暂停")).toBeNull();
});

it("批次进入终态时在列表展示完成时间", async () => {
  const batch = {
    batch_id: "batch-done",
    job_id: "parent",
    job_name: "日报",
    member_count: 2,
    done_count: 2,
    failed_count: 0,
    success_count: 2,
    skipped_count: 0,
    active_count: 0,
    waiting_count: 0,
    completion_rate: 1,
    status: "completed",
    logical_fire_at: "2026-11-25T01:00:00Z",
    physical_fire_at: "2026-11-25T00:59:00Z",
    created_at: "2026-11-25T01:00:05Z",
    finished_at: "2026-11-25T01:20:00Z",
    dispatch_paused: false,
    batch_paused: false,
  };
  api.batches.mockResolvedValue({
    items: [batch],
    total: 1,
    stats: {
      total_batches: 1,
      total_members: 2,
      done_members: 2,
      failed_members: 0,
      running_batches: 0,
    },
  });
  api.detail.mockResolvedValue({
    batch,
    members: [],
    member_total: 0,
    events: [],
    event_total: 0,
  });
  render(<ManagedBatchDispatchPage />);
  // 列表行与详情信息条各展示一处完成时间。
  expect(await screen.findAllByText(/^完成 /)).toHaveLength(2);
});

it("从任务菜单设置关注等级和 Worker 比例后刷新列表", async () => {
  const batch = {
    batch_id: "batch-ctx",
    job_id: "parent",
    job_name: "右键测试任务",
    member_count: 1,
    done_count: 1,
    failed_count: 0,
    success_count: 1,
    skipped_count: 0,
    active_count: 0,
    waiting_count: 0,
    completion_rate: 1,
    status: "completed",
    batch_follow_level: 0,
    batch_worker_ratio: 100,
    batch_worker_ratio_editable: true,
    logical_fire_at: "2026-11-25T01:00:00Z",
    physical_fire_at: "2026-11-25T00:59:00Z",
    created_at: "2026-11-25T01:00:05Z",
    finished_at: "2026-11-25T01:20:00Z",
    dispatch_paused: false,
    batch_paused: false,
  };
  api.batches.mockResolvedValue({
    items: [batch],
    total: 1,
    stats: {
      total_batches: 1,
      total_members: 1,
      done_members: 1,
      failed_members: 0,
      running_batches: 0,
    },
  });
  api.detail.mockResolvedValue({
    batch,
    members: [],
    member_total: 0,
    events: [],
    event_total: 0,
  });
  api.follow.mockResolvedValue({
    batch_id: "batch-ctx",
    batch_follow_level: 4,
  });
  render(<ManagedBatchDispatchPage />);
  // 任务名同时出现在列表行与详情标题，取可点击的列表行。
  const matches = await screen.findAllByText("右键测试任务");
  const row = matches.map((node) => node.closest("button")).find(Boolean);
  expect(row).not.toBeNull();
  fireEvent.contextMenu(row as HTMLElement);
  fireEvent.click(await screen.findByText("关注 L4"));
  await waitFor(() =>
    expect(api.follow).toHaveBeenCalledWith("bank", "batch-ctx", 4),
  );
  await waitFor(() => expect(api.batches).toHaveBeenCalledTimes(2));
  api.setWorkerRatio.mockResolvedValue({
    batch_id: "batch-ctx",
    batch_worker_ratio: 37,
  });
  const refreshedNames = await screen.findAllByText("右键测试任务");
  const refreshedRow = refreshedNames
    .map((node) => node.closest("button"))
    .find(Boolean);
  fireEvent.keyDown(refreshedRow as HTMLElement, {
    key: "F10",
    shiftKey: true,
  });
  fireEvent.click(await screen.findByText("最大占用 Worker 比例…"));
  const input = await screen.findByLabelText("最大占用 Worker 比例");
  expect(input).toHaveValue("100");
  fireEvent.change(input, { target: { value: "37" } });
  fireEvent.click(screen.getByRole("button", { name: "保存比例" }));
  await waitFor(() =>
    expect(api.setWorkerRatio).toHaveBeenCalledWith("bank", "batch-ctx", 37),
  );
  await waitFor(() => expect(api.batches).toHaveBeenCalledTimes(3));
}, 20000);

it("有关注等级时在任务名下方展示星星图标", async () => {
  const batch = {
    batch_id: "batch-stars",
    job_id: "parent",
    job_name: "星标测试任务",
    member_count: 1,
    done_count: 1,
    failed_count: 0,
    success_count: 1,
    skipped_count: 0,
    active_count: 0,
    waiting_count: 0,
    completion_rate: 1,
    status: "completed",
    batch_follow_level: 3,
    batch_worker_ratio: 37,
    batch_worker_ratio_editable: false,
    logical_fire_at: "2026-11-25T01:00:00Z",
    physical_fire_at: "2026-11-25T00:59:00Z",
    created_at: "2026-11-25T01:00:05Z",
    finished_at: "2026-11-25T01:20:00Z",
    dispatch_paused: false,
    batch_paused: false,
  };
  api.batches.mockResolvedValue({
    items: [batch],
    total: 1,
    stats: {
      total_batches: 1,
      total_members: 1,
      done_members: 1,
      failed_members: 0,
      running_batches: 0,
    },
  });
  api.detail.mockResolvedValue({
    batch,
    members: [],
    member_total: 0,
    events: [],
    event_total: 0,
  });
  render(<ManagedBatchDispatchPage />);
  const stars = await screen.findByLabelText("关注等级 3");
  expect(stars.querySelectorAll("svg")).toHaveLength(3);
  expect(
    within(stars.closest("button") as HTMLElement).getByText("37%"),
  ).toBeInTheDocument();
  // 等级不再出现在状态/进度列。
  expect(
    within(stars.closest("button") as HTMLElement).queryByText("关注 L3"),
  ).toBeNull();
});

it("按关注等级筛选批次", async () => {
  api.batches.mockResolvedValue({
    items: [],
    total: 0,
    stats: {
      total_batches: 0,
      total_members: 0,
      done_members: 0,
      failed_members: 0,
      running_batches: 0,
    },
  });
  render(<ManagedBatchDispatchPage />);
  await waitFor(() => expect(api.batches).toHaveBeenCalled());
  const lastFilters = () =>
    api.batches.mock.lastCall?.[1] as Record<string, unknown>;
  const pick = async (label: string) => {
    fireEvent.mouseDown(screen.getByRole("combobox", { name: "关注等级筛选" }));
    fireEvent.click(await screen.findByText(label, { exact: true }));
  };

  await pick("已关注");
  await waitFor(() => expect(lastFilters().follow_min).toBe(1));
  expect(lastFilters().follow_max).toBeUndefined();

  await pick("未关注");
  await waitFor(() => expect(lastFilters().follow_max).toBe(0));
  expect(lastFilters().follow_min).toBeUndefined();

  await pick("关注 L3");
  await waitFor(() => expect(lastFilters().follow_min).toBe(3));
  expect(lastFilters().follow_max).toBe(3);
});
