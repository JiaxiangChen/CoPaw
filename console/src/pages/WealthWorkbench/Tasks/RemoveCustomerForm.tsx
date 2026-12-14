import cx from "classnames";
import styles from "../index.module.less";

export interface RemoveReason {
  reasonType: string;
  reasonName: string;
}

const REMOVE_REASONS: RemoveReason[] = [
  {
    reasonType: "contact_refused_or_unreachable",
    reasonName: "客户拒绝联系或联系不上",
  },
  { reasonType: "inaccurate_ai_advice", reasonName: "AI经营建议不准" },
  {
    reasonType: "inaccurate_recommendation_reason",
    reasonName: "AI推荐理由不准",
  },
  {
    reasonType: "funds_allocated_or_no_demand",
    reasonName: "客户资金已有安排或无配置需求",
  },
  { reasonType: "deal_completed", reasonName: "客户已成交" },
  { reasonType: "follow_up_later", reasonName: "客户待后续跟进" },
  { reasonType: "recently_contacted", reasonName: "近期联系过" },
  { reasonType: "other", reasonName: "其他" },
];

export function RemoveCustomerForm({
  customerName,
  selected,
  customReason,
  onChange,
  onCustomReasonChange,
}: {
  customerName: string;
  selected: RemoveReason | null;
  customReason: string;
  onChange: (reason: RemoveReason) => void;
  onCustomReasonChange: (value: string) => void;
}) {
  return (
    <div className={styles.removeCustomerForm}>
      <strong className={styles.removeCustomerName}>
        客户姓名：{customerName}
      </strong>
      <p className={styles.removeCustomerPrompt}>
        今天不联系这位客户，主要是什么原因？
      </p>
      <div
        className={styles.removeReasonList}
        role="radiogroup"
        aria-label="不联系客户的原因"
      >
        {REMOVE_REASONS.map((reason) => (
          <label
            key={reason.reasonType}
            className={cx(
              styles.removeReasonOption,
              selected?.reasonType === reason.reasonType && styles.selected,
            )}
          >
            <input
              type="radio"
              name="remove-customer-reason"
              value={reason.reasonType}
              checked={selected?.reasonType === reason.reasonType}
              onChange={() => onChange(reason)}
            />
            <span>{reason.reasonName}</span>
          </label>
        ))}
      </div>
      {selected?.reasonType === "other" && (
        <label className={styles.customReasonField}>
          <span>请输入不联系这位客户的原因</span>
          <textarea
            value={customReason}
            maxLength={100}
            rows={3}
            autoFocus
            required
            aria-label="请输入不联系这位客户的原因"
            placeholder="请输入具体原因（必填，最多 100 字）"
            onChange={(event) => onCustomReasonChange(event.target.value)}
          />
          <small>{customReason.length}/100</small>
        </label>
      )}
    </div>
  );
}
