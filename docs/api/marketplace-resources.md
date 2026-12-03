# 应用市场资源与租户工作区重置接口

| 服务 | 用途 | HTTP 请求 | 成功响应 |
| --- | --- | --- | --- |
| Market | 查询元数据 | `GET /api/market/browse` | `200 application/json` |
| Market | 下载 Skill | `GET /api/market/skills/{item_id}/download` | `200 application/zip` |
| Market | 查询 MCP 配置 | `GET /api/market/mcp/{item_id}` | `200 application/json` |
| Swe | 重置租户工作区 | `POST /api/internal/tenants/workspace/reset` | `204 No Content` |

## Market 请求头

| 请求头 | 必填 | 说明 |
| --- | --- | --- |
| `X-Source-Id` | 是 | 来源系统 ID，限定查询和下载的市场范围。 |
| `X-Bbk-Id` | 否 | 调用方的机构 ID，用于市场可见性判断。缺省值 `100` 对应总行视角。调用时传入实际机构 ID。 |

以下示例使用占位值。将 `MARKET_BASE_URL` 设为实际可访问的 Market 服务或网关地址，路径中的 `/api` 已写入命令。通过网关调用时，按部署要求提供鉴权信息。

```sh
MARKET_BASE_URL='https://market.example.com'
SOURCE_ID='source-a'
BBK_ID='101'
```

## 查询 MCP 或 Skill 元数据

`GET /api/market/browse`

| 查询参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `resource_type` | `skill` 或 `mcp` | 必填 | 一次查询一种资源。 |
| `bbk_id` | string | — | 在调用方可见范围内按机构筛选。 |
| `category_id` | integer | — | 按分类 ID 筛选，仅适用于 `skill`。 |
| `uncategorized` | boolean | `false` | 仅返回未分类 Skill。 |
| `orphaned` | boolean | `false` | 仅返回分类已失效的 Skill。 |
| `include_stats` | boolean | `true` | 是否查询调用统计。只需要资源元数据时传 `false`。 |

```sh
curl --fail-with-body --silent --show-error --get \
  -H "X-Source-Id: $SOURCE_ID" \
  -H "X-Bbk-Id: $BBK_ID" \
  --data-urlencode 'resource_type=mcp' \
  --data-urlencode 'include_stats=false' \
  "$MARKET_BASE_URL/api/market/browse"
```

将示例中的 `resource_type=mcp` 改为 `resource_type=skill` 即可查询 Skill。接口一次返回全部匹配项，无需分页。没有匹配资源时，`items` 为空数组。

| 响应字段 | 说明 |
| --- | --- |
| `resource_type` | 本次查询的资源类型。 |
| `items` | 资源列表，共有字段包括 `item_id`、`name`、`chinese_name`、`description`、`version`、`creator_id`、`creator_name`、`category_id`、`bbk_ids`、`created_at`、`updated_at`、`version_unchanged`、`call_count` 和 `user_count`。 |
| Skill 专属字段 | `skill_id`、`status`、`include_in_statistics`。 |
| MCP 专属字段 | `client_key`、`guidance`。 |
| `total` | 应用全部筛选条件后的匹配项数。 |
| `category_total` | 应用机构筛选后的数量，用于分类统计。 |
| `branch_total` | 应用分类筛选后的数量，用于机构统计。 |
| `categories`、`branches` | 分类与机构的分组计数。 |
| `stats_available` | 调用统计是否可用。传 `include_stats=false` 时为 `false`，列表中的调用数和用户数返回 `0`。 |

## 下载单个 Skill

`GET /api/market/skills/{item_id}/download`

`item_id` 是查询 Skill 元数据时返回的 `items[].item_id`。成功时响应体为当前发布版本的 ZIP 文件，`Content-Disposition` 提供包含 Skill 名称和版本的文件名。

```sh
SKILL_ITEM_ID='replace-with-skill-item-id'

curl --fail --silent --show-error \
  -H "X-Source-Id: $SOURCE_ID" \
  -H "X-Bbk-Id: $BBK_ID" \
  --output skill.zip \
  "$MARKET_BASE_URL/api/market/skills/$SKILL_ITEM_ID/download"
```

## 查询单个 MCP 配置

`GET /api/market/mcp/{item_id}`

`item_id` 是查询 MCP 元数据时返回的 `items[].item_id`。响应包含 MCP 元数据、`config` 和用户调用统计 `user_stats`。调用方可提取 `config` 保存为 JSON。

| `config` 字段 | 类型 | 说明 |
| --- | --- | --- |
| `transport` | string | 传输方式。 |
| `url` | string | 远程服务地址。 |
| `headers` | object | 请求头，值已脱敏。 |
| `command` | string | 本地启动命令。 |
| `args` | string[] | 启动参数。 |
| `env` | object | 环境变量，值已脱敏。 |
| `cwd` | string | 启动工作目录。 |
| `lazy_load` | boolean | 是否延迟加载。 |

使用返回的配置连接服务前，需要为脱敏的 `headers` 和 `env` 字段填入目标环境的实际值。

```sh
MCP_ITEM_ID='replace-with-mcp-item-id'

curl --fail --silent --show-error \
  -H "X-Source-Id: $SOURCE_ID" \
  -H "X-Bbk-Id: $BBK_ID" \
  "$MARKET_BASE_URL/api/market/mcp/$MCP_ITEM_ID"
```

## Market 常见错误

| HTTP 状态 | 适用接口 | 含义 |
| --- | --- | --- |
| `400` | 三个 Market 接口 | 缺少 `X-Source-Id`。 |
| `404` | Skill 下载、MCP 详情 | 资源不存在、调用方不可见，或发布内容缺失。 |
| `422` | 元数据查询 | 缺少 `resource_type` 或参数未通过类型校验。 |
| `503` | 元数据查询、MCP 详情 | 市场数据库不可用。 |

## 租户工作区重置

`POST /api/internal/tenants/workspace/reset` 供内部运维服务调用。请求体指定逻辑租户 ID `tenant_id` 和来源 ID `source_id`。启用 Swe 应用鉴权的部署按现有方式提供应用访问令牌。

接口会删除目标租户范围的整个工作目录，然后使用该来源的模板重新初始化。成功后所有旧聊天从列表消失，独立凭据目录中的凭据继续可用。各 Swe 实例需共享同一个支持跨实例 `flock` 的工作根目录。

```sh
SWE_BASE_URL='https://swe.example.com'

curl --fail-with-body --silent --show-error \
  -X POST "$SWE_BASE_URL/api/internal/tenants/workspace/reset" \
  -H 'Content-Type: application/json' \
  -d '{"source_id":"source-a","tenant_id":"tenant-42"}'
```

| HTTP 状态 | 含义 |
| --- | --- |
| `204` | 工作区已完成重建，可以恢复使用。 |
| `400` | 目标标识或工作目录无效，包括将来源模板作为重置目标。 |
| `401` | 启用应用鉴权时，应用访问令牌无效或缺失。 |
| `409` | 目标租户有活动请求或任务，或有另一个重置正在运行。 |
| `422` | 请求体缺少字段或字段类型错误。 |
| `503` | 工作区服务、来源模板或租户初始化不可用。 |
| `500` | 重置执行失败，详细原因见服务日志。 |

重置开始后，该租户暂停处理新请求和任务。重建失败后继续停用，运维修复故障后使用同一接口显式重试。
