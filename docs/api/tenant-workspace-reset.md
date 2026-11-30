# 租户工作区重置

`POST /api/internal/tenants/workspace/reset` 供内部运维服务调用。请求体指定逻辑租户 ID `tenant_id` 和来源 ID `source_id`。启用 Swe 应用鉴权的部署按现有方式提供应用访问令牌。

接口会删除目标租户范围的整个工作目录，然后使用该来源的模板重新初始化。成功后所有旧聊天从列表消失，独立凭据目录中的凭据继续可用。各 Swe 实例需共享同一个支持跨实例 `flock` 的工作根目录。

```sh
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
