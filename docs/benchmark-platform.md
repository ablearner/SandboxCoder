# SandboxCoder

面向 Python 修复任务的 Coding Agent 平台：选择任务，模型在 Docker 沙箱内读写代码、运行测试，服务端导出补丁，在全新容器内重新应用并验证，保留执行轨迹与结果。

基于 **Pi Coding Agent SDK 1.5.2**，通过 Python/Node JSONL 桥接任务服务、Docker 工具、持久化、取消恢复和独立验证。适合作为 Coding Agent / AI 应用后端的面试演示项目。

当前范围：**Linux 单机、可信本地操作者、固定 10 个 Python 修复样例**。API 仅监听 `127.0.0.1`。这里的“完成”指这一范围内的产品闭环；没有实现公网多租户、任意 GitHub 仓库导入或 SWE-bench 评测。

## 已实现

- 浏览器选择任务，查看状态和增量事件，取消、重试、下载补丁/结果/轨迹/验证日志。
- FastAPI 与 Worker 分进程；SQLite WAL 持久化任务和事件，事务领取、幂等提交、队列上限。
- Pi 使用兼容 Chat Completions 的原生工具调用和流式远端模型；命令只进入任务容器，API Key 留在控制端。
- 每任务独立修复容器和验证容器；固定镜像、非 root、禁网、只读根目录、资源限制，无宿主目录和 Docker socket 挂载。
- 有界命令输出、命令和任务超时、步数/累计 token 检查；运行中取消会撤销模型请求并销毁容器。
- 只允许导出 `source.py`，拒绝测试修改、额外文件、符号链接和超大文件；生成可由 `git apply` 应用的补丁。
- 全新容器重放补丁，运行控制端注入的原始测试，并由控制端比对 44 项行为检查的返回值。
- Worker 文件锁防止重复消费；SIGKILL 后启动恢复，记录中断失败并清理本安装实例的遗留容器。

## 快速启动

要求 Linux、Python 3.11+、Node.js 22.19+ / npm、Git、Docker Engine 和 `uv`；当前用户能够执行 `docker info`。所有命令在项目根目录运行。

```bash
uv sync --locked --extra dev
npm ci
docker build -f Dockerfile.sandbox -t sandboxcoder-python:local .
cp -n .env.example .env
chmod 600 .env
```

编辑 `.env` 中的 `SANDBOXCODER_API_KEY`、`SANDBOXCODER_BASE_URL`、`SANDBOXCODER_MODEL`。模型须支持原生 function calling、SSE 以及完整有效的 usage。当前机器已按授权从 Research-Copilot 复制了所需配置，**不要覆盖已有 `.env`**。

```bash
uv run --locked sandboxcoder doctor
```

分别在两个终端启动：

```bash
# 终端 1：页面与 API
uv run --locked sandboxcoder serve --port 58100
```

```bash
# 终端 2：单 Worker
uv run --locked sandboxcoder worker
```

打开 <http://127.0.0.1:58100/benchmarks>，选择样例并点击 **Run case**。远程机器可用 SSH 本地端口转发访问；应用没有身份认证，不应直接暴露到公网。

使用 Ctrl+C 停止。Worker 收到 SIGTERM/SIGINT 后停止当前任务并清理容器；强制终止时在下一次 Worker 启动时回收。服务重启保留 `.data` 即可保留任务；不要在 Worker 运行期间删除该目录，否则会丢失安装标识和清理依据。

## 架构

```mermaid
flowchart LR
    UI[浏览器] --> API[FastAPI]
    API --> DB[(SQLite WAL\n任务与事件)]
    DB --> W[独立单 Worker]
    W --> A[Pi Coding Agent SDK\nNode 进程与 Python 工具代理]
    A --> LLM[远端模型 API]
    A --> R[修复 Docker\nsource + public tests]
    R --> P[受限 source.py 补丁]
    P --> V[全新验证 Docker\n原始基线 + git apply + 测试]
    V --> O[控制端核对行为返回值]
    O --> DB
    W --> F[本地轨迹与产物]
    F --> API
```

状态主线：`queued → preparing → running → verifying → succeeded / failed`。
排队取消直接进入 `cancelled`；运行中取消先持久化请求，由 Worker 终止执行和清理后落终态。
任务完成与状态事件写入同一事务；清理状态单独记录，清理失败不能报告成功。

`BEGIN IMMEDIATE` 保护领取和取消等写操作。进程文件锁限制同一数据目录只有一个 Worker。
中断任务不自动重跑，避免重复产生模型费用；重试创建新 task ID，保留前次证据。
结果下载以数据库为准，避免崩溃恢复或排队取消时依赖不存在的结果文件。

## 沙箱与验证边界

| 控制项 | 实现 |
| --- | --- |
| 身份与权限 | UID/GID 10001、capabilities 全部移除、no-new-privileges |
| 网络与挂载 | network=none；没有宿主目录、凭证或 Docker socket 挂载 |
| 文件系统 | 只读根；workspace 128 MiB、tmp 32 MiB、checks 8 MiB 的 tmpfs |
| 资源 | 1 CPU、512 MiB 内存、内存交换总限 512 MiB、64 PID、init 回收子进程 |
| 超时 | 命令默认 20 秒、任务默认 180 秒；到期销毁整个任务容器 |
| 模型 | 默认 15 步、累计 usage 12,000 tokens 检查；单次请求 45 秒 HTTP 超时 |
| 输出 | 每命令保存前 32,000 字节并标记截断，同时继续排空管道 |
| 清理 | 安装 ID + task ID + phase 标签，仅操作自身容器，清理后复查 |

验证过程使用运行开始时解析的同一个镜像 ID。测试文件由控制端以固定程序写入 `/checks`，归 root 所有且不可被运行用户修改；模型在修复阶段看不到私有测试和参考解。Docker 的 archive 接口不支持这里的只读根文件系统写入，因此输入通过固定 Python 程序写入 tmpfs，只有测试目录的写入使用 root。

候选代码可以影响所在 Python 进程的 `unittest` 和 stdout，因此通过条件还包括**控制端对 JSON 返回值的核对**，期望值留在控制端。回归测试覆盖断言替换、伪造成功输出、提前退出、测试修改、符号链接等问题。有限测试不能证明任意程序正确，也不能防止所有针对公开样例的硬编码。

Docker 共享宿主内核，执行层不是 VM 级安全边界；本项目不接受公网任意不可信代码。未来扩展到该场景应引入独立执行节点和更强隔离。Token 预算按提供方返回的 usage 累计检查，最后一次请求可能跨过预算；取消 HTTP 也不能保证提供方停止计费。

## API

| 方法与路径 | 用途 |
| --- | --- |
| `GET /health` | API 存活；不表示 Worker 在线 |
| `GET /api/cases` | 公开任务说明，不含参考解和私有测试 |
| `POST /api/tasks` | `{"case_id":"slugify"}`；可带 `Idempotency-Key` |
| `GET /api/tasks` | 最近任务，最多 100 条 |
| `GET /api/tasks/{id}` | 状态、结果、错误、清理状态 |
| `POST /api/tasks/{id}/cancel` | 持久化取消请求 |
| `POST /api/tasks/{id}/retry` | 终态任务以新 ID 重试 |
| `GET /api/tasks/{id}/events?after=0` | 游标分页事件，每页最多 500 条 |
| `GET /api/tasks/{id}/artifacts/{name}` | `patch.diff`、`result.json`、`trajectory.json`、`verification.txt` |

重复幂等键与相同 case 返回已有任务，不同 case 返回 409；等待队列最多 100 个任务。失败阶段没有生成的产物返回 404。API 校验本地 Host 和有 Origin 的写请求来源，页面动态文本不使用 HTML 注入。

## 验证与复现

```bash
# 不调用模型 API；Docker 测试显式跳过
uv run --locked pytest -q

# 真实 Docker：隔离、超时、取消、SIGKILL 恢复、验证防绕过
RUN_DOCKER_TESTS=1 uv run --locked pytest -q

# 10 个基线应失败，10 个参考修复应通过，不调用模型
uv run --locked python scripts/acceptance.py catalog

# 启动 API 和 Worker 后执行；会真实调用模型并消耗 API 额度
uv run --locked python scripts/acceptance.py live

# 真实任务已有一次模型响应后取消，并核对清理与结果下载
uv run --locked python scripts/acceptance.py cancel

# 浏览器只读验收；需要至少一个成功任务
npm ci
npx playwright install --with-deps chromium
npm run test:browser
# 也可由浏览器提交一个真实任务并等待成功（消耗 API 额度）
npm run test:browser -- --run-case
```

报告生成在 `.data/acceptance/`。当前 Pi 验收见 [迁移报告](pi-migration.md)；以下旧成绩来自迁移前的历史版本。可公开的本次实测结果见 [验收报告](docs/acceptance.md) 和 [JSON 证据](docs/evidence/live.json)。本次最终 10 个模型任务全部成功，包含 32 次 HTTP 200 模型响应、44 项行为检查；这是小型固定样例的流程验收，不能当作真实仓库修复率或 SWE-bench 分数。

GitHub Actions 配置提供无密钥的 lint、Docker 测试和样例验证；本地验证结果不代表远端 CI 已执行。

## 代码导航

- `store.py` / `api.py`：事务、状态机、幂等、取消、事件和下载边界。
- `worker.py`：领取、基线快照、执行、验证、终态、清理与恢复。
- `runtime.py`：Docker 隔离策略、流式有界输出、文件与补丁策略。
- `agent.py` / `pi_bridge.py` / `pi/runner.mjs`：Pi SDK 会话、原生函数调用、有界进程通信与取消/预算控制。
- `verifier.py` / `checks.py`：新容器重放补丁与控制端行为核对。
- `catalog.py`：10 个固定小型任务；[面试讲解](docs/interview.md) 解释设计取舍与可演示故障。

依赖版本保存在 `uv.lock` 和 `package-lock.json`；前端没有框架依赖，Playwright 仅用于浏览器验收。`.env`、运行数据库、原始轨迹、浏览器截图及虚拟环境均被 Git 忽略。Pi 使用 MIT 许可，署名见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
