
/** 报告模块选项 */
export interface ReportModuleOption {
  /** 模块唯一标识：锚点 id（= data-section） */
  key: string;
  /** 展示文案：嵌套分组含「分组 / 叶子」路径 */
  label: string;
  /** 所属分组名（无分组为 null） */
  group: string | null;
  /**
   * 模块对应的 HTML 片段（保存意见时作为 originalText 提交）。
   * 取模块章节内 .js-view-edit 元素的可编辑内容；找不到时逐级回退
   * （.js-view-edit outerHTML → 章节元素 outerHTML → 空字符串）。
   */
  originalText: string;
}

/** 「整个报告」默认选项的 key */
export const WHOLE_REPORT_KEY = "";

/**
 * 根据模块 id（锚点 id = data-section = data-target-id）定位模块章节元素。
 * 依次尝试：id 匹配 → data-target-id 匹配 → data-section 匹配。
 */
function findSectionById(doc: Document, key: string): Element | null {
  if (!key) return null;
  const byTargetId = doc.querySelector(`[data-target-id="${CSS.escape(key)}"]`);
  if (byTargetId) return byTargetId;
  const byId = doc.getElementById(key);
  if (byId) return byId;
  return doc.querySelector(`[data-section="${CSS.escape(key)}"]`);
}

function resolveModuleContentHtml(doc: Document, key: string): string {
  const section = findSectionById(doc, key);
  if (!section) return "";
  const editable = section.querySelector(".js-view-edit");
  if (editable) {
    const inner = editable.innerHTML?.trim() ?? "";
    if (inner) return inner;
    return editable.outerHTML ?? "";
  }
  return section.outerHTML ?? "";
}

/** 解析报告导航菜单为模块选项列表；解析失败或不存在时返回空数组 */
export function parseReportModules(html: string | null): ReportModuleOption[] {
  if (!html) return [];
  let doc: Document;
  try {
    doc = new DOMParser().parseFromString(html, "text/html");
  } catch {
    return [];
  }

  const seen = new Set<string>();
  const options: ReportModuleOption[] = [];

  // 取所有真实滚动目标叶子：nav-link 且带 data-section 且 href 指向锚点
  const leaves = Array.from(
    doc.querySelectorAll('a.nav-link[data-section][href^="#"]'),
  );

  leaves.forEach((a) => {
    const href = a.getAttribute("href");
    const ds = a.getAttribute("data-section");
    if (!href) return;
    const key = href.slice(1);
    if (!key) return;
    // 分组头不应作为叶子（href 不以 # 开头已被排除，此处防御性跳过 dir- 头）
    if (ds && ds.startsWith("dir-")) return;
    // 「合规提示」模块无对应后端模块记录（旧版显式排除 EXCLUDED_TARGET_ID="risk-warning"）
    if (key === "risk-warning") return;
    if (seen.has(key)) return;
    seen.add(key);

    const leafLabel = (a.textContent || "").replace(/\s+/g, " ").trim() || key;

    // 向上查找所属分组头（has-submenu），取分组名
    let group: string | null = null;
    let parent = a.parentElement;
    while (parent) {
      if (parent.classList && parent.classList.contains("has-submenu")) {
        const head = parent.querySelector(":scope > a.nav-link[data-section]");
        if (head) {
          group =
            (head.textContent || "").replace(/\s+/g, " ").trim() || group;
        }
        break;
      }
      parent = parent.parentElement;
    }

    // 解析选项 key 为模块章节的 data-target-id（后端存储值）；无 data-target-id 时回退锚点 href hash
    const section = findSectionById(doc, key);
    const targetId = section?.getAttribute("data-target-id") || null;

    options.push({
      key: targetId || key,
      label: group ? `${group} / ${leafLabel}` : leafLabel,
      group,
      originalText: resolveModuleContentHtml(doc, key),
    });
  });

  return options;
}