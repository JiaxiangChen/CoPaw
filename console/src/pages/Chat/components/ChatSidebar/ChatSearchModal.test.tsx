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

it("loads recent sessions, pages, and opens a selected session", async () => {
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
        session_id: "session-2",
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
  expect(openChat).toHaveBeenCalledWith("session-2");
});
