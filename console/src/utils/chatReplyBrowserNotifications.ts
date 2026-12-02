export const CHAT_NOTIFICATION_PERMISSION_PATH =
  "/chat-notification-permission";

export function isChatNotificationPermissionPage() {
  return (
    window.self === window.top &&
    window.location.pathname
      .replace(/^\/console(?=\/)/, "")
      .replace(/\/$/, "") === CHAT_NOTIFICATION_PERMISSION_PATH
  );
}

export function getChatNotificationPermission() {
  if (!window.isSecureContext || typeof window.Notification !== "function") {
    return "unavailable";
  }
  return window.Notification.permission;
}

export function showChatReplyBrowserNotification(
  replyId: string,
  openChat: () => void,
) {
  if (
    document.visibilityState !== "hidden" ||
    getChatNotificationPermission() !== "granted"
  ) {
    return;
  }

  let notification: Notification;
  try {
    notification = new Notification("Claw 已回复", {
      tag: `claw-chat-reply-${replyId}`,
    });
  } catch {
    // Notification restrictions can change while the chat stays open.
    return;
  }
  notification.onclick = () => {
    try {
      window.top?.focus();
    } catch {
      // The embedding browser may reject a cross-origin focus request.
    }
    notification.close();
    openChat();
  };
}
