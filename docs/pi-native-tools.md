# Pi 原生工具与 Docker 执行适配

日期：2026-11-23。适用于对话工作台；固定修复 benchmark 保留原有 `shell` 工具协议。

## 为什么改

原实现把 Pi 当作模型/工具循环，另写 `list_files/read_file/search/write_file/edit_file/delete_file/shell`。这便于接入原有 Python 执行层，但重复实现了 SDK 的读取与编辑行为，搜索只支持子串，读取还要导出整个工作区。

现在复用 Pi 1.5.2 的工具定义和行为，通过 SDK 的 operations 接口替换执行后端。限制代码执行位置，不必重新定义全部编码工具。

## 能力归属

| 工具 | 复用 Pi | 项目负责 |
| --- | --- | --- |
| `read` | 参数、offset/limit、文本输出截断 | 从容器读取单文件，UTF-8/大小/路径检查 |
| `write` | 写入接口、目录创建流程、文件修改队列 | 容器目录操作与原子文件替换 |
| `edit` | 多块替换、匹配检查、换行处理、diff | 容器文件读写，权限与大小限制 |
| `bash` | 参数、输出处理、退出码和错误结果 | 容器内执行、流式回传、超时上限和取消 |
| `ls` | 列表排序、目录标记、数量限制 | 容器 stat/readdir |
| `find` | 参数、结果格式与数量限制 | 容器 rg 枚举、minimatch glob 匹配 |
| `grep` | 参数 schema、工具描述和提示元数据、通用截断函数 | 覆盖 execute，在容器执行 rg 正则搜索 |

GrepOperations 不能替换 SDK 内部的宿主 rg，因此不能只传入该接口就声称搜索已隔离。find 先按容器中的 .gitignore 枚举文件，再进行 glob 匹配，保留小写模式忽略大小写、相对目录模式匹配嵌套路径的规则；grep 保持 rg 的 glob 行为，明确的正向 glob 可覆盖一般 ignore 规则，平台的凭证/生成目录排除规则始终优先。

模型循环、原生 Function Calling 和 SDK 编辑算法属于 Pi。Docker 执行适配、权限和生命周期、持久化事件、验证和事务交付属于本项目。

## 执行链路

```text
用户请求 + 已提交会话 + 当前项目版本
  → Python Worker
  → Node/Pi 原生工具
  → JSONL operation（操作 ID、操作名、参数）
  → Python DockerOperations（模式、路径、大小校验）
  → Docker 内固定文件程序 / Bash / rg
  → operation_output（命令增量）+ tool_result
  → Pi 继续模型与工具循环
  → 独立验证、清理、事务发布
```

`native_tools.mjs` 创建原生工具定义并显式注入 operations。默认宿主工具自动注册仍关闭，但注册的已经是带 Docker 后端的原生定义。Node 在受信任控制侧，候选代码在容器；不能宣称整个 Pi 运行于容器内。

Python 的 `container_fs.py` 是由控制端读取并用 `python -I` 在容器执行的固定程序，不导入项目代码。读取不再调用 export_tree 导出整个项目；项目交付时仍完整验证快照。

## 权限、取消、事件

- Plan 只注册 read/ls/find/grep；Python 再次拒绝 write/mkdir/bash。未知操作不执行。
- 文件工具只接受 /workspace 内的普通文件/目录，检查相对路径和敏感文件规则，通过目录描述符及 O_NOFOLLOW 拒绝链接。
- Shell 在非 root、禁网、只读根文件系统的任务容器内运行。文件工具路径规则不是对任意 Bash 语义的静态约束；Bash 的边界是 Docker，正式导出还有独立检查。
- JSONL 有消息大小上限、白名单和取消检查。命令输出通过 operation_output 回送 SDK，同时保留 tool.output 持久化事件。
- tool.started/tool.finished 保留原生工具名称、结果和 edit diff；SDK 最终文本仍需经过 Worker 验证和提交才能进入正式对话。
- 调用预算、Token usage、任务与命令超时继续生效。输出回传期间取消会终止容器，避免 Node 已退出但 Shell 仍运行。
- grep 将匹配行与上下文分开计数，保留正文中的路径字符串；长单行先解析再截断展示，避免将有匹配误报为无结果。
- 长命令输出有传输上限，截断会显式标记；不向模型提供无法访问的控制端临时日志路径。需要更多输出时应缩小命令输出范围重跑。

## 保留的产品边界

仍是可信本地操作者、单 Worker、UTF-8 文本项目；每文件 256 KiB、最多 256 文件、总计 2 MiB。Pi 的图片读取接口不等于本产品已经支持图片导入、模型视觉输入和二进制版本交付。禁网与预装依赖策略未改变。

跨轮历史依旧从平台已提交数据重建；没有添加 Pi 持久分支恢复、任意插件加载或中途追加消息。不改变 SQLite 数据格式，不修改已有项目数据。

## 验证

测试使用真实 Pi SDK、确定性本地 HTTP Provider 和真实 Docker，覆盖多块编辑、分段读取、diff、正则搜索、glob、原生工具 schema、Plan 双层权限、宿主路径/链接拒绝、大文本传输、预算、命令流式输出与取消。完整套件还覆盖 Worker 取消回滚、独立验证和旧 benchmark。最终在原项目目录执行：102 项测试及 10 项子测试通过，Ruff、格式和 Node 语法检查通过；有一条现有的 Starlette/httpx 弃用提示。见 [测试输出](evidence/pi-native-tools/pytest.txt) 与 [检查摘要](evidence/pi-native-tools/checks.json)。

真实模型验收使用独立临时数据目录及 DeepSeek：创建文本统计项目、连续修改、Plan 只读分析、写入临时文件后取消。两轮代码独立验证通过；Plan 和取消不发布新版本。成功的三轮共 16 次模型调用，未将取消轮调用计入该数字。详见 [验收摘要](evidence/pi-native-tools/real-provider.json)。

```bash
npm ci
npm run check:agent
RUN_DOCKER_TESTS=1 uv run --locked pytest -q
uv run --locked ruff check src tests scripts
uv run --locked ruff format --check src tests scripts
# 独立测试数据目录启动 API 与 Worker 后：
uv run --locked python scripts/conversation_acceptance.py --url http://127.0.0.1:58123
```

## 面试介绍

> 我复用了 Pi 的原生工具协议和读取、编辑等处理逻辑，通过 operations 适配层将文件访问和命令执行接入任务级 Docker。对于无法通过 operations 替换宿主执行的 grep，我保留 SDK schema、覆盖执行入口。项目主要负责权限校验、跨进程通信、取消与资源回收，以及验证和版本交付，避免重复实现 SDK 已成熟的编码能力。
