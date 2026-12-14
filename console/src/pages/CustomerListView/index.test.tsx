import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { request } from "@/api/request";
import { useIframeStore } from "@/stores/iframeStore";
import CustomerListView from "./index";
import { useWealthStore } from "../WealthWorkbench/store";

vi.mock("@/access/AuthGuard", () => ({
  default: ({ children }: { children: React.ReactNode }) => children,
}));
vi.mock("@/api/request", () => ({ request: vi.fn() }));
vi.mock("@/utils/identity", () => ({ getUserId: () => "10086" }));

beforeEach(() => {
  useWealthStore.setState(useWealthStore.getInitialState(), true);
});

afterEach(() => {
  cleanup();
  useWealthStore.setState(useWealthStore.getInitialState(), true);
  useIframeStore.setState(useIframeStore.getInitialState(), true);
  vi.resetAllMocks();
});

it("独立入口可双向切换视角，按对应场景范围查询并保留 iframe 来源", async () => {
  useIframeStore.setState({
    userId: "10086",
    bbk: "755",
    orgCode: "0755001",
    pageSource: "RM",
    platformSource: "SKILL_CONFIG",
  });
  const scenes = ["场景甲", "场景乙"].map((sceneName, index) => ({
    sceneId: `skill-${index + 1}`,
    sceneName,
    category: "finance",
    categoryLabel: "理财",
    startDate: "2020-01-01",
    endDate: "2099-12-31",
    cronExpr: "0 9 * * *",
  }));
  const queries: unknown[] = [];
  vi.mocked(request).mockImplementation(async (path, options) => {
    if (path.startsWith("/zt/wealth/plans?")) {
      expect(new URLSearchParams(path.split("?")[1]).get("role")).toBe("rm");
      return {
        code: 200,
        data: {
          items: [
            {
              id: "plan",
              name: "经营规划",
              publishStatus: "published",
              periodStart: "2020-01-01",
              periodEnd: "2099-12-31",
              scenes,
              targets: [],
            },
          ],
        },
      } as never;
    }
    expect(path).toBe("/agent/workspace/name-list");
    const query = JSON.parse(String(options?.body));
    queries.push(query);
    return {
      code: 200,
      data: {
        list: scenes.flatMap(({ sceneId, sceneName }, index) =>
          query.skillIds.some(
            ({ skillId }: { skillId: string }) => skillId === sceneId,
          )
            ? [
                {
                  custUid: `customer-${index}`,
                  custNm: `名单客户${index + 1}`,
                  skillList: [{ skillId: sceneId, skillName: sceneName }],
                },
              ]
            : [],
        ),
      },
    } as never;
  });

  render(
    <MemoryRouter initialEntries={["/customerListView?skillId=skill-2"]}>
      <CustomerListView />
    </MemoryRouter>,
  );

  expect(await screen.findByText("名单客户2")).toBeInTheDocument();
  expect(screen.queryByText("名单客户1")).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "客户视角" }));
  expect(await screen.findByText("名单客户1")).toBeInTheDocument();
  expect(screen.getByText("名单客户2")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "经营视角" }));
  expect(await screen.findByText("名单客户2")).toBeInTheDocument();
  expect(screen.queryByText("名单客户1")).not.toBeInTheDocument();
  expect(queries).toEqual(
    [["skill-2"], ["skill-1", "skill-2"], ["skill-2"]].map((skillIds) => ({
      skillIds: skillIds.map((skillId) => ({ skillId })),
      bbkId: "755",
      sapId: "10086",
      platformSource: "SKILL_CONFIG",
      pageSource: "RM",
      touched: 2,
    })),
  );
});
