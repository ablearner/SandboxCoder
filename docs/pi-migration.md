# Pi Agent migration

> 2026-11-23 更新：对话路径已改为 Pi 原生工具 + Docker operations，见 [最新适配说明](pi-native-tools.md)。下文保留首次迁移的设计与历史验收；“仅自定义代理工具”等表述描述的是首次迁移版本。

Approved direction: replace mini-SWE-agent with Pi Coding Agent SDK, retaining Python's service, Docker execution, independent verification and transactional project publication.

## Design

The Python Worker owns task deadlines, cancellation, budgets, Docker containers and publication. A per-turn Node process embeds a pinned Pi Coding Agent SDK. JSONL carries initialization, tool requests/results, streamed events and the final result. Only custom proxy tools are registered: no host filesystem/shell tools or automatic project extensions. API credentials are passed over stdin, never argv or the execution-container environment. Closing the parent pipe terminates the runner.

Both conversation and benchmark paths use Pi. Python remains authoritative for public task states; `Submitted` is retained only as the existing internal successful-run result contract. Failed/aborted runs never publish candidate files. Pi completes before independent verification starts.

Start each turn with an in-memory Pi session reconstructed from committed application messages and the current project revision. Persist the current turn's Pi trajectory as an artifact, not a second authoritative conversation database. This prevents cancelled tools from silently becoming next-turn history. Pi handles compression within a run; cross-turn context remains bounded by the existing application policy in this migration. Persistent Pi branch/replay and mid-run user steering are outside scope.

Keep native function-call messages throughout Pi's loop. Enforce plan mode both in tool registration and Python dispatch. Enforce per-run model-call, token and wall-clock budgets; abort execution before dispatching tools after budget exhaustion. Record model usage and stream text deltas through existing task events. Never interpret `agent_end` or text output alone as task success.

## Implementation and verification plan

- [x] Add a real local OpenAI-compatible streaming test server and failing integration cases for the Pi runner: tool round trips, Unicode, no host tools, errors, limits, cancellation and credential redaction.
- [x] Install pinned Pi/Node dependencies and implement the Node SDK runner plus bounded Python JSONL bridge. Test real SDK/provider protocol, without calling a paid provider.
- [x] Replace conversation and benchmark adapters and remove mini-SWE-agent imports and dependency. Preserve read-only mode, trajectory artifacts and existing Worker result contracts.
- [x] Exercise Docker integration and all existing regression tests; verify tools remain inside Docker and cancelled candidate files are not published.
- [x] Update startup instructions, CI and third-party notices. Run lint/format, Node checks and install reproducibility checks.
- [x] Run real DeepSeek HTTP → Worker → Pi → Docker → verification acceptance for multi-turn chat, Plan, cancellation and benchmark tasks. Save redacted results and document exact limits.

## Acceptance criteria

No runtime path imports mini-SWE-agent. Both entry points invoke the actual Pi SDK. All default tools/resource discovery are disabled. Model credentials remain on the trusted control side. Invalid provider responses, runner crashes, cancellation and exhausted budgets produce terminal failure/cancel without publishing changes. Tests and real-provider results are reported separately.

## 验收结果（2026-11-16，Asia/Shanghai）

迁移完成。对话与固定修复评测均使用 `@earendil-works/pi-coding-agent@1.5.2`；运行 Node 锁定为 22.22.2。`src`、`tests`、Python 依赖与锁文件不再引用 mini-SWE-agent。没有改变已有数据库格式或项目数据。

| 验证 | 结果 | 证据 |
| --- | --- | --- |
| 完整回归，含 Docker 与真实 Pi SDK/本机模拟 Provider | 95 passed，10 subtests passed | [pytest.txt](evidence/pi/pytest.txt) |
| DeepSeek 固定修复评测 | 10/10 成功，30 次 API 调用，44 项行为检查通过，修复/验证容器独立 | [benchmark.json](evidence/pi/benchmark.json) |
| DeepSeek 多轮会话 | 创建项目、继续修改、只读 Plan 三轮成功，共 14 次 API 调用；另测写入后取消且未发布 | [conversation.json](evidence/pi/conversation.json) |
| 浏览器真实对话与交互 | 最终一轮 Plan 成功（3 次 API 调用），文件/修订/导入导出/草稿/导航检查通过，无页面错误 | [browser.json](evidence/pi/browser.json) |
| 安装与静态检查 | npm ci、uv lock --check --offline、Ruff、格式、Node 语法和 diff 检查通过 | [summary.json](evidence/pi/summary.json) |
| 容器清理 | 本次隔离验收实例遗留容器 0 个 | [summary.json](evidence/pi/summary.json) |

上表中的 API 调用数来自相应成功任务，未包含取消请求及浏览器脚本调试时的额外调用，不应视为本次账户总消耗。测试使用现有 `.env`，凭证未写入证据。原始运行数据保留在被忽略的 `.data/pi-migration-validation/`；对外证据只保留必要字段。历史 mini-SWE-agent 成绩未改写成 Pi 成绩。

新测试覆盖原生工具往返、Unicode、Plan 工具集合、未注册宿主工具拒绝、401 脱敏、调用次数与 token 限额、无效/缺失/不一致 usage、预算恰好耗尽后禁止执行工具、等待 HTTP 和阻塞 stdin 时取消/超时、父管道关闭后终止 Node。代码复核发现的 stdin 阻塞和 usage 归一化绕过问题已修复并加入回归。

浏览器验收修正了原脚本两个时序假设：等待版本恢复真正清空编辑器，再断言；等待会话加载完成，再检查迟到保存响应是否影响另一项目。没有通过放宽业务断言来绕过失败。

复现（仓库根目录）：

```bash
npm ci
uv sync --locked --extra dev
npm run check:agent
RUN_DOCKER_TESTS=1 uv run --locked pytest -q
uv run --locked ruff check src tests scripts
uv run --locked ruff format --check src tests scripts
# 启动同一个数据目录的 API/Worker 后执行，以下命令会消费模型额度
uv run --locked python scripts/conversation_acceptance.py --url http://127.0.0.1:58100
uv run --locked python scripts/acceptance.py live --url http://127.0.0.1:58100
BASE_URL=http://127.0.0.1:58100 node_modules/node/bin/node scripts/workbench_smoke.mjs --mutate --run-turn
```

浏览器需要 `npx playwright install --with-deps chromium` 提供的系统依赖。本机验收将缺少的 libnspr4/libnss3 解压到 `/tmp/sandboxcoder-browser-libs`，并通过 `LD_LIBRARY_PATH` 提供给 Chromium，未修改系统库。`npm ci` 在本机系统 Node 20 下有 engine 警告但成功；实际 SDK 使用项目安装的 Node 22.22.2，CI 同样指定 Node 22.22.2。pytest 留有一项既有 Starlette/httpx 弃用警告。

## 当前边界

- Pi 提供会话内模型/工具循环和上下文压缩。每轮内存会话仍从应用已提交消息重建，跨轮最近 40 条/24,000 字符；本次没有实现 Pi 持久分支恢复、中途追加需求，也未把自动压缩压力测试计为已完成验收。
- SDK 位于受信任控制进程。模型可见工具均经 Python 进入 Docker；这不意味着 Node 进程本身运行在 Docker 中。默认宿主工具、扩展、项目指令与 skills 自动发现关闭。
- 当前适配 OpenAI-compatible Chat Completions、SSE、原生工具调用及有效 usage。实际验证的云 Provider 为 DeepSeek，其他 Provider 未宣称实测通过。Provider 最后一次请求可能跨预算；本地检查阻止后续工具和请求，不能保证云端停止计费。
- 文本增量显示在执行记录中；最终回复仍在验证和事务提交之后进入消息列表。小型评测与本地工作台验收不等同于大型仓库效果或公网多租户上线验收。
- 使用源码检出部署，需要根目录 npm 依赖；单独安装 Python wheel 不包含 Node 依赖。本次完成本地验证，未执行 GitHub 推送或远端 CI。
