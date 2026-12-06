/**
 * 报告补充信息功能 Hook
 */
import { useCallback, useState } from "react";
import { message } from "antd";
import {
  reportAnnotationApi,
  type ModuleNote,
} from "@/api/modules/reportAnnotation";
import {
  WHOLE_REPORT_KEY,
  type ReportModuleOption,
} from "./reportModules";

/** 补充信息卡片条目 */
export interface AnnotationItem {
  /** 条目唯一标识 */
  annotationId: string;
  /** 所选模块 key：'' 表示整个报告，否则为模块锚点 id（= data-section） */
  moduleKey: string;
  /** 补充信息文字内容 */
  comment: string;
  /** 创建时间戳 */
  createdAt: number;
  /** 卡片状态：编辑中 / 预览 */
  status: "editing" | "preview";
  /** 是否为本次新增（取消即删除） */
  isNew: boolean;
}

/** 生成一张默认补充信息卡片：默认选择「整个报告」，处于编辑态 */
function createDefaultAnnotation(): AnnotationItem {
  return {
    annotationId: `ann_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`,
    moduleKey: WHOLE_REPORT_KEY,
    comment: "",
    createdAt: Date.now(),
    status: "editing",
    isNew: true,
  };
}

/**
 * 报告补充信息 Hook
 *
 * @param options.enabled 补充信息功能是否可用
 * @param options.resultId 当前报告 resultId（保存时透传后端）
 * @param options.custUid 客户 UID（保存时透传后端）
 * @param options.userId 用户 ID（保存时透传后端）
 * @param options.bbkOrgId 机构 ID（保存时透传后端）
 * @param options.moduleOptions 报告导航菜单解析出的模块选项
 */
export function useReportAnnotation(options: {
  enabled: boolean;
  resultId: string | null;
  custUid: string;
  userId: string;
  bbkOrgId: string;
  moduleOptions: ReportModuleOption[];
}) {
  const { enabled, resultId, custUid, userId, bbkOrgId, moduleOptions } =
    options;

  /** 是否处于专家教导模式 */
  const [annotationMode, setAnnotationMode] = useState(false);
  /** 补充信息卡片列表 */
  const [annotations, setAnnotations] = useState<AnnotationItem[]>([]);
  /** 保存中 */
  const [saving, setSaving] = useState(false);

  /** 切换专家教导模式：进入时若无卡片则默认初始化一张「整个报告」卡片 */
  const toggleAnnotationMode = useCallback(() => {
    if (!enabled) return;
    setAnnotationMode((prev) => {
      const next = !prev;
      if (next) {
        setAnnotations((cur) =>
          cur.length === 0 ? [createDefaultAnnotation()] : cur,
        );
      }
      return next;
    });
  }, [enabled]);

  /** 新增一张补充信息卡片（默认整个报告、编辑态） */
  const addAnnotation = useCallback(() => {
    setAnnotations((prev) => [...prev, createDefaultAnnotation()]);
  }, []);

  /** 修改卡片所选模块 */
  const updateAnnotationModule = useCallback(
    (annotationId: string, moduleKey: string) => {
      setAnnotations((prev) =>
        prev.map((item) =>
          item.annotationId === annotationId
            ? { ...item, moduleKey }
            : item,
        ),
      );
    },
    [],
  );

  /** 删除补充信息卡片 */
  const removeAnnotation = useCallback((annotationId: string) => {
    setAnnotations((prev) =>
      prev.filter((i) => i.annotationId !== annotationId),
    );
  }, []);

  /** 确认补充信息（编辑态 → 预览态） */
  const confirmAnnotation = useCallback(
    (annotationId: string, comment: string) => {
      setAnnotations((prev) =>
        prev.map((item) =>
          item.annotationId === annotationId
            ? { ...item, comment, status: "preview", isNew: false }
            : item,
        ),
      );
    },
    [],
  );

  /** 取消补充信息：新增卡片实为删除，已有卡片回退到预览态 */
  const cancelAnnotation = useCallback((annotationId: string) => {
    setAnnotations((prev) =>
      prev.some((i) => i.annotationId === annotationId && i.isNew)
        ? prev.filter((i) => i.annotationId !== annotationId)
        : prev.map((item) =>
          item.annotationId === annotationId
            ? { ...item, status: "preview" }
            : item,
        ),
    );
  }, []);

  /** 编辑补充信息（预览态 → 编辑态） */
  const editAnnotation = useCallback((annotationId: string) => {
    setAnnotations((prev) =>
      prev.map((item) =>
        item.annotationId === annotationId
          ? { ...item, status: "editing" }
          : item,
      ),
    );
  }, []);

  /**
   * 保存补充信息：调用 /api/report/note/rework。
   *  - fullTextNote：选择「整个报告」的卡片补充信息（多条以换行聚合）；
   *  - moduleNoteList：选择具体模块的卡片按模块 id 聚合，
   *    每条 originalText 取该模块的 HTML 片段（由服务器解析模块原始内容），
   *    noteInfo 为补充信息内容。
   */
  const saveAnnotations = useCallback(async (): Promise<boolean> => {
    // 模块 id -> 模块 HTML 片段：取到缓存于模块选项中的 originalText，缺失时回退空串
    const originalTextOf = (moduleKey: string): string =>
      moduleOptions.find((o) => o.key === moduleKey)?.originalText ?? "";
    // 过滤掉仍在编辑态且无内容的卡片
    const valid = annotations.filter(
      (i) => i.status === "preview" || i.comment.trim().length > 0,
    );
    const moduleMap = new Map<string, ModuleNote>();
    const wholeNotes: string[] = [];
    valid.forEach((i) => {
      const note = i.comment.trim();
      if (!note) return; // 空内容的卡片不提交
      if (i.moduleKey === WHOLE_REPORT_KEY) {
        wholeNotes.push(note);
        return;
      }
      let moduleNote = moduleMap.get(i.moduleKey);
      if (!moduleNote) {
        moduleNote = { agentId: i.moduleKey, noteList: [] };
        moduleMap.set(i.moduleKey, moduleNote);
      }
      moduleNote.noteList.push({
        // 模块原始内容（HTML 片段）
        originalText: originalTextOf(i.moduleKey),
        noteInfo: note,
      });
    });
    const fullTextNote = wholeNotes.join("\n");
    if (moduleMap.size === 0 && !fullTextNote.trim()) {
      message.warning("暂无有效的补充信息");
      return false;
    }
    setSaving(true);
    try {
      await reportAnnotationApi.saveReportNote({
        resultId,
        custUid,
        userId,
        bbkOrgId,
        fullTextNote,
        moduleNoteList: Array.from(moduleMap.values()),
      });
      message.success("新报告内容生成中，请稍后刷新报告查看");
      return true;
    } catch (err) {
      console.error("重新生成报告失败:", err);
      message.error("重新生成报告失败，请稍后重试");
      return false;
    } finally {
      setSaving(false);
    }
  }, [annotations, moduleOptions, resultId, custUid, userId, bbkOrgId]);

  /** 重置补充信息功能全部状态为初始态：退出专家教导模式并清空卡片列表 */
  const resetAnnotations = useCallback(() => {
    setAnnotationMode(false);
    setAnnotations([]);
  }, []);
  const clearAnnotations = useCallback(() => {
    setAnnotations([]);
  }, []);

  return {
    annotationMode,
    annotations,
    saving,
    toggleAnnotationMode,
    addAnnotation,
    updateAnnotationModule,
    confirmAnnotation,
    cancelAnnotation,
    removeAnnotation,
    editAnnotation,
    saveAnnotations,
    resetAnnotations,
    clearAnnotations,
  };
}
