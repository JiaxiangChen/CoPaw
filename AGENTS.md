# AGENTS.md

<!-- CODEGRAPH_START -->
仓库根目录存在 `.codegraph/` 时，定位或理解代码前优先使用 CodeGraph MCP 的 `codegraph_explore`，或运行 `codegraph explore "<问题或符号>"`。没有索引时跳过，不要自行初始化。
<!-- CODEGRAPH_END -->

## 项目地图

- `src/swe/` 是 Python 后端。`app/` 负责 FastAPI、通道、路由、工作区与请求运行，`cli/` 提供命令行入口，`agents/` 实现 Agent、工具、技能和记忆，`providers/` 与 `local_models/` 接入模型，`config/`、`tenant_models/` 和 `security/` 处理配置、身份隔离与安全边界。
- `console/` 是 React / TypeScript 控制台，`tests/` 是后端测试，前端测试位于 `console/src/` 相应模块附近。
- 常见请求链路为 `CLI / HTTP / Channel → src/swe/cli/main.py 或 src/swe/app/_app.py → src/swe/app/multi_agent_manager.py → Workspace → Runner → src/swe/agents/react_agent.py → tools / skills / memory / providers`。任务涉及其中一层时，从真实入口追踪到数据写入和用户可见结果。
- `deploy/`、`scripts/` 提供部署和运维入口，`docs/` 保存产品约定、规格与架构决策。`analysis/` 保存可复用的代码导航和排查方法，不作为当前实现或运行契约的事实来源。

## 工作流程

1. **核对现状**：查看工作区状态、目标入口、调用方、相关测试和有效规格。保留已有改动，只触及达成目标所需的范围。仓库有 `.codegraph/` 时先用 CodeGraph 定位，再核对当前源码。
2. **明确需求**：把用户目标转成可观察行为和验收条件。区分已确认决定与暂定假设。只有行为、权限、数据语义或兼容性上的关键歧义无法从现有约定判断时才提问，其余按项目惯例推进并记录假设。任务较大时将规格和待办放入 `.scratch/<feature>/`。
3. **实施改动**：沿正常入口覆盖受影响调用方，复用现有服务、类型和数据表示。保持改动局部、可读。涉及身份或 scope、持久化格式、异步并发、资源生命周期、重试或失败恢复时，明确授权边界、状态转换、写入确认点和部分失败后的行为，并兼容已有数据和调用方。
4. **按风险验证**：先运行直接相关的测试，再根据共享范围和故障影响扩大验证。优先从真实功能入口观察行为，测试替身放在外部依赖边界。检查关键成功、拒绝/失败路径和副作用；不要把未收集用例、部分输出或环境跳过记作通过。
5. **逐项验收并交付**：对照验收条件检查实现和证据。报告实际运行且通过的检查、未运行项、环境阻断和仍待部署环境确认的项目。

## 测试与运行

Python 测试从仓库根目录使用项目虚拟环境，将示例路径替换为相关文件或目录：

```bash
venv/bin/python -m pytest tests/<相关测试路径>
```

Console 命令从 `console/` 执行，Vitest 路径相对该目录，将示例路径替换为相关测试文件：

```bash
pnpm test:run src/<相关测试文件>
pnpm typecheck
```

先确认目标测试文件存在且被收集，再按风险运行相关目录或全量检查。`No test files found` 表示没有匹配到测试。运行命令前确认工作目录，并按该目录解释相对路径。详细后端与前端约定分别见 [`src/swe/AGENTS.md`](src/swe/AGENTS.md) 和 [`console/AGENTS.md`](console/AGENTS.md)。

## 前端浏览器验收

前端改动须兼容 360 极速模式 Chromium 108，现场版本为 `108.0.5359.95`。核实 CSS、JavaScript 和 Web API 基线支持，必要时提供兼容回退；按改动验证真实 Chromium 108 或对应 360 内核、当前浏览器及适用的 `hideMenu=true` 嵌入场景。环境不可用时列明未验证项。细则见 [`console/DESIGN.md`](console/DESIGN.md#browser-compatibility)。更新本文件或 `CLAUDE.md` 时同步维护两者的浏览器兼容要求。

## 项目约定

- 项目结构、运行入口和开发环境补充说明见 [`docs/agents/development-guide.md`](docs/agents/development-guide.md)。
- 需求规格与实施待办放在 `.scratch/<feature>/`，按 [`issue tracker 约定`](docs/agents/issue-tracker.md) 组织。
- 领域术语与已确认架构决策维护在 `GLOSSARY.md` 和 `docs/adr/`，遵循 [`domain docs 约定`](docs/agents/domain.md)。
- `analysis/` 的职责及时效边界见 [`analysis/README.md`](analysis/README.md)。排查流程见 [`analysis/playbook/README.md`)，遇到文档与当前源码、有效规格或部署文档冲突时，以后者为准。

## Agent skills

### Issue tracker

事项与规格使用本地 Markdown，存放于 `.scratch/<feature>/`。详见 `docs/agents/issue-tracker.md`。

### Domain docs

采用 single-context：根目录 `GLOSSARY.md` 与 `docs/adr/`。详见 `docs/agents/domain.md`。
