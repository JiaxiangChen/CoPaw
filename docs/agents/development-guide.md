# 开发指南

本文保存按任务需要查阅的仓库结构和验证细节。日常通用约束见根目录 `AGENTS.md`。

## 仓库结构

| 路径 | 职责 |
| --- | --- |
| `src/swe/` | Python 主体，包含 Agent、FastAPI 应用、配置、Provider、安全和租户能力 |
| `tests/` | 单元、集成、启动和租户隔离测试 |
| `console/` | 主控制台前端 |
| `deploy/` | 容器构建、入口脚本和 Supervisor 模板 |
| `scripts/` | 安装、打包、迁移和测试脚本 |
| `analysis/` | 功能索引与排查经验 |
| `docs/superpowers/specs/` | 专项设计稿 |

主要后端目录包括 `agents/`（Agent 编排、工具、技能和内存）、`app/`（FastAPI、通道、工作区、Runner 和定时任务）、`cli/`、`config/`、`tenant_models/`、`providers/`、`local_models/`、`security/`、`tracing/`、`token_usage/`、`envs/`、`database/`、`tunnel/` 和 `utils/`。

常用运行入口如下。

| 入口 | 文件 | 职责 |
| --- | --- | --- |
| Python 包 | `src/swe/__main__.py`、`src/swe/__init__.py` | 包级执行与版本信息 |
| CLI | `src/swe/cli/main.py` | `swe` 命令和子命令分发 |
| HTTP 应用 | `src/swe/app/_app.py` | FastAPI 应用工厂与生命周期 |
| 应用级管理器 | `src/swe/app/multi_agent_manager.py` | 多 Agent 和多工作区管理 |
| 工作区装配 | `src/swe/app/workspace/` | 服务管理器、租户初始化和工作区对象 |
| 请求执行 | `src/swe/app/runner/` | Query、会话、任务跟踪、控制命令和 Repo 落盘 |

请求主链路通常为 CLI/HTTP/Channel → CLI 或 FastAPI → `MultiAgentManager` → Workspace → Runner → `ReactAgent` → tools、skills、memory 和 providers。功能行为以当前源码与契约为准；`analysis/` 提供职责边界、排查方法和历史案例，使用规则见[目录说明](../../analysis/README.md)。

## 开发与部署上下文

- 部署目标为 Linux 容器和 Kubernetes 多实例，外部依赖包括 Redis 和 MySQL。连接信息见仓库本地 `.agents/database_info.md`。
- Console 浏览器兼容要求和验收细节见 [console/DESIGN.md](../../console/DESIGN.md#browser-compatibility)。
- Python 风格遵循现有目录模式和 Black 配置。Sonar 建议普通函数圈复杂度不超过 15、参数不超过 7。重复的错误、状态和字段文案优先集中定义。

## 用户目录与租户配置

请求级用户目录由 `src/swe/constant.py` 管理，常用入口包括 `set_request_user_id`、`get_request_working_dir`、`get_request_secret_dir`、`get_active_skills_dir`、`get_memory_dir` 和 `get_models_dir`。通道请求将 `sender_id` 映射为 `request.user_id`；CLI 单用户模式使用 `swe app --user-id <id>`。

用户数据通常位于 `~/.swe/<user-id>/`，包括配置、技能、记忆、模型和会话。Provider 密钥与激活模型配置按租户存放在 `~/.swe.secret/<tenant-id>/providers/`。`ProviderManager.get_instance(tenant_id)` 返回租户级实例，新租户可继承默认租户配置；CLI 支持 `--tenant-id`。

## 测试命令

始终使用仓库虚拟环境。

```bash
# 全量测试
venv/bin/python -m pytest

# 单个测试文件或目录
venv/bin/python -m pytest tests/integrated/test_version.py
venv/bin/python -m pytest tests/unit/tenant_models/ -v

# 排除慢测试
venv/bin/python -m pytest -m "not slow"

# 提交前检查
pre-commit run --all-files
```

根据改动风险选择验证范围。测试环境、子进程导入路径、可选依赖和共享状态问题见[单元测试失败排查](../../analysis/playbook/unit-test-failure-triage.md)。前端代码还需按项目要求执行格式、Lint、类型检查、构建及浏览器验收。
