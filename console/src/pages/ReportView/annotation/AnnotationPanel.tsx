/**
 * 报告意见面板组件
 */
import React, { useMemo, useState } from "react";
import { Button, Input, Select, Tooltip } from "antd";
import {
	EditOutlined,
	ReloadOutlined,
	CheckOutlined,
	CloseOutlined,
	DeleteOutlined,
	PlusOutlined,
} from "@ant-design/icons";
import type { AnnotationItem } from "./useReportAnnotation";
import type { ReportModuleOption } from "./reportModules";
import { WHOLE_REPORT_KEY } from "./reportModules";
import styles from "./annotation.module.less";

/** 工具栏属性 */
interface AnnotationToolbarProps {
	/** 是否处于意见模式 */
	annotationMode: boolean;
	/** 保存中 */
	saving: boolean;
	/** 点击「意见 / 预览」切换模式 */
	onToggleMode: () => void;
	/** 点击「刷新」 */
	onRefresh: () => void;
	/** 点击「保存」 */
	onSave: () => void;
}

/** 意见工具栏 */
export function AnnotationToolbar({
	annotationMode,
	saving,
	onToggleMode,
	onRefresh,
	onSave,
}: AnnotationToolbarProps) {
	return (
		<div className={styles.annotationToolbar}>
			<div className={styles.annotationToolbarTipContent}>
				{annotationMode ? (
					<span className={styles.annotationToolbarTip}>
						当前为专家教导模式，请针对整个报告或具体模块补充信息，支持重新生成报告或回到查看模式
					</span>
				) : (
					<span className={styles.annotationToolbarTip}>
						当前为报告查看模式，如果对报告内容有任何修改意见，可以
						<span className={styles.optText} onClick={onToggleMode}>
							<EditOutlined />
							补充信息
						</span>
						，专家在线为您修订
					</span>
				)}
			</div>
			<div className={styles.annotationToolbarOpt}>
				{annotationMode && (
					<>
						<Button
							size="small"
							onClick={onToggleMode}
							type="primary"
							ghost
							disabled={saving}
						>
							回到查看模式
						</Button>
						<Button
							size="small"
							onClick={onSave}
							type="primary"
							ghost
							loading={saving}
							disabled={saving}
						>
							重新生成报告
						</Button>
					</>
				)}
				<Tooltip title="刷新报告">
					<Button
						size="small"
						icon={<ReloadOutlined />}
						onClick={onRefresh}
						type="primary"
						ghost
						disabled={saving}
					/>
				</Tooltip>
			</div>
		</div>
	);
}

/** 意见列表属性 */
interface AnnotationListProps {
	/** 意见列表 */
	annotations: AnnotationItem[];
	/** 报告导航菜单模块选项 */
	moduleOptions: ReportModuleOption[];
	/** 修改卡片模块 */
	onModuleChange: (annotationId: string, moduleKey: string) => void;
	/** 点击「添加补充信息」 */
	onAddAnnotation: () => void;
	/** 确认意见（编辑态 → 预览态） */
	onConfirm: (annotationId: string, comment: string) => void;
	/** 取消意见（新增卡片 = 删除） */
	onCancel: (annotationId: string) => void;
	/** 删除意见 */
	onRemove: (annotationId: string) => void;
	/** 编辑意见（预览态 → 编辑态） */
	onEdit: (annotationId: string) => void;
}

/** 单个意见卡片属性 */
interface AnnotationCardProps {
	/** 意见条目 */
	item: AnnotationItem;
	/** 卡片序号 */
	index: number;
	/** 模块选择器选项（所有卡片共享同一份引用） */
	selectOptions: { value: string; label: string }[];
	/** 修改卡片模块 */
	onModuleChange: (annotationId: string, moduleKey: string) => void;
	/** 确认意见（编辑态 → 预览态） */
	onConfirm: (annotationId: string, comment: string) => void;
	/** 取消意见（新增卡片 = 删除） */
	onCancel: (annotationId: string) => void;
	/** 删除意见 */
	onRemove: (annotationId: string) => void;
	/** 编辑意见（预览态 → 编辑态） */
	onEdit: (annotationId: string) => void;
}

/** 单个意见卡片 */
const AnnotationCard = React.memo(function AnnotationCard({
	item,
	index,
	selectOptions,
	onModuleChange,
	onConfirm,
	onCancel,
	onRemove,
	onEdit,
}: AnnotationCardProps) {
	const [draft, setDraft] = useState(item.comment);

	// 编辑态内容变化同步草稿
	React.useEffect(() => {
		setDraft(item.comment);
	}, [item.comment, item.status]);

	return (
		<div
			data-annotation-card
			className={`${styles.annotationCard} ${item.status === "editing" ? styles.annotationCardEditing : ""
				}`}
		>
			<div className={styles.annotationCardHeader}>
				<span className={styles.annotationCardIndex}>
					补充信息 {index + 1}
				</span>
				<Select
					className={styles.annotationCardSelect}
					size="small"
					value={item.moduleKey}
					options={selectOptions}
					onChange={(value) => onModuleChange(item.annotationId, value)}
				/>
			</div>
			{item.status === "editing" ? (
				<div className={styles.annotationCardEditor}>
					<Input.TextArea
						value={draft}
						onChange={(e) => setDraft(e.target.value)}
						placeholder="请输入补充信息内容"
						autoSize={{ minRows: 5 }}
						maxLength={500}
					/>
					<div className={styles.annotationCardActions}>
						<a
							className={styles.annotationActionCancel}
							onClick={(e) => {
								e.stopPropagation();
								onCancel(item.annotationId);
							}}
						>
							<CloseOutlined /> 取消
						</a>
						<a
							className={styles.annotationActionConfirm}
							onClick={(e) => {
								e.stopPropagation();
								onConfirm(item.annotationId, draft);
							}}
						>
							<CheckOutlined /> 确定
						</a>
					</div>
				</div>
			) : (
				<div className={styles.annotationCardPreview}>
					<div className={styles.annotationCardComment}>{item.comment}</div>
					<div className={styles.annotationCardActions}>
						<a
							className={styles.annotationActionDelete}
							onClick={(e) => {
								e.stopPropagation();
								onRemove(item.annotationId);
							}}
						>
							<DeleteOutlined /> 删除
						</a>
						<a
							className={styles.annotationActionEdit}
							onClick={(e) => {
								e.stopPropagation();
								onEdit(item.annotationId);
							}}
						>
							<EditOutlined /> 编辑
						</a>
					</div>
				</div>
			)}
		</div>
	);
});

/**
 * 意见列表（意见模式右侧面板）
 */
export function AnnotationList(props: AnnotationListProps) {
	const {
		annotations,
		moduleOptions,
		onAddAnnotation,
		onModuleChange,
		onConfirm,
		onCancel,
		onRemove,
		onEdit,
	} = props;

	// 模块选择器选项（所有卡片共享同一份引用，避免每个卡片各自重建）：「整个报告」始终作为第一个默认项
	const globalSelectOptions = useMemo(
		() => [
			{ value: WHOLE_REPORT_KEY, label: "整个报告" },
			...moduleOptions.map((o) => ({ value: o.key, label: o.label })),
		],
		[moduleOptions],
	);

	return (
		<div className={styles.annotationList}>
			<div className={styles.annotationListHeader}>
				<span className={styles.annotationListTitle}>
					补充信息列表（{annotations.length}）
				</span>
				<span className={styles.annotationListTip}>
					选择整个报告或具体模块后填写补充信息
				</span>
			</div>
			<div className={styles.annotationListBody}>
				{annotations.length === 0 ? (
					<div className={styles.annotationListEmpty}>
						暂无补充信息
						<br />
						<br />
						<span className={styles.annotationListEmptyTip}>
							点击下方「添加补充信息」按钮新增
						</span>
					</div>
				) : (
					annotations.map((item, index) => (
						<AnnotationCard
							key={item.annotationId}
							item={item}
							index={index}
							selectOptions={globalSelectOptions}
							onModuleChange={onModuleChange}
							onConfirm={onConfirm}
							onCancel={onCancel}
							onRemove={onRemove}
							onEdit={onEdit}
						/>
					))
				)}
			</div>
			<div className={styles.annotationListFooter}>
				<Button
					block
					icon={<PlusOutlined />}
					onClick={onAddAnnotation}
					disabled={false}
				>
					添加补充信息
				</Button>
			</div>
		</div>
	);
}
