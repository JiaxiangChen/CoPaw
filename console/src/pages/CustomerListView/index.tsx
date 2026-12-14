/** 独立今日任务入口：复用智拓今日任务，配置初始化角色与名单参数策略。 */
import { useEffect } from "react";
import AuthGuard from "@/access/AuthGuard";
import Tasks from "../WealthWorkbench/Tasks";
import { DialogHost } from "../WealthWorkbench/components/DialogHost";
import { IconDefs } from "../WealthWorkbench/components/Icon";
import { useWealthStore } from "../WealthWorkbench/store";
import styles from "../WealthWorkbench/index.module.less";

export default function CustomerListView() {
  const initialized = useWealthStore((state) => state.initialized);
  const standaloneTasks = useWealthStore((state) => state.standaloneTasks);
  const init = useWealthStore((state) => state.init);

  useEffect(() => {
    void init({ role: "rm", standaloneTasks: true });
  }, [init]);

  return (
    <AuthGuard>
      <div className={`${styles.root} ${styles.withoutHeader}`}>
        <IconDefs />
        <main className={styles.main} id="main">
          <div className={styles.page}>
            {initialized && standaloneTasks && <Tasks page="today" />}
          </div>
        </main>
        <DialogHost />
      </div>
    </AuthGuard>
  );
}
