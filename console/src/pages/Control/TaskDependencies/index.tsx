import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Alert,
  Button,
  Drawer,
  Form,
  Input,
  InputNumber,
  Popconfirm,
  Select,
  Space,
  Switch,
  Table,
  Tag,
} from "antd";
import type { ColumnsType } from "antd/es/table";
import { PlusOutlined, ReloadOutlined } from "@ant-design/icons";
import { useAppMessage } from "@/hooks/useAppMessage";
import { cronDependencyApi } from "@/api/modules/cronDependencies";
import type {
  CronDependency,
  DependencyDebugResult,
  DependencyValueMapping,
  DependencyValueSource,
} from "@/api/types/cronDependency";
import styles from "./index.module.less";

type MappingRow = {
  name: string;
  source: DependencyValueSource;
  key: string;
  value: string;
};

type FormValues = {
  name: string;
  method: "GET" | "POST";
  url: string;
  timeout_ms: number;
  enabled: boolean;
  headers: MappingRow[];
  query: MappingRow[];
  success_path: string;
  success_equals: string;
  body_text: string;
};

const SOURCE_OPTIONS = [
  { value: "literal", label: "固定值" },
  { value: "env", label: "环境变量" },
  { value: "secret", label: "密钥" },
  { value: "date", label: "业务日期" },
];

const DEFAULTS: FormValues = {
  name: "",
  method: "GET",
  url: "",
  timeout_ms: 10000,
  enabled: true,
  headers: [],
  query: [],
  success_path: "ready",
  success_equals: "true",
  body_text: "",
};

function toPath(text: string): (string | number)[] {
  return text
    .split(".")
    .map((item) => item.trim())
    .filter(Boolean)
    .map((item) => (/^\d+$/.test(item) ? Number(item) : item));
}

function parseLiteral(text: string): unknown {
  const value = text.trim();
  if (value === "true") return true;
  if (value === "false") return false;
  if (value === "null") return null;
  if (value !== "" && !Number.isNaN(Number(value))) return Number(value);
  try {
    return JSON.parse(value);
  } catch {
    return text;
  }
}

function toMappings(rows: MappingRow[]): Record<string, DependencyValueMapping> {
  const result: Record<string, DependencyValueMapping> = {};
  rows.forEach((row) => {
    if (!row.name.trim()) return;
    result[row.name.trim()] = {
      source: row.source,
      key: row.key || "",
      value: row.value,
    };
  });
  return result;
}

function fromMappings(
  value: Record<string, DependencyValueMapping> | undefined,
): MappingRow[] {
  return Object.entries(value ?? {}).map(([name, mapping]) => ({
    name,
    source: mapping.source,
    key: mapping.key ?? "",
    value:
      mapping.value === undefined || mapping.value === null
        ? ""
        : typeof mapping.value === "string"
          ? mapping.value
          : JSON.stringify(mapping.value),
  }));
}

function fromRecord(record: CronDependency): FormValues {
  return {
    name: record.name,
    method: record.method,
    url: record.url,
    timeout_ms: record.timeout_ms,
    enabled: record.enabled,
    headers: fromMappings(record.headers),
    query: fromMappings(record.query),
    success_path: (record.success?.path ?? []).join("."),
    success_equals:
      typeof record.success?.equals === "string"
        ? record.success.equals
        : JSON.stringify(record.success?.equals ?? ""),
    body_text: record.body
      ? JSON.stringify(record.body, null, 2)
      : "",
  };
}

function timeText(value?: string | null): string {
  if (!value) return "—";
  const parsed = new Date(value.replace(" ", "T"));
  return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleString();
}

export default function TaskDependenciesPage() {
  const { message } = useAppMessage();
  const [form] = Form.useForm<FormValues>();
  const [rows, setRows] = useState<CronDependency[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [keyword, setKeyword] = useState("");
  const [enabledFilter, setEnabledFilter] = useState<string>("all");
  const [loading, setLoading] = useState(false);
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<CronDependency | null>(null);
  const [saving, setSaving] = useState(false);
  const [debugging, setDebugging] = useState(false);
  const [debugResult, setDebugResult] = useState<DependencyDebugResult | null>(
    null,
  );

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const data = await cronDependencyApi.list({
        keyword,
        enabled:
          enabledFilter === "all" ? undefined : enabledFilter === "enabled",
        limit: pageSize,
        offset: (page - 1) * pageSize,
      });
      setRows(data.items);
      setTotal(data.total);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "依赖列表加载失败");
    } finally {
      setLoading(false);
    }
  }, [enabledFilter, keyword, message, page, pageSize]);

  useEffect(() => {
    void load();
  }, [load]);

  const openCreate = () => {
    setEditing(null);
    setDebugResult(null);
    form.setFieldsValue(DEFAULTS);
    setOpen(true);
  };

  const openEdit = (record: CronDependency) => {
    setEditing(record);
    setDebugResult(null);
    form.setFieldsValue(fromRecord(record));
    setOpen(true);
  };

  const buildPayload = (values: FormValues) => {
    if (!values.name?.trim()) throw new Error("请填写依赖名称");
    if (!values.url?.trim()) throw new Error("请填写接口地址");
    if (!values.success_path?.trim()) throw new Error("请填写判定路径");
    let body: unknown;
    if (values.method === "POST" && values.body_text?.trim()) {
      try {
        body = JSON.parse(values.body_text);
      } catch {
        throw new Error("请求体不是合法 JSON");
      }
    }
    const payload: Record<string, unknown> = {
      name: values.name.trim(),
      method: values.method,
      url: values.url.trim(),
      timeout_ms: values.timeout_ms ?? 10000,
      enabled: values.enabled,
      headers: toMappings(values.headers ?? []),
      query: toMappings(values.query ?? []),
      success: {
        path: toPath(values.success_path),
        equals: parseLiteral(values.success_equals ?? ""),
      },
    };
    if (body !== undefined) payload.body = body;
    return payload;
  };

  const save = async () => {
    const values = await form.validateFields();
    setSaving(true);
    try {
      const payload = buildPayload(values);
      const record = editing
        ? await cronDependencyApi.update(editing.dependency_id, {
            ...payload,
            expected_version: editing.version,
          })
        : await cronDependencyApi.create(payload);
      message.success(editing ? "依赖已更新" : "依赖已注册");
      setOpen(false);
      setPage(1);
      await load();
      return record;
    } catch (error) {
      message.error(error instanceof Error ? error.message : "保存失败");
      return null;
    } finally {
      setSaving(false);
    }
  };

  const debug = async () => {
    const target = editing;
    if (!target) {
      message.info("请先保存依赖后再调试");
      return;
    }
    setDebugging(true);
    try {
      const values = form.getFieldsValue();
      const result = await cronDependencyApi.debug(target.dependency_id, {
        business_date: undefined,
        overrides: {},
      });
      setDebugResult(result);
      if (values.method === "POST" && !values.body_text) {
        message.info("当前请求体为空，调试使用已保存配置");
      }
    } catch (error) {
      message.error(error instanceof Error ? error.message : "调试失败");
    } finally {
      setDebugging(false);
    }
  };

  const remove = async (record: CronDependency) => {
    try {
      await cronDependencyApi.remove(record.dependency_id);
      message.success("依赖已删除");
      await load();
    } catch (error) {
      message.error(
        error instanceof Error ? error.message : "删除失败，可能仍被任务引用",
      );
    }
  };

  const columns = useMemo<ColumnsType<CronDependency>>(
    () => [
      {
        title: "名称",
        dataIndex: "name",
        width: 180,
        ellipsis: true,
        render: (_value, record) => (
          <div className={styles.nameCell}>
            <span className={styles.nameText}>{record.name}</span>
            <span className={styles.idText}>{record.dependency_id}</span>
          </div>
        ),
      },
      {
        title: "接口地址",
        dataIndex: "url",
        width: 260,
        ellipsis: true,
        render: (value: string) => (
          <code className={styles.url} title={value}>
            {value}
          </code>
        ),
      },
      {
        title: "方法",
        dataIndex: "method",
        width: 70,
        render: (value: string) => <Tag>{value}</Tag>,
      },
      {
        title: "启用",
        dataIndex: "enabled",
        width: 70,
        render: (value: boolean) =>
          value ? <Tag color="green">启用</Tag> : <Tag>停用</Tag>,
      },
      {
        title: "最近调试",
        dataIndex: "last_trial_text",
        width: 190,
        render: (value: string | null, record) =>
          record.last_trial_at ? (
            <span>
              <Tag color={record.last_trial_ok ? "green" : "orange"}>
                {record.last_trial_ok ? "就绪" : "未就绪"}
              </Tag>
              {value || "—"}
            </span>
          ) : (
            <span className={styles.muted}>未调试</span>
          ),
      },
      {
        title: "创建人",
        dataIndex: "created_by",
        width: 100,
        render: (value: string) => value || "—",
      },
      {
        title: "创建时间",
        dataIndex: "created_at",
        width: 175,
        render: timeText,
      },
      {
        title: "修改时间",
        dataIndex: "updated_at",
        width: 175,
        render: timeText,
      },
      {
        title: "操作",
        key: "actions",
        width: 110,
        fixed: "right",
        render: (_value, record) => (
          <Space size={4}>
            <Button type="link" size="small" onClick={() => openEdit(record)}>
              编辑
            </Button>
            <Popconfirm
              title="删除依赖"
              description="被任务引用时无法删除，确认继续？"
              onConfirm={() => remove(record)}
            >
              <Button type="link" size="small" danger>
                删除
              </Button>
            </Popconfirm>
          </Space>
        ),
      },
    ],
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [message],
  );

  return (
    <div className={styles.page}>
      <div className={styles.header}>
        <div>
          <h2 className={styles.title}>任务依赖管理</h2>
          <p className={styles.subtitle}>
            注册可复用的上游就绪探测接口，供定时任务在【依赖配置】中引用。
          </p>
        </div>
        <Space>
          <Button icon={<ReloadOutlined />} onClick={() => void load()}>
            刷新
          </Button>
          <Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>
            注册依赖
          </Button>
        </Space>
      </div>

      <div className={styles.toolbar}>
        <Input.Search
          allowClear
          placeholder="按名称搜索"
          className={styles.search}
          onSearch={(value) => {
            setPage(1);
            setKeyword(value);
          }}
        />
        <Select
          value={enabledFilter}
          className={styles.filter}
          onChange={(value) => {
            setPage(1);
            setEnabledFilter(value);
          }}
          options={[
            { value: "all", label: "全部状态" },
            { value: "enabled", label: "仅启用" },
            { value: "disabled", label: "仅停用" },
          ]}
        />
      </div>

      <Table<CronDependency>
        rowKey="dependency_id"
        scroll={{ x: 1300 }}
        loading={loading}
        columns={columns}
        dataSource={rows}
        pagination={{
          current: page,
          pageSize,
          total,
          showSizeChanger: true,
          onChange: (nextPage, nextSize) => {
            setPage(nextPage);
            setPageSize(nextSize);
          },
        }}
      />

      <Drawer
        title={editing ? "编辑依赖" : "注册依赖"}
        width={640}
        open={open}
        onClose={() => setOpen(false)}
        extra={
          <Space>
            <Button onClick={() => void debug()} loading={debugging}>
              调试
            </Button>
            <Button type="primary" loading={saving} onClick={() => void save()}>
              保存
            </Button>
          </Space>
        }
      >
        <Form<FormValues>
          form={form}
          layout="vertical"
          initialValues={DEFAULTS}
        >
          <Form.Item
            name="name"
            label="名称"
            rules={[{ required: true, message: "请填写名称" }]}
          >
            <Input placeholder="例如：上游客户名单就绪" maxLength={128} />
          </Form.Item>
          <Space.Compact block>
            <Form.Item name="method" label="方法" style={{ width: 120 }}>
              <Select
                options={[
                  { value: "GET", label: "GET" },
                  { value: "POST", label: "POST" },
                ]}
              />
            </Form.Item>
            <Form.Item
              name="url"
              label="接口地址"
              style={{ flex: 1 }}
              rules={[{ required: true, message: "请填写接口地址" }]}
            >
              <Input placeholder="http://upstream/api/ready" />
            </Form.Item>
          </Space.Compact>
          <Space>
            <Form.Item name="timeout_ms" label="超时（毫秒）">
              <InputNumber min={100} max={300000} step={1000} />
            </Form.Item>
            <Form.Item name="enabled" label="启用" valuePropName="checked">
              <Switch />
            </Form.Item>
          </Space>

          <MappingFields label="请求头 Header" name="headers" />
          <MappingFields label="查询参数 Query" name="query" />

          <Form.Item noStyle shouldUpdate>
            {() =>
              form.getFieldValue("method") === "POST" ? (
                <Form.Item
                  name="body_text"
                  label="请求体（JSON）"
                  tooltip="支持 {source:'env',key:'sapId'} 形式的取值"
                >
                  <Input.TextArea
                    rows={4}
                    placeholder={'{"sapId": {"source": "env", "key": "sapId"}}'}
                  />
                </Form.Item>
              ) : null
            }
          </Form.Item>

          <Space.Compact block>
            <Form.Item
              name="success_path"
              label="判定路径"
              style={{ flex: 1 }}
              rules={[{ required: true, message: "请填写判定路径" }]}
            >
              <Input placeholder="例如：data.ready" />
            </Form.Item>
            <Form.Item
              name="success_equals"
              label="期望值"
              style={{ width: 200 }}
            >
              <Input placeholder="true / 1 / READY" />
            </Form.Item>
          </Space.Compact>

          {debugResult ? (
            <Alert
              className={styles.debug}
              type={debugResult.ready ? "success" : "warning"}
              showIcon
              message={
                debugResult.ready
                  ? `就绪 · ${debugResult.latency_ms ?? 0}ms`
                  : `未就绪 · ${debugResult.reason || "unknown"}`
              }
              description={
                <div className={styles.debugDetail}>
                  <div>HTTP 状态：{debugResult.http_status ?? "—"}</div>
                  <div>
                    判定路径取值：
                    {JSON.stringify(debugResult.path_value ?? null)}
                  </div>
                  <div className={styles.digest}>
                    响应摘要：{debugResult.response_digest || "—"}
                  </div>
                </div>
              }
            />
          ) : null}
        </Form>
      </Drawer>
    </div>
  );
}

function MappingFields({ label, name }: { label: string; name: string }) {
  return (
    <Form.List name={name}>
      {(fields, { add, remove }) => (
        <div className={styles.listBlock}>
          <div className={styles.listHeader}>
            <span>{label}</span>
            <Button
              type="link"
              size="small"
              onClick={() =>
                add({ source: "literal", key: "", value: "" })
              }
            >
              添加
            </Button>
          </div>
          {fields.length === 0 ? (
            <div className={styles.muted}>未配置</div>
          ) : null}
          {fields.map((field) => (
            <div key={field.key} className={styles.mappingRow}>
              <Form.Item
                name={[field.name, "name"]}
                noStyle
                rules={[{ required: true, message: "名称" }]}
              >
                <Input placeholder="名称" className={styles.mappingName} />
              </Form.Item>
              <Form.Item name={[field.name, "source"]} noStyle>
                <Select
                  options={SOURCE_OPTIONS}
                  className={styles.mappingSource}
                />
              </Form.Item>
              <Form.Item name={[field.name, "key"]} noStyle>
                <Input className={styles.mappingKey} placeholder="键名" />
              </Form.Item>
              <Form.Item name={[field.name, "value"]} noStyle>
                <Input placeholder="值" className={styles.mappingValue} />
              </Form.Item>
              <Button
                type="text"
                size="small"
                danger
                onClick={() => remove(field.name)}
              >
                删除
              </Button>
            </div>
          ))}
        </div>
      )}
    </Form.List>
  );
}
