import { useEffect, useState } from "react";
import { Button } from "antd";
import { useHref } from "react-router-dom";
import {
  CHAT_NOTIFICATION_PERMISSION_PATH,
  getChatNotificationPermission,
} from "@/utils/chatReplyBrowserNotifications";

export default function ChatNotificationPermissionLink() {
  const href = useHref(CHAT_NOTIFICATION_PERMISSION_PATH);
  const [permission, setPermission] = useState(getChatNotificationPermission);

  useEffect(() => {
    const refresh = () => setPermission(getChatNotificationPermission());
    window.addEventListener("focus", refresh);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      window.removeEventListener("focus", refresh);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, []);

  if (permission === "granted" || permission === "unavailable") return null;

  return (
    <Button
      type="link"
      size="small"
      href={href}
      target="_blank"
      rel="noopener noreferrer"
    >
      {permission === "denied" && window.self === window.top
        ? "查看通知设置"
        : "允许浏览器通知"}
    </Button>
  );
}
