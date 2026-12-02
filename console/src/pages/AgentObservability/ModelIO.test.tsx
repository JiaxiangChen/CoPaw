import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import ModelIO from "./ModelIO";

const request = vi.hoisted(() => vi.fn());
vi.mock("../../api/request", () => ({ request }));
vi.mock("@/api/config", () => ({ getApiUrl: (path: string) => `/api${path}` }));
vi.mock("@/api/authHeaders", () => ({
  buildAuthHeaders: () => ({ "X-User-Id": "user" }),
}));
beforeEach(() => request.mockReset());
afterEach(cleanup);

it("loads input first, mounts long content only when expanded, and loads output on demand", async () => {
  const longText = "x".repeat(100000);
  request
    .mockResolvedValueOnce({
      status: "available",
      payload: {
        messages: [{ role: "user", content: longText }],
        kwargs: { tools: [] },
      },
    })
    .mockResolvedValueOnce({
      status: "available",
      payload: {
        completeness: "partial",
        result: { content: [{ type: "text", text: "answer" }] },
      },
    });
  render(<ModelIO runId="run" spanId="span" sourceKey="source" />);
  const message = await screen.findByText("1. user");
  expect(document.querySelector("pre")).toBeNull();
  fireEvent.click(message);
  await waitFor(() =>
    expect(document.querySelector("pre")?.textContent).toContain(longText),
  );
  fireEvent.click(screen.getByRole("button", { name: /输\s*出/ }));
  expect(await screen.findByText("部分输出")).toBeInTheDocument();
  expect(request).toHaveBeenCalledTimes(2);
  expect(request.mock.calls[0][0]).toContain("direction=input");
  expect(request.mock.calls[1][0]).toContain("direction=output");
});

it("ignores a late response after switching direction", async () => {
  let resolveInput: (value: unknown) => void = () => {};
  request
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveInput = resolve;
        }),
    )
    .mockResolvedValueOnce({
      status: "available",
      payload: { result: { content: [] } },
    });
  render(<ModelIO runId="run" spanId="span" sourceKey="source" />);
  fireEvent.click(screen.getByRole("button", { name: /输\s*出/ }));
  expect(await screen.findByText("模型返回空内容")).toBeInTheDocument();
  resolveInput({
    status: "available",
    payload: { messages: [{ role: "old", content: "stale" }] },
  });
  await waitFor(() =>
    expect(screen.queryByText("1. old")).not.toBeInTheDocument(),
  );
});

it("shows unsupported provider state and raw request messages", async () => {
  request
    .mockResolvedValueOnce({
      status: "available",
      payload: {
        kwargs: { messages: [{ role: "system", content: "prompt" }] },
      },
    })
    .mockResolvedValueOnce({ status: "not_saved", capture: "unsupported" });
  render(<ModelIO runId="run" spanId="span" sourceKey="source" />);
  expect(await screen.findByText("1. system")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /输\s*出/ }));
  expect(
    await screen.findByText("Provider 正文采集暂不可用"),
  ).toBeInTheDocument();
});

it("explains why a model snapshot is missing", async () => {
  request.mockResolvedValueOnce({
    status: "not_saved",
    reason: "capture_dropped",
  });
  render(<ModelIO runId="run" spanId="span" sourceKey="source" />);
  expect(
    await screen.findByText("未留存 · 正文采集已丢弃（队列或写入失败）"),
  ).toBeInTheDocument();
});

it("shows media positions and reports missing or inaccessible originals", async () => {
  request.mockResolvedValueOnce({
    status: "available",
    payload: {
      messages: [
        {
          role: "user",
          content: [
            { type: "image", media_reference: "/workspace/media/a.png" },
            { type: "audio", media_reference: null },
          ],
        },
      ],
    },
  });
  const fetchMock = vi
    .spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(new Response("missing", { status: 404 }));
  render(<ModelIO runId="run" spanId="span" sourceKey="source" />);
  expect(
    await screen.findByText(/图片.*\[0\].content\[0\]/),
  ).toBeInTheDocument();
  expect(screen.getByText(/音频.*\[0\].content\[1\]/)).toBeInTheDocument();
  expect(screen.getAllByText("原内容不可回读")).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: /查\s*看/ }));
  await waitFor(() =>
    expect(screen.getAllByText("原内容不可回读")).toHaveLength(2),
  );
  expect(fetchMock).toHaveBeenCalledTimes(1);
  fetchMock.mockRestore();
});

it("keeps input available when only the output snapshot is missing", async () => {
  request
    .mockResolvedValueOnce({
      status: "available",
      payload: { messages: [{ role: "user", content: "input" }] },
    })
    .mockResolvedValueOnce({ status: "not_saved", reason: "snapshot_missing" });
  render(<ModelIO runId="run" spanId="span" sourceKey="source" />);
  expect(await screen.findByText("1. user")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /输\s*出/ }));
  expect(
    await screen.findByText("未留存 · 已尝试写入，但未读到快照"),
  ).toBeInTheDocument();
  expect(request.mock.calls.map(([path]) => path)).toEqual([
    expect.stringContaining("direction=input"),
    expect.stringContaining("direction=output"),
  ]);
});
