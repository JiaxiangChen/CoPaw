import { useId, useState } from "react";
import { Input, Space, Typography } from "antd";
import { Button } from "@agentscope-ai/design";

interface Props {
  value: number;
  disabled?: boolean;
  onSavingChange?: (saving: boolean) => void;
  onSave: (ratio: number) => Promise<void>;
}

export default function BatchWorkerRatioEditor({
  value,
  disabled,
  onSavingChange,
  onSave,
}: Props) {
  const helpId = useId();
  const [draft, setDraft] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [failed, setFailed] = useState(false);
  const input = draft ?? String(value);
  const ratio = Number(input);
  const valid = /^[0-9]{1,3}$/.test(input) && ratio >= 1 && ratio <= 100;
  const locked = disabled || saving || !valid || ratio === value;

  const save = async () => {
    if (locked) return;
    setSaving(true);
    setFailed(false);
    onSavingChange?.(true);
    try {
      await onSave(ratio);
      setDraft(null);
    } catch {
      setFailed(true);
    } finally {
      setSaving(false);
      onSavingChange?.(false);
    }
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
            setDraft(event.target.value);
            setFailed(false);
          }}
          onPressEnter={(event) => {
            event.preventDefault();
            void save();
          }}
        />
        <Button disabled={locked} loading={saving} onClick={() => void save()}>
          保存比例
        </Button>
      </Space>
      <Typography.Text id={helpId} type="secondary">
        适用于该父任务下的所有批次。100% 表示不限制。
      </Typography.Text>
      {(!valid || failed) && (
        <Typography.Text type="danger" role="alert">
          {valid ? "比例保存失败，请重试。" : "请输入 1–100 的整数。"}
        </Typography.Text>
      )}
    </Space>
  );
}
