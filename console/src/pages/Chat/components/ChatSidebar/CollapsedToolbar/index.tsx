import React from "react";
import { Tooltip } from "antd";
import { Search } from "lucide-react";
import { NewChatIcon, TasksIcon, HistoryIcon } from "./icons";
import Style from "./style";

export type PanelType = "tasks" | "history" | null;

export interface CollapsedToolbarProps {
  activePanel: PanelType;
  onIconClick: (panel: PanelType) => void;
  onNewChat: () => void;
  taskBadgeCount?: number;
  onSearch?: () => void;
}

export default function CollapsedToolbar({
  activePanel,
  onIconClick,
  onNewChat,
  taskBadgeCount = 0,
  onSearch,
}: CollapsedToolbarProps) {
  const handleNewChat = () => {
    onNewChat();
  };

  const handleTasks = () => {
    onIconClick(activePanel === "tasks" ? null : "tasks");
  };

  const handleHistory = () => {
    onIconClick(activePanel === "history" ? null : "history");
  };

  return (
    <>
      <Style />
      <div className="collapsed-toolbar">
        <div className="collapsed-toolbar-icons">
          {/* New Chat */}
          <Tooltip
            title="新建会话"
            placement="right"
            mouseEnterDelay={0.3}
            overlayStyle={{ pointerEvents: "none" }}
          >
            <button
              className="collapsed-toolbar-icon-btn"
              onClick={handleNewChat}
              type="button"
              aria-label="新建会话"
            >
              <NewChatIcon active={false} />
            </button>
          </Tooltip>

          {onSearch && (
            <Tooltip title="搜索会话" placement="right">
              <button
                className="collapsed-toolbar-icon-btn"
                onClick={onSearch}
                type="button"
                aria-label="搜索会话"
              >
                <Search size={18} />
              </button>
            </Tooltip>
          )}

          {/* Tasks */}
          <Tooltip
            title="我的任务"
            placement="right"
            mouseEnterDelay={0.3}
            overlayStyle={{ pointerEvents: "none" }}
          >
            <button
              className="collapsed-toolbar-icon-btn"
              onClick={handleTasks}
              type="button"
              aria-label="我的任务"
            >
              <TasksIcon active={activePanel === "tasks"} />
              {taskBadgeCount > 0 && (
                <span className="collapsed-toolbar-badge">
                  {taskBadgeCount > 99 ? "99+" : taskBadgeCount}
                </span>
              )}
            </button>
          </Tooltip>

          {/* History */}
          <Tooltip
            title="历史记录"
            placement="right"
            mouseEnterDelay={0.3}
            overlayStyle={{ pointerEvents: "none" }}
          >
            <button
              className="collapsed-toolbar-icon-btn"
              onClick={handleHistory}
              type="button"
              aria-label="历史记录"
            >
              <HistoryIcon active={activePanel === "history"} />
            </button>
          </Tooltip>
        </div>
      </div>
    </>
  );
}
