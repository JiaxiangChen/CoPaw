# Console 附件上传返回 500

## 先按响应正文定位

入口为 `src/swe/app/routers/console.py` 的 `post_console_upload()`。

## `NameError: 'save_console_upload_sync' is not defined`

此异常表示处理函数引用的全局名称不存在，发生在 worker 调用参数求值时，尚未进入保存函数。`NameError` 不属于接口捕获的 `OSError` / `ValueError`，会向 ASGI 层传播并返回 500。这与权限、磁盘或路径错误不同。

当时源码使用带前导下划线的 `_save_console_upload_sync`，本地上传测试 9 项通过。当前上传保存入口为 `src/swe/app/chat_uploads.py` 的 `save_chat_upload()`。现场日志若确实使用无下划线名称，应检查出错 Pod 中实际加载的 `swe.app.routers.console.__file__`、保存函数定义和调用名称，以及镜像版本和各副本 rollout 状态。可能为漏写下划线、部署补丁遗漏定义或旧进程/镜像残留，不能仅凭异常确定是哪一种。

修复时使调用名称与真实定义一致；若定义缺失，完整部署包含 helper 和调用点的同一版本。该 helper 与 worker 调用由提交 `1e1c106bd`（`fix: move event-loop filesystem hotspots off loop`）引入。不要通过捕获 `NameError` 或返回成功掩盖代码缺失。

| 响应 detail | 已确定的失败阶段 | 下一步 |
| --- | --- | --- |
| `Failed to persist uploaded file` | `save_chat_upload()` 或其 worker 抛出 `OSError` / `ValueError` | 检查 Console media 目录及工作区 media 目录的权限、挂载、空间和路径 |
| `MultiAgentManager not initialized` | `get_agent_for_request()` 发现应用管理器未初始化 | 检查应用启动及生命周期日志 |
| `Failed to get agent: ...` | `manager.get_agent()` 或其工作区加载流程异常 | 按 detail 与服务端异常链定位初始化失败 |

无结构化 detail 的 500 还需查未捕获异常或网关日志，不能仅根据 HTTP 状态认定写盘故障。

## 写入行为与排查盲区

- 新附件写入工作区 `media/chat-uploads/<upload-id>/<最终文件名>`。自定义 media 目录与工作区 media 不同时，先发布通道副本，再发布工作区副本。排查写盘失败时检查两处挂载。
- 每个实际附件存储根在当前进程内只有一个写盘名额。同一工作区的上传等候前一次保存结束，不同工作区可以并行。遇到保存延迟时，检查该工作区是否有进行中的上传，以及工作区与自定义媒体目录所在挂载的写盘耗时。
- 工作区 media 路径 resolve 后必须位于工作区内部；指向工作区外部的 media 符号链接会触发 `ValueError`。
- 写盘异常目前通过 `raise HTTPException(...) from exc` 转成固定响应，没有 `logger.exception()`；不能假定容器日志一定包含底层异常栈。
- 附件原名或带编号的最终名称超过目标挂载的单组件字节限制时，接口返回 400。
- 文件超过 10 MiB、命中禁止扩展名返回 400；缺少 Console channel 返回 503；缺少 multipart `file` 字段由请求校验返回 422。这些分支本身不是固定写盘 500。

## 上传成功后附件名称或引用不一致

排查时比较 `/console/upload` 返回的 `file_name` 和 `url`。输入框上传成功后用 `file_name` 更新标题。模型从 `file_url` 解析实际路径，`@` 候选用磁盘 basename 显示，并以相对路径定位。新附件的 `file_name` 应与落盘 basename 一致。分别检查 `post_console_upload()`、`_append_uploaded_attachment_references()` 和 `WorkspaceFileReferenceDirective.render()`。

## 已验证的证据与边界

2026-11-02，本地执行：

```bash
venv/bin/python -m pytest tests/unit/routers/test_console_chat_stream.py -k console_upload -q
```

结果为 9 passed。通过现有 FastAPI TestClient seam 注入 `PermissionError(13)`，可复现 500 和 `Failed to persist uploaded file`。此证据证明错误映射，不证明现场存在权限问题；现有测试替换了工作区解析，也不能排除真实租户工作区初始化异常。

另以临时目录将 `workspace/media` 链接到工作区外部，并将 Console media 配置为该外部目录，通过真实上传处理函数可稳定复现同一 500；底层为 `ValueError`，且第一份文件已经写入。该场景确认路径边界检查在判断两处 media 是否相同之前执行；仍需现场挂载布局证据才能判定是否为本次根因。

现场取证至少保留：响应正文、文件名及大小、请求时间和 Pod、对应服务端异常链。运行日志入口见 [log-entrypoints.md](log-entrypoints.md)。
