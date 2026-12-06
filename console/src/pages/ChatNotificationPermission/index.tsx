import { useState } from "react";
import { Button } from "antd";
import { getChatNotificationPermission } from "@/utils/chatReplyBrowserNotifications";
import styles from "./index.module.less";

export default function ChatNotificationPermission() {
  const [permission, setPermission] = useState(getChatNotificationPermission);
  const [pending, setPending] = useState(false);
  const [failed, setFailed] = useState(false);

  const requestPermission = async () => {
    setPending(true);
    setFailed(false);
    try {
      setPermission(await Notification.requestPermission());
    } catch {
      setFailed(true);
    } finally {
      setPending(false);
    }
  };

  return (
    <main className={styles.page}>
      <section className={styles.content} aria-labelledby="notification-title">
        <h1 id="notification-title">Claw 回答完成提醒</h1>
        <p role="status">
          {permission === "granted"
            ? "已允许浏览器通知。可以关闭此标签页，返回原来的聊天。"
            : permission === "denied"
            ? "浏览器已阻止通知。请在地址栏的网站设置中允许通知，然后刷新此页。"
            : permission === "unavailable"
            ? "当前页面无法使用浏览器通知，请使用支持通知的浏览器打开 CoPaw 的 HTTPS 页面。"
            : "允许后，切到其他浏览器标签页时，可以收到 Claw 的回复提醒。"}
        </p>
        {permission === "default" && (
          <Button type="primary" loading={pending} onClick={requestPermission}>
            允许浏览器通知
          </Button>
        )}
        {failed && (
          <p role="alert">无法请求通知权限，请检查浏览器的网站设置。</p>
        )}
      </section>
    </main>
  );
}
