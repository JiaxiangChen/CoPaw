# `console/` 前端开发规范

本文件仅说明 Console 代码和前端测试的局部约定。用户可见界面的视觉、布局、交互和浏览器验收以 [`DESIGN.md`](DESIGN.md) 为准；本文件不复制其中的设计细则。

## 实现规范

- 识别改动页面属于 Management Console 还是 Conversation Workspace，并沿用对应的主题、组件、语义 token 和现有布局。
- 使用现有 React、TypeScript、Ant Design、Less/CSS Modules、API adapter 和状态管理方式。组件负责界面，业务请求和状态转换留在既有 hooks/services 层。
- 保持 API 参数、路由、权限判断、iframe 消息、Zustand 状态含义、校验和操作结果不变，除非需求明确要求修改。
- 明确处理 loading、empty、error、disabled、permission-limited、in-progress 和 success 状态。表单错误应保留可恢复的用户输入。
- 长文本、窄嵌入容器和大数据量不得挤压主要操作。交互需支持键盘焦点，不能只通过颜色表达状态。
- 保持 Chromium 108 兼容。新增 CSS、选择器和原生 Web API 前检查基线支持；核心布局和交互提供可验证的兼容回退。完整规则见 [DESIGN.md Browser Compatibility](DESIGN.md#browser-compatibility)。

## 页面权限与数据归属

- 权限改动前沿实际 route、shell/layout、页面 guard、身份来源、API adapter 和规格追踪授权路径。菜单显隐不证明直接路由或 API 已授权。
- 按本次改动涉及的页面操作和数据 scope 记录允许、拒绝条件及拒绝后的行为，并在对应层验证。页面显隐不能替代 API 授权；正文、附件等关联资源按各自契约校验归属。
- 身份或 scope 切换会影响加载数据时，验证迟到响应、选中项和分页状态不会带入旧范围。只覆盖本功能实际使用的角色、scope 和资源类型，避免穷举无关组合。
- 可观测页面已有约定允许管理员在当前 Source 下跨用户、跨租户查看授权信息，拒绝跨 Source，正文和附件仍按所属关系验证。该约定只适用于可观测页面。

## 测试与检查

以下命令均从 `console/` 目录执行。Vitest 路径相对 `console/`，例如 `pnpm test:run src/pages/AgentObservability/index.test.tsx`。从仓库根目录调用时使用 `pnpm --dir console test:run src/pages/AgentObservability/index.test.tsx`，不要把 `console/` 再写入已切换到该目录的测试路径。

```bash
# Vitest 单次运行
pnpm test:run

# 运行指定测试文件
pnpm test:run src/pages/AgentObservability/index.test.tsx

# 运行指定文件中的匹配用例
pnpm test:run src/pages/AgentObservability/index.test.tsx -t 'message flow'

# TypeScript 检查
pnpm typecheck

# ESLint 和格式检查
pnpm lint
pnpm format:check

# 生产构建
pnpm build
```

单测放在被测模块附近，命名为 `*.test.ts` 或 `*.test.tsx`。用 Vitest/jsdom 覆盖组件状态、用户操作、权限分支、表单校验、请求参数和错误处理；优先验证用户可观察结果，避免只测内部实现细节。

权限测试覆盖本次实际修改的层级。策略改动验证相关角色和默认/未知身份；路由改动直接访问受保护 URL，并检查拒绝时没有业务请求；API adapter 改动检查传递的身份和 scope。只在本次影响列表上下文或异步加载时增加分页、旧响应和切换后重取检查。

按风险运行检查。纯逻辑改动先跑对应测试；组件或交互改动补组件测试、类型和 Lint；构建入口、共享样式或路由改动再运行构建，并覆盖直接受影响页面。

Vitest 输出 `No test files found` 时先核对当前目录、相对路径和过滤表达式，再运行一个确定存在的测试文件确认收集结果。测试进程超时或命令仍在运行时，等待其退出并读取最终摘要；不要把部分输出当作完整结果。扩大测试集后，将新增失败与改动相关的目标测试分开复跑，记录各自结果。

## 测试注意点

- jsdom 不能证明真实布局、滚动、浏览器原生 API 或 iframe 嵌入行为正确。用户可见改动按 [DESIGN.md Verification](DESIGN.md#verification) 验证受影响页面，并覆盖适用的 `hideMenu=true`。页面级路由或权限改动使用实际应用入口和身份检查。
- CSS 和 Web API 支持情况需要单独核实。Vite 构建目标或 User-Agent 模拟不能替代真实 Chromium 108 / 360 极速模式检查。
- 测试异步 UI 时等待明确的界面状态或请求完成，清理 timers、事件监听和 mock，避免测试间状态泄漏。
- 接口 mock 应保留真实请求参数、成功/失败结构和权限语义。测试不能通过 mock 绕过本次改动要验证的适配层或状态转换。
- `pnpm format:check` 包含 TypeScript 项目检查和 Prettier 校验；如果失败，分别定位类型错误和格式错误，不要用全仓格式化掩盖无关差异。
- 页面视觉验收按 DESIGN.md 选择受影响的尺寸、窄容器、键盘和嵌入场景。截图前确认目标路由、数据及权限状态，截图后打开检查完整性。
- 交付报告说明实际使用的入口、数据和身份。组件预览或路由 mock 只能证明其覆盖的结构和交互；若真实页面受认证、权限或后端阻断，列明阻断与未完成验收，并将示例预览标清。
- 无法运行真实基线浏览器时，明确写出未验证的项目。浏览器截图应优先通过真实应用的正常入口获取；不要为绕过权限拦截而伪造应用接口响应。
