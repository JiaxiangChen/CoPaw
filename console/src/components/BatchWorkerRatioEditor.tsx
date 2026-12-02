import { useEffect, useId, useRef, useState } from "react";
import { Input, Space, Typography } from "antd";
import { Button } from "@agentscope-ai/design";

interface Props {
  value: number;
  disabled?: boolean;
  /** 开启后不显示保存按钮：失焦、回车或停止输入后自动提交。 */
  autoSave?: boolean;
  onSavingChange?: (saving: boolean) => void;
  onSave: (ratio: number) => Promise<void>;
}

const AUTO_SAVE_DELAY_MS = 500;

function parseRatio(text: string): number | null {
  if (!/^[0-9]{1,3}$/.test(text)) return null;
  const ratio = Number(text);
  return ratio >= 1 && ratio <= 100 ? ratio : null;
}

export default function BatchWorkerRatioEditor({
  value,
  disabled,
  autoSave = false,
  onSavingChange,
  onSave,
}: Props) {
  const helpId = useId();
  const [draft, setDraft] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [failed, setFailed] = useState(false);
  const timer = useRef<number | null>(null);
  const input = draft ?? String(value);
  const ratio = parseRatio(input);
  const valid = ratio !== null;
  const locked = disabled || saving || !valid || ratio === value;

  const clearTimer = () => {
    if (timer.current !== null) {
      window.clearTimeout(timer.current);
      timer.current = null;
    }
  };

  const commit = async (next: number) => {
    if (disabled || saving || next === value) return;
    clearTimer();
    setSaving(true);
    setFailed(false);
    onSavingChange?.(true);
    try {
      await onSave(next);
      setDraft(autoSave ? String(next) : null);
    } catch {
      setFailed(true);
    } finally {
      setSaving(false);
      onSavingChange?.(false);
    }
  };
  // 防抖回调早于下一次渲染，用 ref 读取最新的提交状态。
  const commitRef = useRef(commit);
  commitRef.current = commit;

  useEffect(
    () => () => {
      if (timer.current !== null) window.clearTimeout(timer.current);
    },
    [],
  );

  const scheduleSave = (text: string) => {
    clearTimer();
    if (!autoSave) return;
    const next = parseRatio(text);
    if (next === null || next === value) return;
    timer.current = window.setTimeout(() => {
      timer.current = null;
      void commitRef.current(next);
    }, AUTO_SAVE_DELAY_MS);
  };

  return (
    <Space direction="vertical" size={4}>
      <Space wrap>
        <label htmlFor={`${helpId}-ratio`}>最大占用 Worker 比例</label>
        <Input
          id={`${helpId}-ratio`}
          inputMode="numeric"
          style={{ width: 88 }}
          suffix="%"
          disabled={disabled || saving}
          value={input}
          aria-describedby={helpId}
          aria-invalid={!valid}
          status={valid ? undefined : "error"}
          onChange={(event) => {
            const text = event.target.value;
            setDraft(text);
            setFailed(false);
            scheduleSave(text);
          }}
          onPressEnter={(event) => {
            event.preventDefault();
            const next = parseRatio(event.currentTarget.value);
            if (next !== null) void commitRef.current(next);
          }}
          onBlur={() => {
            if (!autoSave) return;
            const next = parseRatio(input);
            if (next !== null) void commitRef.current(next);
          }}
        />
        {!autoSave && (
          <Button
            disabled={locked}
            loading={saving}
            onClick={() => {
              if (ratio !== null) void commit(ratio);
            }}
          >
            保存比例
          </Button>
        )}
        {autoSave && saving && (
          <Typography.Text type="secondary" role="status">
            保存中…
          </Typography.Text>
        )}
      </Space>
      <Typography.Text id={helpId} type="secondary">
        {autoSave
          ? "修改后自动生效。适用于该父任务下的所有批次，100% 表示不限制。"
          : "适用于该父任务下的所有批次。100% 表示不限制。"}
      </Typography.Text>
      {(!valid || failed) && (
        <Typography.Text type="danger" role="alert">
          {valid ? "比例保存失败，请重试。" : "请输入 1–100 的整数。"}
        </Typography.Text>
      )}
    </Space>
  );
}
