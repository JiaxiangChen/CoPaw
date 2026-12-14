/**
 * ！！！！注意：此页面需要单独评估
 * ！！！！！！！
 */
import { parseCron, serializeCron } from "@/utils/parseCron";
import { request } from "../../api/request";
import { buildAuthHeaders } from "../../api/authHeaders";
import { getWPlusCookie } from "../../utils/cookie-utils";
import { getIframeContext } from "../../stores/iframeStore";
import { DEFAULT_BBK_ID, DEFAULT_SOURCE_ID } from "../../constants/identity";
import { getUserId } from "../../utils/identity";
import { useAgentStore } from "../../stores/agentStore";
import { resolveRole, type WealthRole } from "./permissions";
import { getWorkbenchContext, isOperationsMode } from "./operations";
import { throwIfRequestAborted } from "./abortSignal";
// import { Base64 } from "js-base64";
import { SCENE_CATEGORIES } from "./mock/data";
import { DEFAULT_SCHEDULE, WORKDAYS } from "./utils";
import { defaultMonitoring } from "./monitoring";
import type {
  Account,
  Customer,
  CustomerSkillResult,
  DistributeTarget,
  Draft,
  Plan,
  PlanItem,
  Scene,
  SkillStat,
} from "./types";

/** 模拟网络延迟（毫秒），让离线 mock 的异步行为贴近真实接口 */
const MOCK_LATENCY_MS = 60;

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

// ---------------------------------------------------------------------------
// Java 规划接口契约（wealth_plans_api.md），视图模型保持不变
// ---------------------------------------------------------------------------

interface PlanSceneView {
  sceneId: string;
  sceneName: string;
  category: string;
  categoryLabel: string;
  itemId?: string | null;
  direction?: string | null;
  custNum?: number | null;
  unShow?: 0 | 1 | null;
  schedule?: 1 | 2 | null;
  monitorTimeCron?: string | null;
  finishRate?: number | null;
  cycle?: string | null;
  startDate?: string | null;
  endDate?: string | null;
  cronExpr: string;
  cronExample?: string | null;
  mcpRelations: string[];
}

interface PlanTargetView {
  sapId: string;
  name?: string | null;
  bbkId?: string | null;
  bbkOrgId?: string | null;
}

interface PlanView {
  id: string;
  name: string;
  description?: string | null;
  sourceLabel?: string | null;
  createdUserName?: string | null;
  createdUserId?: string | null;
  periodStart?: string | null;
  periodEnd?: string | null;
  publishStatus: string;
  boardStatus: string;
  editable: boolean;
  scenes: PlanSceneView[];
  targets: PlanTargetView[];
}

interface PlanListResponse {
  items: PlanView[];
}

interface PlanCreateResponse {
  id: string;
  publishStatus: string;
}

interface SceneSkillItem {
  skillId: string;
  itemId?: string | null;
  senceName: string;
  category: string;
  senceDesc?: string | null;
  cronExample?: string | null;
  mcpRelationList: string[];
  skillBbkLabel?: string | null;
  bbkId?: string | null;
}

interface SceneSkillListResponse {
  code: string | number;
  data?: SceneSkillItem[];
}

// ---------------------------------------------------------------------------
// 视图 → 展示模型映射
// ---------------------------------------------------------------------------

/** 大类英文 code → 场景图标（原型图标集） */
const CATEGORY_ICON: Record<string, string> = {
  insurance: "shield",
  loan: "bank",
  deposit: "safe",
  finance: "chart",
  fund: "pie",
  payroll: "money",
};

const CATEGORY_LABEL: Record<string, string> = Object.fromEntries(
  SCENE_CATEGORIES.map((c) => [c.code, c.label]),
);

function mapScene(item: SceneSkillItem): Scene {
  return {
    id: item.skillId,
    itemId: item.itemId,
    name: item.senceName,
    category: CATEGORY_LABEL[item.category] ?? item.category,
    categoryCode: item.category,
    icon: CATEGORY_ICON[item.category] ?? "layer",
    desc: item.senceDesc ?? "",
    source: item.skillBbkLabel ?? "",
    cronExample: item.cronExample,
    mcpRelations: item.mcpRelationList ?? [],
  };
}

function mapSceneItem(scene: PlanSceneView): PlanItem {
  const monitorCron = scene.monitorTimeCron?.trim();
  const monitorSchedule = monitorCron ? parseCron(monitorCron) : undefined;
  const defaultMonitorSchedule = defaultMonitoring().schedule;
  const schedule = parseCron(scene.cronExpr);
  return {
    id: scene.sceneId,
    sceneName: scene.sceneName,
    categoryLabel: scene.categoryLabel,
    categoryCode: scene.category,
    itemId: scene.itemId,
    cronExample: scene.cronExample,
    mcpRelations: scene.mcpRelations ?? [],
    direction: scene.direction ?? "",
    custNum: scene.custNum ?? undefined,
    showInWorkbench: scene.unShow !== 1,
    cycle: scene.cycle ?? "自定义",
    start: scene.startDate ?? undefined,
    end: scene.endDate ?? undefined,
    schedule:
      schedule.type === "weekly" &&
      schedule.daysOfWeek?.length === WORKDAYS.length &&
      WORKDAYS.every((day) => schedule.daysOfWeek?.includes(day))
        ? { ...schedule, type: "weekdays" }
        : schedule,
    ...(scene.schedule != null ||
    scene.monitorTimeCron != null ||
    scene.finishRate != null
      ? {
          monitoring: {
            cycle:
              scene.schedule === 2
                ? ("within7days" as const)
                : ("today" as const),
            schedule: {
              type:
                monitorSchedule?.type === "weekly"
                  ? ("weekly" as const)
                  : ("daily" as const),
              hour: monitorSchedule?.hour ?? defaultMonitorSchedule.hour,
              minute: monitorSchedule?.minute ?? defaultMonitorSchedule.minute,
              daysOfWeek:
                monitorSchedule?.daysOfWeek ??
                defaultMonitorSchedule.daysOfWeek,
            },
            expectedCompletionRate: scene.finishRate ?? 60,
          },
        }
      : {}),
  };
}

function mapPlan(view: PlanView): Plan {
  const items = view.scenes.map(mapSceneItem);
  const cycles = [...new Set(items.map((x) => x.cycle))];
  return {
    id: view.id,
    name: view.name,
    desc: view.description ?? items[0]?.direction ?? "",
    source: view.sourceLabel ?? "我的关注",
    createdUserName: view.createdUserName?.trim() || undefined,
    createdUserId: view.createdUserId?.trim() || undefined,
    customers: 0,
    tasks: 0,
    rate: 0,
    status: view.boardStatus,
    publishStatus: view.publishStatus,
    editable: isOperationsMode() ? view.editable === true : view.editable,
    period: cycles.length === 1 ? cycles[0] : "自定义",
    start: view.periodStart ?? "",
    end: view.periodEnd ?? "",
    items,
    targetSapIds: view.targets.map((t) => t.sapId),
    targets: view.targets.map((t) => ({
      sapId: t.sapId,
      name: t.name || t.sapId,
      orgName: "",
      ...(t.bbkId != null ? { bbkId: t.bbkId } : {}),
      ...(t.bbkOrgId != null ? { bbkOrgId: t.bbkOrgId } : {}),
    })),
  };
}

// ---------------------------------------------------------------------------
// 场景查询：统一 request 调用 skill-config/list
// ---------------------------------------------------------------------------

export async function fetchSceneSkills(
  category: string,
  signal?: AbortSignal,
): Promise<SceneSkillItem[]> {
  const controller = new AbortController();
  const abort = () => controller.abort();
  if (signal?.aborted) abort();
  signal?.addEventListener("abort", abort, { once: true });
  const timeout = setTimeout(() => controller.abort(), 60000);
  try {
    const context = getWorkbenchContext();
    const payload = await request<SceneSkillListResponse>(
      "/agent/workspace/skill-config/list",
      {
        method: "POST",
        body: JSON.stringify({
          bbkId: context.bbk || DEFAULT_BBK_ID,
          category,
        }),
        signal: controller.signal,
      },
    );
    if (String(payload.code) !== "200") {
      throw new Error(`场景接口返回失败：${payload.code}`);
    }
    return (payload.data ?? []).filter((item) => Boolean(item?.skillId));
  } finally {
    clearTimeout(timeout);
    signal?.removeEventListener("abort", abort);
  }
}

/**
 * 按产品大类查询经营场景；categoryCode 传空串表示查询全部大类。
 * 接口不可达时返回空列表，由页面展示空态，不做假数据兜底。
 */
export async function fetchScenesByCategory(
  categoryCode: string,
): Promise<Scene[]> {
  try {
    const items = await fetchSceneSkills(categoryCode);
    return items.map(mapScene);
  } catch (error) {
    console.warn("[Wealth] 场景接口不可用，返回空列表", error);
    return [];
  }
}

/**
 * 看板「可用能力」统计：全部大类的场景技能总数。
 * 与 fetchScenesByCategory 不同，接口不可达时返回 null，
 * 由页面保持 "--" 占位，避免把查询失败误显为 0。
 */
export async function fetchAvailableSceneCount(): Promise<number | null> {
  try {
    const items = await fetchSceneSkills("");
    return items.length;
  } catch (error) {
    console.warn("[Wealth] 可用场景总数查询失败", error);
    return null;
  }
}

// ---------------------------------------------------------------------------
// 规划统计：统一 request 调用 skill-stats
// ---------------------------------------------------------------------------

interface SkillStatItemView {
  planId: string;
  targetCustomerCount: number;
  targetTaskCount: number;
}

interface SkillStatsResponse {
  code: number | string;
  data?: { items?: SkillStatItemView[] };
}

/**
 * 按规划 ID 批量查询，返回以 planId 为键的结果表。
 * 请求失败返回 null，由看板保持 "--" 占位。
 */
export async function fetchSkillStats(
  planIds: string[],
  signal?: AbortSignal,
): Promise<Record<string, SkillStat> | null> {
  if (!planIds.length) return {};
  try {
    const payload = await request<SkillStatsResponse>(
      "/agent/workspace/skill-stats",
      {
        method: "POST",
        body: JSON.stringify({ planIds: [...new Set(planIds)] }),
        signal,
      },
    );
    if (String(payload.code) !== "200") {
      throw new Error(`规划统计接口返回失败：${payload.code}`);
    }
    const byKey: Record<string, SkillStat> = {};
    for (const item of payload.data?.items ?? []) {
      byKey[item.planId] = {
        targetCustomerCount: item.targetCustomerCount,
        generatedTaskCount: item.targetTaskCount,
      };
    }
    return byKey;
  } catch (error) {
    console.warn("[Wealth] 规划统计接口不可用", error);
    return null;
  }
}

// ---------------------------------------------------------------------------
// 客户名单查询与移除：统一 request 调用 /agent/workspace/name-list
// ---------------------------------------------------------------------------

export interface RemoveCustomerReason {
  reasonType: string;
  reasonName: string;
}

export interface RemoveCustomerInput extends RemoveCustomerReason {
  custUid: string;
  custName: string;
}

interface RemoveCustomerResponse {
  code: string | number;
  data?: boolean;
}

/** 将客户移出今日任务或待触达名单，失败时上抛由页面统一提示。 */
export async function removeCustomer(
  input: RemoveCustomerInput,
): Promise<boolean> {
  const context = getWorkbenchContext();
  const payload = await request<RemoveCustomerResponse>(
    "/agent/workspace/name-list/remove",
    {
      method: "POST",
      body: JSON.stringify({
        list: [
          {
            sapId: getUserId(),
            sapName: context.userName ?? "",
            bbkId: context.bbk ?? DEFAULT_BBK_ID,
            custUid: input.custUid,
            custName: input.custName,
            reasonType: input.reasonType,
            reasonName: input.reasonName,
          },
        ],
      }),
    },
  );
  if (String(payload.code) !== "200" || payload.data !== true) {
    throw new Error(`客户移除失败，请稍后再试`);
  }
  return true;
}

export interface NameListSkillInput {
  skillId: string;
  custNum?: number;
}

interface NameListField {
  filedName: string;
  filedNameCn: string;
}

interface NameListFieldValue extends NameListField {
  filedValue?: string | number | boolean | null;
}

interface NameListSkillFields {
  skillId: string;
  groupField: string[];
  fields: NameListField[];
}

interface NameListItemView {
  custUid: string;
  custNm: string;
  sapId?: string | null;
  bbkOrgId?: string | null;
  filename?: string | null;
  recomReason?: string | null;
  skillList?: CustomerSkillResult[];
  strongContactTime?: string | null;
  touchMethod?: string | null;
  touched?: number | null;
  traced?: number | null;
  fieldList?: NameListFieldValue[];
}

export interface CustomerCounts {
  targetCusCount: number | null;
  todayTouchCount: number | null;
  sevenDayTouchCount: number | null;
  unTouchedCount: number | null;
}

export interface CustomerListResult {
  customers: Customer[];
  counts: CustomerCounts;
}

function customerCounts(response?: Partial<CustomerCounts>): CustomerCounts {
  return {
    targetCusCount: response?.targetCusCount ?? null,
    todayTouchCount: response?.todayTouchCount ?? null,
    sevenDayTouchCount: response?.sevenDayTouchCount ?? null,
    unTouchedCount: response?.unTouchedCount ?? null,
  };
}

const EMPTY_CUSTOMER_COUNTS: CustomerCounts = {
  targetCusCount: 0,
  todayTouchCount: 0,
  sevenDayTouchCount: 0,
  unTouchedCount: 0,
};

interface NameListResponse extends Partial<CustomerCounts> {
  items: NameListItemView[];
  skillFieldList?: NameListSkillFields[];
  allFields?: NameListField[];
}

interface ExternalNameListResponse {
  code: string | number;
  data?: Partial<CustomerCounts> & {
    list?: NameListItemView[];
    skillFieldList?: NameListSkillFields[];
    allFields?: NameListField[];
  };
}

/**
 * 客户名单直接通过同源 Nginx 查询，使用 fetch 默认的同源凭证策略。
 * 经营视角传当前场景，其余口径传当天任务树全部技能；空范围不查询。
 */
export interface NameListRequestOptions {
  /** 独立客户任务页：来源从 iframe/URL 解析，不传岗位和支行。 */
  standalone?: boolean;
}

export async function fetchNameList(
  skills: NameListSkillInput[],
  sapId?: string,
  touched?: number,
  options: NameListRequestOptions = {},
): Promise<NameListResponse> {
  const skillsById = new Map<string, NameListSkillInput>();
  for (const skill of skills) {
    const skillId = skill.skillId.trim();
    if (!skillId || skillsById.has(skillId)) continue;
    skillsById.set(skillId, {
      skillId,
      ...(skill.custNum !== undefined ? { custNum: skill.custNum } : {}),
    });
  }
  if (!skillsById.size) return { items: [] };
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 60000);
  try {
    const context = getIframeContext();
    const urlParams = new URLSearchParams(window.location.search);
    const pageSource = options.standalone
      ? context.pageSource || urlParams.get("pageSource") || "default"
      : "WP_AGENT_WORKSPACE_TASK_LIST";
    const platformSource = options.standalone
      ? context.platformSource || urlParams.get("platformSource") || "default"
      : "WP";
    const payload = await request<ExternalNameListResponse>(
      "/agent/workspace/name-list",
      {
        method: "POST",
        body: JSON.stringify({
          skillIds: [...skillsById.values()],
          bbkId: context.bbk || DEFAULT_BBK_ID,
          platformSource,
          pageSource,
          ...(touched !== undefined ? { touched } : {}),
          ...(sapId ? { sapId } : {}),
          ...(!options.standalone && context.orgCode
            ? { subBbkId: context.orgCode }
            : {}),
          ...(!options.standalone && context.positionId
            ? { posId: context.positionId }
            : {}),
        }),
        signal: controller.signal,
      },
    );
    if (String(payload.code) !== "200") {
      throw new Error(`客户名单接口返回失败：${payload.code}`);
    }
    const data = payload.data;
    return {
      ...customerCounts(data),
      items: (data?.list ?? []).filter((item) => Boolean(item?.custUid)),
      skillFieldList: data?.skillFieldList ?? [],
      allFields: data?.allFields ?? [],
    };
  } catch (error) {
    console.warn("[Wealth] 客户名单接口不可用，返回空列表", error);
    return { items: [] };
  } finally {
    clearTimeout(timeout);
  }
}

/** 配置负责顺序和名称，客户明细决定实际展示项；不生成无关字段占位。 */
function customerFields(
  item: NameListItemView,
  response: NameListResponse,
  skillId?: string,
): Pick<Customer, "dynamicFields" | "groupFields"> {
  const values = new Map(
    (item.fieldList ?? []).map((field) => [field.filedName, field]),
  );
  const labels = new Map(
    (response.allFields ?? []).map((field) => [
      field.filedName,
      field.filedNameCn,
    ]),
  );
  const skill = response.skillFieldList?.find((s) => s.skillId === skillId);
  const fields = skill?.fields ?? response.allFields ?? [];
  const order = [...new Set(fields.map((field) => field.filedName))];
  // 旧接口没有字段配置时仍可展示客户自己的指标。
  if (!fields.length) order.push(...values.keys());
  const toField = (name: string) => {
    const field = values.get(name);
    return {
      name,
      label:
        labels.get(name) ||
        field?.filedNameCn ||
        fields.find((f) => f.filedName === name)?.filedNameCn ||
        name,
      value:
        field?.filedValue == null || field.filedValue === ""
          ? "未提供"
          : String(field.filedValue),
    };
  };
  return {
    dynamicFields: order.filter((name) => values.has(name)).map(toField),
    groupFields: (skill?.groupField ?? []).map(toField),
  };
}

/** 今日有排程的经营场景（客户名单查询的入参上下文） */
export interface TodayTaskRef extends NameListSkillInput {
  sceneName: string;
  category: string;
  /** 所属规划来源：我的关注 / 行长关注 / 分行关注 */
  source: string;
}

const CUSTOMER_LABEL_BY_PLAN_SOURCE: Record<string, string> = {
  行长关注: "行长指派",
  分行关注: "分行重点",
  我的关注: "我的关注",
};

const MERGED_INSURANCE_SKILL_ID = "insurance-merge-755";
const INSURANCE_NAME_LIST_SKILLS: NameListSkillInput[] = [
  { skillId: "a7a61cbe-6b7e-41b0-852c-62f04345c803-110" },
  { skillId: "63938d77-47c8-485b-ba37-f447b2d8efe6-110" },
  { skillId: "159797b3-ce2f-4a30-81e7-a2fb4e7fbe7f-110" },
  { skillId: "ffa07b99-a3b8-4aba-bbd1-c6a0c2c852e9-110" },
  { skillId: "81adf8cc-8547-4b3d-ab51-c825a4f0e8cd-110" },
  { skillId: "e88b5e08-a51d-40aa-8e02-fae5707ab6c0-110" },
  { skillId: "value-add-skill-110" },
  { skillId: "e80f68e2-fb2f-48ea-9e20-1a93ef0df908-110" },
];

/**
 * 拉取今日任务对应的客户经营清单。
 * 经营视角由调用方传入当前场景；客户视角传入当天任务树全部场景。
 * 两个口径都传技能及可选客户数的对象数组和 sapId，客户视角使用外部聚合名单。
 */
export async function fetchTodayCustomers(
  tasks: TodayTaskRef[],
  sapId: string | undefined,
  view: "business" | "customer",
  options: NameListRequestOptions = {},
): Promise<CustomerListResult> {
  const uniqueTasks = [...new Map(tasks.map((t) => [t.skillId, t])).values()];
  if (view === "customer") {
    return fetchCustomerViewCustomers(uniqueTasks, sapId, {
      ...options,
      touched: TOUCHED_ALL,
      expandMergedInsurance: true,
    });
  }
  const groups = await Promise.all(
    uniqueTasks.map(async (t) => ({
      task: t,
      response: await fetchNameList(
        t.skillId === MERGED_INSURANCE_SKILL_ID
          ? INSURANCE_NAME_LIST_SKILLS
          : [t],
        sapId,
        TOUCHED_ALL,
        options,
      ),
    })),
  );
  const seen = new Set<string>();
  const customers: Customer[] = [];
  for (const { task, response } of groups) {
    for (const item of response.items) {
      const id = `${task.skillId}|${item.custUid}`;
      if (seen.has(id)) {
        continue;
      }
      seen.add(id);
      const reason = item.recomReason ?? "";
      customers.push({
        id,
        custUid: item.custUid,
        skillId: task.skillId,
        skillList: item.skillList,
        name: item.custNm,
        label: "",
        reason,
        category: task.category,
        task: task.sceneName,
        touched: item.touched,
        traced: item.traced,
        done: item.touched === 1,
        channel: item.touchMethod ?? "",
        time: item.strongContactTime ?? "",
        note: "",
        opportunities: reason ? [reason] : [],
        bbkOrgId: item.bbkOrgId ?? undefined,
        link: item.filename ?? undefined,
        ...customerFields(item, response, task.skillId),
      });
    }
  }
  return {
    customers,
    counts: groups.length
      ? customerCounts(groups[0].response)
      : { ...EMPTY_CUSTOMER_COUNTS },
  };
}

/** 触达状态过滤（外部接口 touched 字段）：0 未触达 / 1 已触达 / 2 全部 */
const TOUCHED_PENDING = 0;
const TOUCHED_DONE = 1;
const TOUCHED_ALL = 2;

/** 待触达客户名单：当天技能数组 + sapId + touched=0。 */
export async function fetchPendingCustomers(
  tasks: TodayTaskRef[],
  sapId?: string,
): Promise<CustomerListResult> {
  return fetchCustomerViewCustomers(tasks, sapId, {
    touched: TOUCHED_PENDING,
  });
}

/** 已完成客户名单：当天技能数组 + sapId + touched=1。 */
export async function fetchDoneCustomers(
  tasks: TodayTaskRef[],
  sapId?: string,
): Promise<CustomerListResult> {
  return fetchCustomerViewCustomers(tasks, sapId, {
    touched: TOUCHED_DONE,
    done: true,
  });
}

/**
 * 客户视角名单：按当天技能数组一次查询，映射外部聚合的 data.list。
 * 重点标签列按命中技能所属规划的创建角色展示；不在今日任务树中的
 * 技能无法关联本地规划来源，因此不产生标签。
 */
async function fetchCustomerViewCustomers(
  tasks: TodayTaskRef[],
  sapId?: string,
  opts: NameListRequestOptions & {
    touched?: number;
    done?: boolean;
    expandMergedInsurance?: boolean;
  } = {},
): Promise<CustomerListResult> {
  const sceneBySkill = new Map(tasks.map((t) => [t.skillId, t]));
  const mergedInsurance = opts.expandMergedInsurance
    ? sceneBySkill.get(MERGED_INSURANCE_SKILL_ID)
    : undefined;
  let skills: NameListSkillInput[] = tasks;
  if (mergedInsurance) {
    // 独立场景出现时保留其规划配置；仅通过合并场景命中的技能沿用合并场景的展示信息。
    const insuranceSkills = INSURANCE_NAME_LIST_SKILLS.map((skill) => {
      const scene = sceneBySkill.get(skill.skillId);
      if (scene) return scene;
      sceneBySkill.set(skill.skillId, mergedInsurance);
      return skill;
    });
    skills = tasks.flatMap((task) =>
      task === mergedInsurance ? insuranceSkills : [task],
    );
  }
  const response = await fetchNameList(skills, sapId, opts.touched, opts);
  const customers = response.items.map((item) => {
    const skillList = item.skillList ?? [];
    const skillIds = [...new Set(skillList.map((s) => s.skillId))];
    const skillNames = [
      ...new Set(skillList.map((s) => s.skillName).filter(Boolean)),
    ];
    const scenes = [
      ...new Set(
        skillIds
          .map((sid) => sceneBySkill.get(sid))
          .filter((t): t is TodayTaskRef => Boolean(t)),
      ),
    ];
    const labels = [
      ...new Set(
        scenes
          .map((scene) => CUSTOMER_LABEL_BY_PLAN_SOURCE[scene.source])
          .filter(Boolean),
      ),
    ];
    const reason = item.recomReason ?? "";
    return {
      id: item.custUid,
      custUid: item.custUid,
      skillId: scenes[0]?.skillId ?? skillIds[0] ?? "",
      skillList: item.skillList,
      name: item.custNm,
      label: labels.join("、"),
      skillNames,
      reason,
      category: scenes[0]?.category ?? "",
      task: opts.done
        ? skillNames.join("、")
        : scenes.map((t) => t.sceneName).join("、"),
      touched: item.touched,
      traced: item.traced,
      done: item.touched == null ? opts.done ?? false : item.touched === 1,
      channel: item.touchMethod ?? "",
      time: item.strongContactTime ?? "",
      note: "",
      bbkOrgId: item.bbkOrgId ?? undefined,
      opportunities: reason ? [reason] : [],
      link: item.filename ?? undefined,
      ...customerFields(item, response),
    };
  });
  return {
    customers,
    counts: tasks.length
      ? customerCounts(response)
      : { ...EMPTY_CUSTOMER_COUNTS },
  };
}

// ---------------------------------------------------------------------------
// 电访 / 客户洞察外链（get-sign 签名 + base64 拼接）
// ---------------------------------------------------------------------------

interface GetSignResponse {
  code?: string;
  message?: string;
  data?: string;
  success?: boolean;
}

function isDevEnv(): boolean {
  const href = typeof window !== "undefined" ? window.location.href : "";
  return (
    href.includes(".xxx.") ||
    href.includes("localhost") ||
    href.includes("127.0.0.1")
  );
}

function insightBaseUrl(): string {
  return isDevEnv() ? "https://xxx.st.xxxx.cn/#" : "https://xxx.oa.xxxx.cn/#";
}

function telBaseUrl(): string {
  return isDevEnv() ? "https://xxx.st.xxxx.cn" : "https://xxx.oa.xxxx.cn";
}

/**
 * 调用 /expert/get-sign 获取签名校验串。
 * header 通过自定义头 x-header-cookie 透传登录态 cookie（取 buildAuthHeaders 的
 * x-header-cookie），入参为 bbkOrgId 与 custUid；出参 data 字段即为 signature。
 *
 * 注意：不能直接设置标准 Cookie 头——Cookie 属于浏览器禁止 JS 修改的
 * forbidden header name，跨域请求中会被剥离。项目后端惯例是从
 * `Cookie` 或 `x-header-cookie` 中读取，故这里用自定义头透传。
 */
export async function fetchSchemeSignature(
  custUid: string,
  bbkOrgId: string,
): Promise<string> {
  const auth = buildAuthHeaders();
  const resp = await fetch(`/expert/get-sign`, {
    method: "POST",
    credentials: "include",
    headers: {
      "Content-Type": "application/json",
      Authorization: getWPlusCookie("token") ?? "",
      "x-header-cookie": auth["x-header-cookie"] ?? "",
      Cookie: auth["x-header-cookie"] ?? "",
    },
    body: JSON.stringify({ bbkOrgId, custUid }),
  });
  if (!resp.ok) {
    throw new Error(`get-sign 接口请求失败：HTTP ${resp.status}`);
  }
  const json = (await resp.json()) as GetSignResponse;
  if (!json.success) {
    throw new Error(json.message || "get-sign 接口返回失败");
  }
  return json.data || "";
}

/**
 * 构建电访外链：`{tel域名}?custUid=..&bbkOrgId=..&signature=../wpcontactpanelv2/`
 * query 值经 URL 编码，结构便于对端按 custUid/bbkOrgId 解析。
 */
export function buildTelUrl(
  custUid: string,
  bbkOrgId: string,
  signature: string,
): string {
  const params = new URLSearchParams({ custUid, bbkOrgId, signature });
  return `${telBaseUrl()}?${params.toString()}#/wpcontactpanelv2`;
}

/**
 * 构建客户洞察外链：query 串（key/value 均 URL 编码）整体 base64 后拼接到 `/homepage/`。
 * base64 采用标准 Base64，与对端 atob 解码/示例格式一致。
 */
export function buildInsightUrl(
  custUid: string,
  bbkOrgId: string,
  signature: string,
): string {
  const parts = [
    encodeURIComponent("custUid") + "=" + encodeURIComponent(custUid),
    encodeURIComponent("bbkOrgId") + "=" + encodeURIComponent(bbkOrgId),
    encodeURIComponent("signature") + "=" + encodeURIComponent(signature),
  ];
  const queryString = parts.join("&");
  // const base64Str = Base64.encode(queryString);
  return `${insightBaseUrl()}/homepage/${queryString}`;
}

// ---------------------------------------------------------------------------
// 规划接口：/zt/wealth/plans
// ---------------------------------------------------------------------------

// 统一 request 负责拼接 API base 和 /api 前缀。
const PLAN_PATH = "/zt/wealth/plans";

interface PlanResult<T> {
  code: string | number;
  message?: string;
  detail?: string;
  data: T;
}

function planViewer(role?: WealthRole): {
  sapId: string;
  role: string;
  bbkId: string;
} {
  const context = getWorkbenchContext();
  return {
    sapId: getUserId(),
    role: role ?? resolveRole(context.positionId),
    bbkId: context.bbk || DEFAULT_BBK_ID,
  };
}

async function requestPlan<T>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  throwIfRequestAborted(options.signal);
  const payload = await request<PlanResult<T>>(path, options);
  throwIfRequestAborted(options.signal);
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
    throw Object.assign(new Error("规划接口响应格式错误"), {
      status: 200,
    });
  }
  if (String(payload.code) !== "200") {
    throw Object.assign(
      new Error(
        payload.message || payload.detail || `规划请求失败：${payload.code}`,
      ),
      {
        status: Number(payload.code),
        data: payload,
      },
    );
  }
  if (payload.data == null) throw new Error("规划接口未返回业务数据");
  return payload.data;
}

interface PlanScenePayload {
  sceneId: string;
  sceneName: string;
  category: string;
  itemId?: string | null;
  direction?: string;
  custNum?: number;
  unShow: 0 | 1;
  cycle?: string;
  startDate?: string;
  endDate?: string;
  cronExpr: string;
  schedule?: 1 | 2;
  monitorTimeCron?: string;
  finishRate?: number;
  cronExample?: string | null;
  mcpRelations: string[];
}

interface PlanUpsertPayload {
  sapId: string;
  role: string;
  bbkId: string;
  bbkOrgId: string;
  creatorName: string;
  sourceId: string;
  agentId: string;
  name: string;
  description?: string;
  sourceLabel?: string;
  scenes: PlanScenePayload[];
  targets: { sapId: string; name?: string; bbkId: string; bbkOrgId: string }[];
}

function buildScenePayload(
  item: PlanItem,
  canMonitor: boolean,
): PlanScenePayload {
  const monitoring = canMonitor
    ? item.monitoring ?? defaultMonitoring()
    : undefined;
  const { type, ...schedule } = { ...DEFAULT_SCHEDULE, ...item.schedule };
  const cronExpr = serializeCron(
    type === "weekdays"
      ? { ...schedule, type: "weekly", daysOfWeek: WORKDAYS }
      : { ...schedule, type },
  );
  return {
    sceneId: item.id,
    sceneName: item.sceneName,
    category: item.categoryCode,
    itemId: item.itemId ?? null,
    cronExample: item.cronExample ?? null,
    direction: item.direction,
    ...(item.custNum !== undefined ? { custNum: item.custNum } : {}),
    unShow: item.showInWorkbench === false ? 1 : 0,
    cycle: item.cycle,
    startDate: item.start,
    endDate: item.end,
    cronExpr,
    ...(monitoring
      ? {
          schedule:
            monitoring.cycle === "within7days" ? (2 as const) : (1 as const),
          monitorTimeCron: serializeCron(monitoring.schedule),
          finishRate: monitoring.expectedCompletionRate,
        }
      : {}),
    mcpRelations: item.mcpRelations,
  };
}

async function fetchPlans(
  signal?: AbortSignal,
  role?: WealthRole,
): Promise<Plan[]> {
  const query = new URLSearchParams(planViewer(role));
  const resp = await requestPlan<PlanListResponse>(
    `${PLAN_PATH}?${query}`,
    signal ? { signal } : undefined,
  );
  return resp.items.map(mapPlan);
}

/** 轮询场景的接口告警只打一次，恢复后重置 */
let planListErrorWarned = false;

/** 默认容错读取返回空；严格刷新上抛错误，由调用方保留已有规划并提示。 */
export async function fetchPlanList(
  throwOnError = false,
  signal?: AbortSignal,
  role?: WealthRole,
): Promise<Plan[]> {
  try {
    const plans = await fetchPlans(signal, role);
    planListErrorWarned = false;
    return plans;
  } catch (error) {
    if (!planListErrorWarned) {
      console.warn("[Wealth] 规划接口不可用", error);
      planListErrorWarned = true;
    }
    if (throwOnError) throw error;
    return [];
  }
}

// ---------------------------------------------------------------------------
// 内存实现（会话级草稿，刷新即复原；规划、场景与客户名单已全程走真实接口）
// ---------------------------------------------------------------------------

interface DraftEntry {
  draft: Draft;
  at: string;
}

interface WealthDb {
  /** 按账户隔离的会话级草稿 */
  drafts: Record<string, DraftEntry>;
}

let db: WealthDb = createInitialDb();

function createInitialDb(): WealthDb {
  return {
    drafts: {},
  };
}

/** 测试辅助：重置内存后端到初始状态（模拟刷新） */
export function resetMockDb(): void {
  db = createInitialDb();
}

export function newAccountDraft(): Draft {
  return { name: "", items: [] };
}

export interface BootstrapData {
  plans: Plan[];
  draft: Draft;
  savedAt: string;
}

/** 拉取账户视角下的工作台基础数据（规划走真实接口；客户名单由各页面单独加载） */
export async function fetchBootstrap(
  accountId: WealthRole,
): Promise<BootstrapData> {
  const cached = isOperationsMode() ? undefined : db.drafts[accountId];
  let plans: Plan[];
  try {
    plans = await fetchPlans(undefined, accountId);
  } catch (error) {
    console.warn("[Wealth] 规划接口不可用，返回空列表", error);
    plans = [];
  }
  await sleep(MOCK_LATENCY_MS);
  return {
    plans,
    draft: cached ? clone(cached.draft) : newAccountDraft(),
    savedAt: cached?.at ?? "",
  };
}

/** 保存草稿：仅记录保存时间并写内存表（草稿不进后端，见 CONTEXT.md） */
export async function saveDraft(
  accountId: string,
  draft: Draft,
): Promise<{ savedAt: string }> {
  const operations = isOperationsMode();
  await sleep(MOCK_LATENCY_MS);
  const savedAt = new Date().toLocaleTimeString("zh-CN", {
    hour: "2-digit",
    minute: "2-digit",
  });
  if (!operations) db.drafts[accountId] = { draft: clone(draft), at: savedAt };
  return { savedAt };
}

export interface PublishResult {
  plans: Plan[];
  created: boolean;
  planId: string;
}

/** 发布新规划或保存对既有规划的修改，返回最新规划列表；任何失败均上抛，由调用方提示 */
export async function publishPlan(
  account: Account,
  draft: Draft,
  editingId: string | null,
  targets: DistributeTarget[],
): Promise<PublishResult> {
  const context = getWorkbenchContext();
  const viewer = planViewer();
  const payload: PlanUpsertPayload = {
    ...viewer,
    bbkOrgId: context.orgCode ?? "",
    creatorName: context.userName ?? "",
    sourceId: context.source || DEFAULT_SOURCE_ID,
    agentId: useAgentStore.getState().selectedAgent || "default",
    name: draft.name.trim(),
    sourceLabel: account.source,
    scenes: draft.items.map((item) =>
      buildScenePayload(item, viewer.role === "president"),
    ),
    targets: targets.map((t) => ({
      sapId: t.sapId,
      name: t.name,
      bbkId: t.bbkId ?? "",
      bbkOrgId: t.bbkOrgId ?? "",
    })),
  };
  let saved: PlanCreateResponse;
  if (editingId != null) {
    saved = await requestPlan<PlanCreateResponse>(
      `${PLAN_PATH}/${encodeURIComponent(editingId)}`,
      { method: "PUT", body: JSON.stringify(payload) },
    );
  } else {
    saved = await requestPlan<PlanCreateResponse>(PLAN_PATH, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  }
  return {
    plans: await fetchPlans(),
    created: editingId == null,
    planId: saved.id,
  };
}

/** 移除规划，返回最新规划列表；任何失败均上抛 */
export async function removePlan(id: string): Promise<{ plans: Plan[] }> {
  const viewer = isOperationsMode() ? planViewer() : { sapId: getUserId() };
  let deleted: boolean;
  try {
    deleted = await requestPlan<boolean>(
      `${PLAN_PATH}/${encodeURIComponent(id)}`,
      { method: "DELETE", body: JSON.stringify(viewer) },
    );
  } catch (error) {
    if (error instanceof Error && error.message === "plan not found") {
      error.message = "该规划已被删除，请刷新页面后重试";
    }
    throw error;
  }
  if (!deleted) throw new Error("规划删除未完成");
  return { plans: await fetchPlans() };
}
