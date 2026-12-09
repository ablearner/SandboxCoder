# SandboxCoder

一个可以连续对话、读写项目文件、运行命令并交付修改的本地 Coding Agent 产品。提供中文 Web 工作台和 CLI，共用持久化项目、会话和版本记录。以 Claude Code / Codex 的日常编码流程为交互目标，当前实现的是 **Linux 单机本地工作台**，不是它们的完整功能复刻。

基于 Pi Coding Agent SDK 1.5.2 的会话与工具循环，加入 FastAPI 服务、独立 Worker、SQLite WAL、原生模型函数调用、Docker 执行隔离和事务化工作区发布。原来的 10 个修复评测样例保留在 `/benchmarks`。

![SandboxCoder 对话工作台](docs/evidence/product/workbench.png)

## 能做什么

- **创建或导入项目**：网页上传 ZIP，CLI 导入目录；在项目副本上工作，原目录保持不变。
- **持续对话**：创建多个会话，连续提出需求、追问或修改；刷新、重启后保留消息和文件。历史上下文有界，超限时明确告知模型旧内容已省略。
- **实际编码**：复用 Pi 原生 read/edit/write/bash/ls/find 工具，支持分段阅读、多块替换与 diff；grep 保留原生参数并在容器中执行正则搜索；支持多文件项目及 Python / Node.js 内置依赖。
- **Code / Plan**：Code 执行修改；Plan 只开放 read/ls/find/grep，由服务端工具层限制写入和命令执行。
- **查看过程**：SSE 推送进度、工具执行和命令输出；断线可按事件游标续接。Pi 文本增量写入执行记录，最终回复在验证和提交后进入对话。
- **交付和回退**：浏览/编辑文件、查看 diff、下载补丁、导出 ZIP、恢复旧版本。直接编辑和回退采用版本检查，避免覆盖其他操作。
- **验证结果**：配置测试命令后，在全新容器加载候选文件并运行测试。执行完成与测试通过分别展示；测试失败仍保存修改，便于继续修复。
- **停止和恢复**：同项目一次只执行一轮；取消、Worker 中断、清理失败均不发布部分文件。启动时回收本安装实例的遗留容器。

## 快速开始

需要 Linux、Python 3.11+、Node.js 22.19+ / npm、Docker Engine、Git 和 uv；当前用户须能执行 `docker info`。

```bash
uv sync --locked --extra dev
npm ci
docker build -f Dockerfile.sandbox -t sandboxcoder-python:local .
cp -n .env.example .env
chmod 600 .env
```

在 `.env` 设置 `SANDBOXCODER_API_KEY`、`SANDBOXCODER_BASE_URL` 和 `SANDBOXCODER_MODEL`。当前机器已配置过 Key，不要覆盖已有 `.env`。对话和评测都通过 Pi 使用兼容 Chat Completions 的原生 function calling 与 SSE；Provider 必须返回有效 usage。DeepSeek 请求关闭 thinking。npm 锁定 Pi 1.5.2 和 Node 22.22.2，Worker 优先使用项目安装的 Node；无需将 Key 放入执行容器。

分别在两个终端启动：

```bash
uv run --locked sandboxcoder serve --port 58100
```

```bash
uv run --locked sandboxcoder worker
```

打开 <http://127.0.0.1:58100>，新建项目并输入需求，例如：

> 创建一个纯标准库的 Python 文本统计 CLI，支持字符数、词数和非空行数，添加 unittest 测试和 README，并执行测试。

随后继续说“增加 JSON 输出”“解释一下现在的实现”或“修复刚才测试中的边界情况”。项目设置可填写 `python -m unittest discover -s tests -v` 作为服务端验证命令。建议先使用小型、自包含的标准库项目。

通过 `uv run --locked sandboxcoder doctor` 检查 Docker、镜像和 Key 是否配置。应用仅监听 `127.0.0.1`，无登录系统；远程机器请使用 SSH 端口转发。它是本地工具，不应直接作为公网多用户服务部署。

## CLI

```bash
# 导入副本，输出 project_id；自动跳过常见凭据、依赖、缓存、链接及二进制文件
uv run --locked sandboxcoder import /path/to/project --name my-project \
  --test-command 'python -m unittest discover -s tests -v'

uv run --locked sandboxcoder projects
uv run --locked sandboxcoder chat --project PROJECT_ID

# 一次性需求；命令打印 session_id，之后可以续聊
uv run --locked sandboxcoder chat --project PROJECT_ID -m '阅读代码并补充边界测试'
uv run --locked sandboxcoder chat --session SESSION_ID --mode plan -m '解释当前结构'

# 导出到一个尚不存在的目录，拒绝覆盖已有目录
uv run --locked sandboxcoder export PROJECT_ID /path/to/new-export
```

CLI 客户端命令支持 `--url http://127.0.0.1:58100`。交互模式使用 `/plan`、`/code`、`/exit`；执行期间 Ctrl+C 请求取消当前轮。

## 后端设计

```mermaid
flowchart LR
  Web[Web 工作台] --> API[FastAPI + SSE]
  CLI[CLI] --> API
  API --> DB[(SQLite WAL\n项目/版本/会话/消息/任务/事件)]
  DB --> Worker[独立 Worker\n事务领取 + 文件锁]
  Worker --> Agent[Pi Coding Agent SDK\n独立 Node 进程 + 原生函数调用]
  Agent --> Model[模型 API\nKey 仅在控制端]
  Agent --> Sandbox[一次性 Docker\n项目副本 + 编码工具]
  Sandbox --> Snapshot[有界文本快照 + diff]
  Snapshot --> Verify[全新验证容器]
  Verify --> Commit[清理后事务提交\n文件版本 + 回复 + 终态]
  Commit --> DB
```

- 提交用户消息和任务、发布回复和工作区版本分别采用 SQLite `BEGIN IMMEDIATE` 事务。
- 同项目活跃任务互斥，跨会话也不能并发覆盖；手动编辑/恢复使用 `expected_revision`。
- 任务生命周期：`queued → preparing → running → verifying → succeeded/failed/cancelled`。测试状态独立于任务终态。
- Worker 与 API 分进程。文件锁限制一个 Worker；取消标志持久化；SIGKILL 恢复只清理带本安装标识的容器。
- 每个沙箱非 root、禁网、只读根目录、tmpfs 工作区、CPU/内存/PID 限制；不挂载宿主项目、Docker socket 或 Key。
- 文件传输通过固定程序和有界文本快照；检查相对路径、链接、单文件及总体大小，不在宿主执行候选代码。
- Python 与 Pi 通过有界 JSONL 双向通信；管道写入可被取消，父进程退出会终止 Pi。默认宿主工具、扩展和项目资源自动发现关闭，对话工具复用 Pi 原生定义与 operations 扩展，文件与命令操作经过 Python 校验并转发至 Docker；grep 单独覆盖执行入口，避免宿主 rg。
- Pi 每轮使用内存会话，从已提交消息和当前版本重建上下文；轨迹仅作审计，不作为第二份权威会话数据库。跨轮仍沿用最近 40 条 / 24,000 字符限制，轮内支持 Pi 上下文压缩，尚未实现跨轮 Pi 分支恢复和中途追加需求。
- SSE 使用持久化事件 ID、`Last-Event-ID` 和 `after`，重连后可以继续读取。

## 当前边界

- 一个可信本地操作者、单 Worker；未实现公网多租户、组织权限、计费、分布式调度、IDE 插件和 MCP。
- 每项目最多 256 个 UTF-8 文本文件、每文件 256 KiB、合计 2 MiB；导入 ZIP 最多 4 MiB。二进制资产、符号链接和完整 Git 历史不导入。
- 禁止沙箱联网，不支持运行时安装第三方依赖；镜像提供 Python、Node.js、Git、ripgrep，未安装 npm。需要其他依赖时应预先制作受信任镜像。
- 常见凭据文件按名称排除；不能自动识别普通源文件内嵌的全部秘密，导入前应检查项目内容。
- 容器隔离不是虚拟机隔离；不定位为面向公网攻击者的任意代码执行服务。
- 通用项目的测试可以被 Agent 编辑，测试通过只表示配置命令返回成功。旧 `/benchmarks` 使用独立行为检查，二者证据含义不同。
- 对话默认 600 秒、40 步、累计 150,000 usage tokens；单命令默认 20 秒。长输出和历史有上限，可查看 `.env.example` 调整任务额度。

## 验证与文档

```bash
npm run check:agent
RUN_DOCKER_TESTS=1 uv run --locked pytest -q
uv run --locked ruff check src tests scripts/conversation_acceptance.py
uv run --locked ruff format --check src tests scripts/conversation_acceptance.py

# 真实模型验收会消耗 API 额度；先启动 API 和 Worker
uv run --locked python scripts/conversation_acceptance.py --url http://127.0.0.1:58100

# 浏览器验收：需 Playwright Chromium 及其系统依赖
BASE_URL=http://127.0.0.1:58100 node scripts/workbench_smoke.mjs --mutate
```

设计与计划在 [spec](docs/superpowers/specs/2026-11-14-conversational-product-design.md) 和 [plan](docs/superpowers/plans/2026-11-14-conversational-product.md)。旧评测的接口与验收见 [benchmark-platform](docs/benchmark-platform.md)、[acceptance](docs/acceptance.md)；新版产品验证记录见 [product-acceptance](docs/product-acceptance.md)。面试讲解见 [interview](docs/interview.md)。保留 `.data` 即保留历史；不要在 Worker 运行时删除该目录。

原生工具适配、能力归属与最新验证见 [Pi 原生工具与 Docker 执行适配](docs/pi-native-tools.md)。

Pi 迁移范围、验收条件与结果见 [Pi migration](docs/pi-migration.md)。本项目当前按源码检出运行（`uv sync` + 仓库根目录 `npm ci`）；单独安装 Python wheel 不包含 Node 依赖。
