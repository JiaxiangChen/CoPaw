import { afterEach, describe, expect, it, vi } from "vitest";
import { showChatReplyBrowserNotification } from "./chatReplyBrowserNotifications";

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("chat reply browser notifications", () => {
  it.each([
    ["visible", "granted"],
    ["hidden", "denied"],
    ["hidden", "default"],
  ] as const)(
    "stays quiet with visibility %s and permission %s",
    (visibility, permission) => {
      const notification = Object.assign(vi.fn(), { permission });
      vi.stubGlobal("isSecureContext", true);
      vi.stubGlobal("Notification", notification);
      vi.spyOn(document, "visibilityState", "get").mockReturnValue(visibility);

      showChatReplyBrowserNotification("reply-1", vi.fn());

      expect(notification).not.toHaveBeenCalled();
    },
  );

  it("uses a generic title and opens the chat when the notification is clicked", () => {
    const displayed = { onclick: null as (() => void) | null, close: vi.fn() };
    const notification = Object.assign(
      vi.fn(function () {
        return displayed;
      }),
      { permission: "granted" },
    );
    const openChat = vi.fn();
    const focus = vi.spyOn(window, "focus").mockImplementation(() => {
      throw new Error("Cannot focus the embedding window");
    });
    vi.stubGlobal("isSecureContext", true);
    vi.stubGlobal("Notification", notification);
    vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");

    showChatReplyBrowserNotification("reply-1", openChat);
    expect(notification).toHaveBeenCalledWith("Claw 已回复", {
      tag: "claw-chat-reply-reply-1",
    });
    expect(openChat).not.toHaveBeenCalled();

    displayed.onclick?.();
    expect(focus).toHaveBeenCalledOnce();
    expect(displayed.close).toHaveBeenCalledOnce();
    expect(openChat).toHaveBeenCalledOnce();
  });
});
