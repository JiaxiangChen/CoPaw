# 财富入口未请求系统 Token

## 调用链与触发条件

- `console/src/main.tsx` 的 `initializeAllowedApp` 在处理 URL 参数前调用 `isExternalTokenEnabled()`，启用后等待 `ensureValidToken()`；没有按财富路由或 `origin=Y` 跳过此步骤。
- `console/src/api/externalToken.ts` 实际读取 `window.__env__.systemCode` 和 `window.__env__.systemSect`。任一为空即禁用；仅配置 `SYSTEM_CODE` / `SYSTEM_SECRET` 或 `systemSecret` 不会启用。请求体中的字段名才是 `systemSecret`。
- `ensureValidToken()` 在同域 localStorage 的 `claw_external_token` 存在且 `claw_external_token_expires` 尚未到期时直接返回缓存，不发网络请求。缓存按域共享，不按页面或 origin 查询参数隔离。
- 实际请求路径为 `/gateway-admin/api/auth/system/token`。

## 财富页面的相关分支

- `fetchAndSetUserName()` 在财富 `origin=Y` 入口下，如果 BBK、Cookie 用户 ID 和用户名满足条件，直接使用 Cookie 用户名，跳过用户信息查询及其附带的 Token 检查；这不影响 main.tsx 更早执行的全局检查。
- 财富规划 `requestPlan()` 直接 fetch `/zt/wealth/plans`，使用 Cookie `token` 作为 Authorization，不经过公共 `request()` 的外部 Token 401 重试。
- `useExternalToken` 当前只有定义，没有挂载调用，不能据其实现认定页面存在每 60 秒系统 Token 刷新。

## 现场排查

1. 查看实际加载的 `/env-grey-control.js`，只核对配置是否存在，不输出密钥。仓库默认配置的 `systemCode`、`systemSect` 均为空，部署配置需单独核对。
2. 在浏览器检查两个缓存键是否存在及过期时间，不输出 Token 内容。有有效缓存时，不请求接口符合当前实现。
3. 配置齐全且无有效缓存时，在 `isExternalTokenEnabled`、`ensureValidToken`、`fetchNewToken` 设置断点，确认部署 bundle 与源码一致，且入口未被访问白名单拒绝或前置异常中断。`origin=Y` 查询参数本身不等同于真实 iframe，顶层访问仍接受白名单检查。

## 本地验证

2026-10-27 使用 TypeScript 转译现有 externalToken.ts 并在隔离 VM 中注入模拟配置、localStorage、fetch：缺配置、仅大写配置、有效缓存均产生 0 次请求；正确配置配合空缓存或过期缓存均产生 1 次 `grantType=issue` 请求。该验证证明源码分支行为，不代表已读取部署环境配置或浏览器缓存。
