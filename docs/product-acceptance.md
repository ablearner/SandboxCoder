# 0.2 对话产品验收

验证日期：2026-11-14。验证目录为隔离工作树 `SandboxCoder-conversation`，API 使用 `127.0.0.1:58102` 和独立 `.data`；最终交付再合并到原目录。下列数字只代表本次验收，不是泛化任务成功率或生产负载指标。

## 自动化与镜像

- Docker 开启的完整测试：**83 passed，10 subtests passed**，覆盖旧评测和新增项目/会话/修订/工具/Worker/HTTP/CLI。
- 镜像：`sha256:ddee40f5b5eeab82e70c5f6c6cb1d80fc9c21e002d8acc12bd07ca679fa3df64`。
- 镜像实际提供 Python、Node.js 20.19.2、Git、ripgrep；保留非 root、禁网、只读根目录、tmpfs 和资源限制。未安装 npm。
- 新增回归包括多文件快照、ZIP 穿越/重复项/凭据过滤、取消与清理优先级、失效版本检查、Plan 写入拦截、无动态源代码读取的快照程序及 SSE 游标续接。

测试日志：[pytest.txt](evidence/product/pytest.txt)。

## 真实 Python 多轮

使用当前配置的 `deepseek-flash`，通过 HTTP API、真实 Worker、真实 Docker 和模型原生函数调用完成，没有 fixture agent。

1. 从空项目生成文本统计核心模块、CLI、unittest 和 README；全新验证容器执行测试通过。
2. 同会话新增 `nonempty_lines`，保留之前三个字段，补充测试并更新文档；全新验证容器再次通过，项目从修订 1 更新到 2。
3. Plan 模式实际读取项目文件后给出批处理入口方案；检查存在成功 `read_file` 事件、文件变化为空、修订仍为 2。
4. 另一轮实际写入 `cancelled.txt` 后请求取消；终态为 cancelled、cleanup 为 clean，修订仍为 2，没有发布临时文件。

前三轮共 **30 次真实 API 调用、100,242 累计 usage tokens**，取消轮单独记录。数据见 [live.json](evidence/product/live.json)。

## 重启与 CLI

- 停止并重新启动 API 和 Worker，然后通过 CLI 的 `--session` 接回原会话。
- 模型实际读取 `textstats.py`，正确回答约定的项目名“松果统计器”和四个返回字段，其中包括第二轮新增的 `nonempty_lines`。
- 该续聊使用 3 次真实 API 调用，任务成功、修订未变、清理完成。另通过标准输入实际执行交互 CLI 的 `/plan → 提问 → /exit`，成功读取文件后退出。
- CLI 目录导入、导出到新目录已实际执行；自动化测试验证已有导出目录不能被覆盖。

## 真实 Node 修复

使用 CLI 导入标准库 Node 项目，在项目副本中注入 `add(a,b)` 返回 `a-b` 的缺陷，再要求 Agent 先运行测试、定位并修复。

- 初次 `node test.js` 实际失败：`AssertionError: -1 !== 5`。
- Agent 仅修改 `math.js`，将减法改回加法；原目录和项目中的测试文件不变。
- 再次执行测试成功，独立验证容器又执行一次并通过。
- **7 次真实 API 调用、11,424 累计 usage tokens**。证据包含初次失败输出、修复后输出和镜像 ID：[node-cli.json](evidence/product/node-cli.json)。

## Web 与评审

Playwright 操作真实 API，覆盖项目创建、ZIP 导入（凭据文件被跳过）、文件保存、刷新后恢复、测试命令配置、版本恢复、会话切换、导出，以及真实 Plan 消息发送和工具轨迹显示。成功 Python 任务的文件变化、补丁和验证结果另行检查。

独立评审发现并修复：取消/失败在文件校验前被阻断、过期删除未返回冲突、会话读取跨事务、常见凭据文件漏过滤。界面并发回归检查未保存编辑保护、迟到请求响应和运行中查看历史；最终结果见 [browser.json](evidence/product/browser.json)，独立复审确认无剩余阻塞项，修复记录见 [reviews/product.md](reviews/product.md)。

## 真实失败推动的修正

保留开发中失败记录，不将后续成功描述成第一次运行即成功：

- 文本 JSON 协议出现多个对象、重复转义；改为声明原生函数工具，并在服务端校验动作。
- 单函数包装仍出现模型直接调用具体工具名；改为逐一声明实际工具函数。
- 原 60k 累计 usage 额度让正常多轮修改在结束前失败；默认调为 150k，仍受 40 步和 600 秒上限限制。
- Docker 归档 API 未包含当前 tmpfs 文件，改为容器内固定程序读取受限文件描述符。
- 动态 `inspect.getsource` 在运行期间修改控制端源码时失效；改为固定快照程序和显式过滤常量，并补回归。
- 依赖下载遭遇 HTTP 502；Dockerfile 使用 HTTPS 软件源重试，最终镜像构建成功。

## 证据边界

这是单机本地对话编码产品，不是公网多租户服务，也没有宣称达到 Claude Code/Codex 的全部能力。通用项目测试由用户或 Agent 提供，可被修改；通过只说明验证命令成功，不等价于外部隐藏评测正确性。模型输出只通过最终文件/实际工具和测试结果佐证。旧固定评测的 10/10 成绩单独保留在 [acceptance.md](acceptance.md)。

## 原目录交付验证

已快进合并至 `/home/myc/SandboxCoder` 的 `feat/initial-platform` 分支并启动 API/Worker，入口 `http://127.0.0.1:58100`。升级前备份数据库，升级后逐字段核对原有 **24 条任务记录保持不变**，10 个评测样例仍可访问。

原目录新建“示例 · 松果统计器”项目，再经真实 CLI/模型完成 README 修改：6 次 API 调用，只改 README，6 个项目测试及独立验证全部通过，结束后本安装拥有的沙箱数为 0。原端口的桌面/移动端工作台浏览器检查通过。证据：[integration.json](evidence/product/integration.json)。
