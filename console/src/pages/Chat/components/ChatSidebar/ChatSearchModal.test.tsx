import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import ChatSearchModal from "./ChatSearchModal";

const request = vi.hoisted(() => vi.fn());
vi.mock("@/api/request", () => ({ request }));
vi.mock("antd", () => ({
  Modal: ({ children, title }: any) => (
    <div role="dialog" aria-label={title}>
      {children}
    </div>
  ),
  Input: (props: any) => <input {...props} />,
  Button: ({ children, ...props }: any) => (
    <button {...props}>{children}</button>
  ),
  Spin: () => <span>Loading</span>,
}));

it("loads recent sessions, pages, and opens the selected Chat when two results share a session", async () => {
  request.mockResolvedValueOnce({
    items: [
      {
        id: "1",
        session_id: "session-1",
        name: "First",
        updated_at: "2026-01-01",
      },
    ],
    next_cursor: "next",
  });
  request.mockResolvedValueOnce({
    items: [
      {
        id: "2",
        session_id: "session-1",
        name: "Second",
        updated_at: "2026-01-02",
      },
    ],
    next_cursor: null,
  });
  const openChat = vi.fn();
  render(<ChatSearchModal open onClose={vi.fn()} onOpenChat={openChat} />);
  expect(await screen.findByRole("button", { name: /First/ })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "加载更多" }));
  fireEvent.click(await screen.findByRole("button", { name: /Second/ }));
  expect(openChat).toHaveBeenCalledWith("2");
});

it("discards a delayed response when the scope changes", async () => {
  let resolveOld!: (value: unknown) => void;
  request.mockReset();
  request.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        resolveOld = resolve;
      }),
  );
  request.mockResolvedValueOnce({
    items: [
      {
        id: "new",
        session_id: "new",
        name: "New scope",
        updated_at: "2026-01-01",
      },
    ],
    next_cursor: null,
  });
  const renderModal = (scope: string) => (
    <ChatSearchModal key={scope} open onClose={vi.fn()} onOpenChat={vi.fn()} />
  );
  const view = render(renderModal("old"));
  await new Promise((resolve) => setTimeout(resolve, 300));
  view.rerender(renderModal("new"));
  expect(await screen.findByRole("button", { name: /New scope/ })).toBeTruthy();
  resolveOld({
    items: [
      {
        id: "old",
        session_id: "old",
        name: "Old scope",
        updated_at: "2026-01-01",
      },
    ],
    next_cursor: null,
  });
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(screen.queryByText("Old scope")).toBeNull();
});

it("renders the snippet as text with UTF-16 highlights", async () => {
  request.mockResolvedValueOnce({
    items: [
      {
        id: "chat",
        name: "Title",
        updated_at: "2026-01-01",
        snippet: {
          text: "😀 alpha <example>",
          highlights: [{ start: 3, end: 8 }],
        },
      },
    ],
    next_cursor: null,
  });
  render(<ChatSearchModal open onClose={vi.fn()} onOpenChat={vi.fn()} />);
  const result = await screen.findByRole("button", { name: /Title/ });
  expect(result.querySelector("mark")?.textContent).toBe("alpha");
  expect(result.textContent).toContain("😀 alpha <example>");
});
