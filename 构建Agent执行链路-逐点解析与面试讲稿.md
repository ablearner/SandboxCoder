# 构建 Agent 执行链路：逐点解析与面试讲稿

> **历史版本说明（2026-11-23）**：本文记录的是改造前的自定义工具实现，`ChatEnvironment`、`read_file` 和子串搜索等说明不再代表当前代码。最新架构改为 Pi 原生工具 + Docker operations，阅读及面试请以 [最新适配文档](docs/pi-native-tools.md) 为准。

整理日期：2026-11-17。

本文解释简历中的以下描述：

> **构建 Agent 执行链路：** 基于 Pi Agent SDK 与原生 Function Calling 实现多轮编码，通过 Python/Node 双向通信将文件检索、编辑与 Shell 工具代理至 Docker；支持 Code/Plan 模式、流式执行事件及调用次数、Token 与超时控制。

每个技术点按“是什么、为什么、怎么做、面试怎么介绍”展开。内容依据当前源码与已有迁移验收记录。本次只读代码和编写文档，没有重新调用模型、启动容器或运行测试。

本文主要解释对话产品路径。固定修复 benchmark 也使用 Pi，但工具集合、输入形式和验证协议不应与聊天模式混为一谈。

## 一、先理解这一条在讲什么

用户提出“给项目增加一个接口”后，系统应让模型读取真实代码、选择修改位置、调用工具编辑文件、运行命令、根据输出继续处理，最后返回结果。

这条描述涉及三类职责：

| 层次 | 负责什么 | 当前主要实现 |
| --- | --- | --- |
| 模型与 Agent 循环 | 根据用户目标、历史和工具反馈决定下一步 | Pi Agent SDK + 模型 Provider |
| 应用控制 | 建立上下文、限定工具、传递请求和结果、取消、预算、事件、交付 | Python Worker + Node runner + JSONL bridge |
| 候选代码执行 | 在受限工作区内读写和运行代码 | Docker 沙箱及工具适配层 |

这里的核心贡献是将 SDK 的 Agent 循环接到受控的产品执行环境，明确模型建议如何成为实际操作，以及操作何时可以停止、验证与发布。

### 贯穿全文的例子

> 用户：“给这个 Python 项目增加一个 `/health` 接口，并补一个测试。”
>
> 下一轮：“把返回内容改成 `{"status":"ok"}`，保持其他接口不变。”

一轮内部可能发生多次模型请求：读文件、编辑、运行测试、再修改。跨轮则需要恢复当前项目版本与已经保存的对话。

```mermaid
flowchart TD
    U[用户需求与已保存会话] --> W[Python Worker]
    W --> C[当前项目版本与上下文]
    C --> P[Node 内的 Pi Agent SDK]
    P <--> L[模型 API：文本与原生工具调用]
    P -->|JSONL 工具请求| B[Python bridge：白名单与取消检查]
    B --> T[ChatEnvironment：工具参数与模式检查]
    T --> D[Docker 项目副本]
    D -->|文件内容、输出、返回码| T
    T -->|JSONL 工具结果| P
    P --> E[文本增量、模型用量等事件]
    E --> W
    P -->|本轮完成结果| W
    W --> V[导出候选文件、独立验证、清理与事务发布]
```

读取工具会先从容器导出受限文件快照，再在 Python 中完成列表、切片或文本匹配。图中的 Docker 代表候选文件与代码执行所在环境，不表示每一段字符串处理代码都在容器中。

---

## 二、基于 Pi Agent SDK

### 2.1 是什么

Pi Agent SDK 提供会话内的模型与工具循环。模型返回工具调用时，SDK 执行注册的工具回调、加入工具结果，再继续模型请求；模型给出最终回复时结束这一轮。

项目当前依赖锁定为：

- `@earendil-works/pi-coding-agent`：`1.5.2`。
- 项目本地 Node：`22.22.2`。

这里使用真实 SDK 的 `createAgentSession()`，不是仅在文档里借用 Pi 的名称。

### 2.2 为什么使用 SDK

模型调用、工具消息、流式事件、工具执行与上下文压缩有大量共同逻辑。使用 SDK 可以复用这一层，将项目工作集中在应用特有问题：

- 模型可以调用哪些工具？
- 工具在哪个环境执行？
- 如何连接已有 Python 后端和 Docker 管理层？
- 任务取消后是否还有子进程继续工作？
- 如何记录用量、进度，并发布正式代码版本？

选择 SDK 的合理表述是“复用 Agent 运行循环，自己实现受控执行和产品接入”，而不是声称所有循环逻辑均从零实现。

### 2.3 项目怎么做

`runner.mjs` 中：

1. 创建 `ModelRuntime`，注册项目配置的 OpenAI-compatible Provider。
2. 将 Python 提供的工具 Schema 转换为 Pi `customTools`。
3. 调用 `createAgentSession()` 创建会话。
4. 禁用内置工具，只注册自定义代理工具。
5. 关闭自动扩展、Skill、项目指令等资源发现，避免自动加载宿主环境能力。
6. 使用内存 SessionManager 和内存 SettingsManager。
7. 调用 `session.prompt()`，等待会话空闲。
8. 检查最后的助手消息正常结束且回复非空，再返回本轮结果。

关键配置示意：

```javascript
createAgentSession({
  noTools: 'builtin',
  customTools,
  tools: customTools.map(tool => tool.name),
  sessionManager: SessionManager.inMemory(process.cwd()),
  // 其他模型、资源加载和设置参数见实际源码
});
```

Node runner 是受信任控制进程，运行于宿主机上的临时目录中；它本身没有被放进 Docker。模型可见工具不使用宿主文件或 Shell 工具，这是通过注册范围和代理设计落实的，不是通过一句提示词完成的。

空目录和受限环境变量可以减少意外加载宿主配置，但不等价于对 Node 进程实施操作系统级隔离。SDK 依赖属于控制面的信任范围。

代码：[package.json](package.json)、[runner.mjs](src/sandboxcoder/pi/runner.mjs)。

### 2.4 面试怎么介绍

> 我用 Pi Agent SDK 复用模型与工具的交互循环，但没有开放它的默认宿主工具。我只注册自定义工具回调，把调用转交给 Python，再进入 Docker 工作区。SDK 负责推进本轮推理和工具反馈，我负责上下文、权限、跨进程桥接、预算、取消和结果交付。

**可能追问：你的贡献与 SDK 的能力怎么区分？**

| SDK 提供 | 项目接入与控制层实现 |
| --- | --- |
| 模型与工具消息循环 | Docker 工具适配、Python/Node 桥接 |
| 会话内消息和事件 | 应用历史重建、持久化任务事件、前端展示 |
| 会话内压缩机制 | 跨轮截断策略、模型请求预算入口 |
| 工具回调机制 | Code/Plan 白名单、路径和内容约束 |
| 本轮助手输出 | 验证、清理和正式项目版本发布 |

---

## 三、原生 Function Calling

### 3.1 是什么

Function Calling 是让模型用结构化工具调用表达行动意图。例如模型需要读取代码时，返回工具名和参数，由应用实际执行。

下面是简化示意，不是本次运行日志：

```json
{
  "name": "read_file",
  "arguments": {
    "path": "app.py",
    "start_line": 1,
    "end_line": 120
  }
}
```

模型只提出调用，实际读文件由工具执行层完成。工具结果回到会话中，成为下一次模型推理的输入。

“原生”表示沿模型 API 的工具字段与 SDK 的工具消息机制处理，不是从自然语言回答中用正则抽取命令，也不要求模型输出一段 Markdown 再猜测其意图。

### 3.2 为什么需要

如果只让模型写“请执行 `cat app.py`”，应用很难可靠地区分：

- 用户可读的解释。
- 模型建议的命令。
- 真正应当执行的工具动作。

结构化调用能明确工具名、参数类型、必填字段和工具结果关联关系。但结构化不等于安全：还必须做模式、工具名和参数检查。

### 3.3 项目怎么做

Python `tool_schema()` 生成工具定义，包含：

```json
{
  "name": "read_file",
  "description": "read file in the isolated project workspace",
  "parameters": {
    "type": "object",
    "properties": {
      "path": {"type": "string"},
      "start_line": {"type": "integer"},
      "end_line": {"type": "integer"},
      "message": {"type": "string"}
    },
    "required": ["path"],
    "additionalProperties": false
  }
}
```

`message` 是可选的、面向用户的简短进度说明，不是要求模型暴露内部推理。

Node 将这些定义注册为 Pi 自定义工具；回调通过 `proxy()` 请求 Python 执行。Python 返回的结果被包装为工具文本内容，并在存在 `error` 字段时标记错误。

当前工具执行设置为 sequential，并向 Provider 指定 `parallel_tool_calls=false`，目的是让每一步动作观察到前一步修改结果。不能把这个配置解释成所有 Provider 一定只返回一个工具调用；注册和执行层仍然承担实际约束。

当前对话工具有七种：

| 工具 | 用途 | 主要参数 |
| --- | --- | --- |
| `list_files` | 查看当前工作区文件路径 | 可选 `path` |
| `read_file` | 按行读取文本文件 | `path`、可选起止行 |
| `search` | 按字符串查找代码内容 | `query`、可选 `path` |
| `write_file` | 新建或覆盖文本文件 | `path`、`content` |
| `edit_file` | 将唯一匹配的旧片段替换为新片段 | `path`、`old`、`new` |
| `delete_file` | 删除文件 | `path` |
| `shell` | 执行命令，获取输出及返回码 | `command` |

代码：[chat_agent.py](src/sandboxcoder/chat_agent.py)、[tool_schema](src/sandboxcoder/pi_bridge.py)、[customTools](src/sandboxcoder/pi/runner.mjs)。

### 3.4 面试怎么介绍

> 模型通过原生 Function Calling 选择工具，工具名和参数以结构化字段传给 SDK。SDK 调用我的代理回调，Python 校验并执行工具后把结果回填给模型。这样一轮任务可以基于真实文件和命令反馈继续决策，普通助手文本不会被直接当成命令执行。

**可能追问：这是不是 ReAct？**

从行为上，它是“观察、选择动作、执行、读取反馈”的 Agent 循环。实现上使用 Pi 和原生工具消息，不要求文本中出现固定的 `Thought / Action / Observation` 标记，也没有自行解析这种文本协议。

---

## 四、多轮编码与上下文重建

### 4.1 是什么

这里要区分两个层次：

- **一轮内部多步执行：** 一条用户需求触发多次模型请求和工具调用。
- **跨轮对话：** 用户继续提出新需求，新任务基于之前保存的代码版本和会话继续工作。

两者都存在，但不能简单说“一个 Pi 会话一直永久保留”。

### 4.2 为什么需要

模型要根据文件实际内容修改，而不只是依靠记忆中的代码。用户连续修改需求时，又需要保留先前约束和已交付结果。

如果只保留对话、不读取当前代码，模型可能依据过时信息操作；如果直接把失败或取消时的内部工具轨迹作为下一轮权威状态，也可能认为某些未发布修改已经生效。

### 4.3 项目怎么做

每轮任务创建一个新的 Node 进程及内存 Pi 会话。Python 从应用层读取：

- 当前项目名与 revision。
- 当前模式 Code/Plan。
- 配置的验证命令。
- 当前项目文件路径列表。
- 已保存的会话消息，包括本轮用户请求。

`conversation_prompt()` 将这些信息构建为提示。当前边界为：

| 内容 | 当前处理 |
| --- | --- |
| 会话消息 | 从最近 40 条向前选择，内容预算约 24,000 字符 |
| 单条过长消息兜底 | 当尚未选入任何消息时，可保留该条末尾 20,000 字符 |
| 文件路径列表 | 最多截取 12,000 字符 |
| 历史省略 | 在提示中明确告知，并要求通过读文件恢复当前状态 |
| 文件全文 | 不在初始提示里塞入全部文件，通过工具按需读取 |
| Pi 内部会话 | 每轮内存会话；本轮轨迹作为产物保存 |

这些都是字符预算，不能直接称为 Token 数。

代码虽然按用户/助手角色保存历史对象，但跨轮会将选中的历史序列化为当前提示的一部分；不能宣称已恢复一份跨轮完整的 Pi 原生消息树或分支会话。

Pi 会话内自动压缩已启用，设置了保留近期内容和预留 Token 的参数；压缩请求也经过统一模型调用计数入口。现有验收未完成自动压缩压力测试，不能把长上下文极限效果当作已验证结果。

最终候选代码由 Python 发布为新的应用项目版本。下一轮从该版本重建沙箱。被取消任务的中间文件不会因为保留了 Pi 轨迹就自动成为当前项目状态。

代码：[conversation_prompt / run_chat_agent](src/sandboxcoder/chat_agent.py)、[execute_chat](src/sandboxcoder/chat_worker.py)、[chat_store.py](src/sandboxcoder/chat_store.py)。

### 4.4 面试怎么介绍

> 一轮内部由 Pi 根据工具反馈多步执行；跨轮则由应用数据库管理消息和项目版本。每轮创建新的内存 Pi 会话，注入有界历史、当前 revision 和文件列表，再通过工具按需读取代码。这样下一轮以已发布项目状态为准，取消任务的临时修改不会混入正式上下文。

**可能追问：支持任务执行中追加需求吗？**

当前没有实现对正在运行的 Pi 会话进行用户 steering，也没有实现 Pi 持久分支恢复。跨轮继续提问和执行中动态追加指令是不同能力。

---

## 五、Python / Node 双向通信

### 5.1 是什么

Python Worker 与 Node runner 是两个本地进程，通过标准输入、标准输出交换 JSONL 消息。JSONL 的含义是每条 JSON 消息占一行。

它是进程间通信，不是浏览器 SSE，也不是已经部署成两个独立微服务。

### 5.2 为什么需要

现有服务、任务存储、Docker 管理和发布逻辑使用 Python，而 Pi SDK 在 Node 中运行。桥接可以保留 Python 的业务执行层，同时接入 SDK。

通信必须双向：Node 发起工具请求后，需要拿到 Python 实际执行产生的输出，才能继续 Agent 循环。

只让 Python 启动一次 Node 并读取最终回答，无法在每次工具调用时落实权限、容器执行和取消控制。

### 5.3 项目怎么做

`run_pi()` 启动 Node 子进程，使用临时 cwd、精简环境变量和独立进程组。项目本地 Node 可用时优先使用本地版本。

协议消息：

| 方向 | 消息类型 | 作用 |
| --- | --- | --- |
| Python → Node | `start` | 传入系统提示、当前请求、工具集合、模型配置与预算 |
| Node → Python | `tool` | 发送工具名、参数和请求关联 ID |
| Python → Node | `tool_result` | 返回相同 ID 对应的执行结果 |
| Node → Python | `event` | 文本增量、模型调用统计、上下文压缩事件 |
| Node → Python | `message` | 保存本轮 SDK 消息轨迹 |
| Node → Python | `result` | 返回本轮内部完成结果 |
| Node → Python | `error` | 返回受控错误，结束本轮 |

请求与响应示意：

```json
{"type":"tool","id":"3","name":"shell","args":{"command":"python -m unittest"}}
{"type":"tool_result","id":"3","result":{"output":"...","returncode":0,"truncated":false}}
```

Node 的 `pending` Map 保存等待结果的 Promise；收到相同 ID 的 `tool_result` 后 resolve，让对应工具回调继续。

Python bridge 根据本轮注册工具建立白名单。收到未注册工具或非对象参数就拒绝，而不是直接把 Node 传来的名称映射到任意 Python 函数。

### 通信边界与异常处理

- 单条协议数据/接收缓冲设置约 2 MiB 上限；Python 按字节限制，Node 输入缓冲按字符串长度检查，两端计量方式不应混称完全相同。
- 累计保存的 message 记录有 8 MiB 上限，防止轨迹无界增长；这不是所有日志的统一总量上限。
- stdout 保留给协议；stderr 会被持续排空，但不直接写入可下载产物，避免泄露 Provider 错误中的请求内容或凭证。
- Python 向 stdin 使用非阻塞写入，在等待管道可写时也检查取消和超时，防止初始化大请求卡死后无法取消。
- 以 LF 作为消息边界，Unicode U+2028/U+2029 不被当成分隔符。
- API key 通过 stdin 配置传入，不放进命令行参数，也不进入执行容器环境。
- 轨迹和桥接事件对已配置 API key 做字符串脱敏；这不是通用的任意敏感信息识别系统。
- Python 结束时清理 Node 进程组；Node 检测到父输入管道关闭时中止会话并退出。

代码：[pi_bridge.py](src/sandboxcoder/pi_bridge.py)、[runner.mjs](src/sandboxcoder/pi/runner.mjs)。

### 5.4 面试怎么介绍

> 我用本地 JSONL 管道把 Python Worker 和 Node 中的 Pi SDK 接起来。Node 把工具调用作为带 ID 的请求发送给 Python，Python 校验后在 Docker 环境中执行，再用相同 ID 回传结果。桥接还处理协议大小限制、非阻塞 stdin、取消、子进程退出和凭证脱敏，确保模型等待或管道阻塞时任务仍可终止。

**可能追问：为什么没用 HTTP？**

当前是一轮任务对应一个本地子进程，管道足以表达请求与结果，且生命周期跟随 Worker。独立服务化需要额外考虑认证、端口、连接和部署；本项目暂时没有这个需求。并不意味着管道在所有规模下都优于 HTTP。

---

## 六、文件检索、编辑与 Shell 工具代理至 Docker

### 6.1 是什么

模型看见的是 `read_file`、`edit_file`、`shell` 等工具名称；工具真正作用于 Docker 中的项目副本，不直接修改用户原始目录。

“代理”意味着把 SDK 的执行回调转交到你控制的适配层，再由适配层选择执行方式和边界。

### 6.2 为什么需要

生成代码和 Shell 命令都可能出错。若直接在宿主机执行，模型的误操作可能影响项目外的文件、凭证或环境。

统一代理也使日志、模式权限、超时和取消有共同入口。不同工具无需各自决定能否访问宿主目录。

### 6.3 项目怎么做

#### A. 创建项目副本

`execute_chat()` 校验任务基准 revision，将当前文件快照通过 `put_tree()` 写入临时容器 `/workspace`。

这不是挂载用户项目目录。Agent 编辑的是副本，执行完成后再导出候选文件，交给后续发布流程。

#### B. 读取与检索工具

`list_files`、`read_file`、`search` 先调用 `export_tree()`，由容器内的固定程序读取受限普通文本文件，再在 Python 中进行列表、行切片或字符串匹配。

当前实现的具体范围：

- `search` 是子串匹配，最多返回 50 个命中，并限制单行返回长度。
- `read_file` 一次最多读取 200 行，返回内容有字符上限。
- 文件列表输出也有限长。
- 项目快照最多 256 个文件、单文件 256 KiB、总文本 2 MiB。
- 不支持将任意二进制、大仓库和符号链接原样作为项目快照保存。

因此简历中的“文件检索”不是代码向量检索、AST 符号索引或大型仓库语义搜索。每次导出快照的方式对当前有界小项目直接可用，但规模增大后会有额外 I/O 开销。

#### C. 编辑工具

- `write_file` 写入文本。
- `edit_file` 要求 old 片段在文件中恰好出现一次，避免模糊匹配改错位置；否则返回错误，让模型先读文件再重试。
- `delete_file` 删除指定文件。
- 路径校验拒绝绝对路径、`..` 等非法形式，限制凭证和生成目录。
- 容器内固定写入程序逐层打开目录，使用 `O_NOFOLLOW` 等方式避免符号链接重定向；写入临时文件后以 `os.replace` 替换目标。

原子替换一个沙箱文件与事务发布整个项目是两个层次，不能混称为全项目多文件原子修改。

#### D. Shell 工具

`shell` 检查命令类型、非空与长度，然后调用 `sandbox.run()`。命令通过 Docker exec 在 `/workspace` 中执行，使用非 root 用户，返回输出、退出码、截断标记和耗时。

每个 shell 调用从 `/workspace` 开始。文件修改在同一轮容器内保留，但上一条命令里的 `cd`、临时 shell 变量不会自动成为下一次 shell 的状态。

Shell 可以读取容器内该用户可访问的其他内容，它并不是只能读取 `/workspace` 的路径白名单工具。真正的边界是受限容器环境。

结构化编辑工具的凭证路径拒绝，也不能等同于 Code 模式下任意 shell 都无法创建同名文件。导入导出过滤与容器隔离分别承担不同职责。

#### E. Docker 执行边界

当前容器配置包括：非 root、禁网、只读根文件系统、可写 tmpfs、CPU/内存/PID 限额、去除 capabilities、禁止新增权限，不挂载宿主项目或 Docker socket，也不注入模型 API key。

Node 控制进程可以访问模型 API，执行容器禁网，两者不冲突。

Docker 共享宿主内核，不能据此宣称具备虚拟机级隔离，或已经完成面向任意恶意租户的安全验证。

代码：[ChatEnvironment](src/sandboxcoder/chat_tools.py)、[项目导入导出](src/sandboxcoder/project_runtime.py)、[路径与快照规则](src/sandboxcoder/workspace.py)、[DockerManager / Sandbox](src/sandboxcoder/runtime.py)。

### 6.4 面试怎么介绍

> 所有模型可见工具都经过 Python 适配层。读取工具从容器导出受限快照，编辑工具检查路径和匹配范围，Shell 在 Docker 内执行，返回真实输出和退出码。项目以副本进入容器，不挂载原目录和凭证。这样模型修改与运行候选代码都留在执行环境中，正式代码更新由后续发布流程决定。

**可能追问：既然有 Shell，为什么还要文件工具？**

文件工具提供更明确的接口、默认输出边界和编辑语义，也支持只读 Plan 模式。Shell 用于运行测试和必要命令。两者互补，不能仅靠结构化文件工具约束所有 Code 模式行为。

---

## 七、Code / Plan 模式

### 7.1 是什么

- **Code：** 可以读取、编辑、删除文件并运行命令。
- **Plan：** 仅允许列文件、读文件和搜索，输出分析与修改建议。

它们是当前工具权限集合的区别，不是给同一组无限工具换一段提示词。

### 7.2 为什么需要

用户可能只想了解项目、评估改法，而不希望 Agent 真正修改或执行代码。仅在系统提示里写“不要修改”无法形成可靠的程序限制。

Shell 虽然可以运行只读命令，也能修改文件或执行项目脚本，因此当前 Plan 完全不开放 shell。

### 7.3 项目怎么做

有三层配合：

1. **提示层：** 系统提示明确解释 Plan 的用途与允许工具。
2. **注册层：** `run_chat_agent()` 在 Plan 模式只生成 `list_files`、`read_file`、`search` 三种工具定义。
3. **执行层：** bridge 按注册集合检查工具名，`ChatEnvironment.execute()` 也再次检查 Plan 白名单。

模型即使尝试返回 `shell` 或 `write_file`，也不能因为“模型要求了”而获得权限。

Plan 仍会通过平台固定程序读取容器文件，因此“Plan 不执行命令”准确指不允许模型发起任意 Shell 或候选代码执行，不表示控制层完全不调用 Docker exec。

任务结束时，Plan 不导出新代码作为修改版本，也不运行项目验证命令；它保存本轮回复和任务结果。

Code 模式只表示工具在当前沙箱范围内已获授权，不意味着每一个模型动作都有用户逐项审批。当前没有实现交互式逐工具授权弹窗。

代码：[READ_TOOLS 与模式检查](src/sandboxcoder/chat_tools.py)、[工具注册过滤](src/sandboxcoder/chat_agent.py)、[Plan 完成路径](src/sandboxcoder/chat_worker.py)。

### 7.4 面试怎么介绍

> 我把 Code 和 Plan 做成不同工具权限集合。Plan 在注册层只提供三个读取工具，Python 执行层也复核白名单，不允许 Shell 和编辑。Code 才能修改和运行命令，但动作仍限制在 Docker 环境中。这样只读模式不依赖模型自觉遵守提示。

---

## 八、流式执行事件

### 8.1 是什么

任务执行过程中持续提供可见进度，包括助手文本增量、工具开始和结束、命令输出、模型用量以及验证状态。

它不只是“逐字显示最后一段回答”，也不意味着展示模型的内部思维链。

### 8.2 为什么需要

编码任务可能持续较长时间。用户需要知道系统当前在读文件、编辑、执行测试还是等待模型，并能够据此判断是否取消。

开发者也需要把失败定位到模型调用、工具参数、命令执行或最终验证阶段。

### 8.3 项目怎么做

Node 订阅 Pi 会话事件：

- 文本增量累积到约 256 字符时发送 `assistant.delta`，消息结束时刷新剩余内容。
- 完整消息以 `message` 记录进入轨迹。
- 压缩开始/结束转换为 `context.compaction`。
- 模型请求结束后发送 `model.call`，包含模型、端点主机、响应状态、用量和耗时等。

Python 工具层产生：

| 事件 | 内容 |
| --- | --- |
| `assistant.progress` | 工具附带的简短用户可见说明 |
| `tool.started` | 工具名和经过筛选的输入信息 |
| `tool.output` | Shell 的增量输出 |
| `tool.finished` | 工具结果或错误 |
| `verification.started/output/finished` | 服务端独立验证的状态和输出 |

`tool.started` 会省略写入内容和 old/new 等大字段，但并不代表事件系统能自动识别任意秘密。项目输入和日志仍需要遵守其数据使用范围。

事件经过 `store.event()` 写入 SQLite。API 的 SSE 端点按事件 ID 返回，支持 `after` 和 `Last-Event-ID`，前端通过 EventSource 接收。

当前 SSE 读取持久化事件，空闲时约 0.4 秒轮询一次；不是 Node 直接连接浏览器，也没有使用 Redis 广播。

**需要区分三种东西：**

1. 工具进度和文本增量：执行记录，可能对应尚未完成的任务。
2. Pi 最终回复：本轮 Agent 的候选回复。
3. 应用消息列表中的最终回复：经过后续验证、清理和事务处理后保存的正式结果。

当前文本增量显示在执行记录中，最终回复仍在发布后进入会话消息列表。不能因为看到“修改完成”的流式文字，就认为代码版本已经提交。

代码：[Pi 事件订阅](src/sandboxcoder/pi/runner.mjs)、[工具事件](src/sandboxcoder/chat_tools.py)、[SSE API](src/sandboxcoder/api.py)、[前端工作台](src/sandboxcoder/static/workbench.js)。

### 8.4 面试怎么介绍

> 我把 SDK 文本增量、工具状态、Shell 输出、模型用量和验证事件统一映射成任务事件并持久化，通过 SSE 按事件 ID 推送，重连后可补发。进度流和正式交付分开：执行记录可以实时展示，最终助手消息与代码版本要等后续发布流程完成。

---

## 九、调用次数、Token 与超时控制

### 9.1 是什么

给一轮 Agent 任务设置明确的资源边界，避免无限调用模型、反复试错、等待失控或输出无界增长。

“步骤数”在本实现中主要计量模型请求次数；不能直接等同于文件工具次数或 Shell 命令条数。

### 9.2 为什么需要

- 模型可能反复读取或修改同一位置。
- 工具报错后可能进入低效重试。
- 模型响应、管道写入或容器命令可能长期等待。
- 上下文越来越长，会消耗越来越多输入 Token。
- 用户点击取消时，需要终止正在进行的工作，而不只是改变按钮状态。

只限制单次模型输出长度，不能约束整个任务；只限制模型请求次数，也不能控制一次很长的输入与输出。

### 9.3 项目怎么做

#### A. 当前默认值

聊天路径在 `execute_chat()` 中用 chat 配置覆盖普通任务配置：

| 限制 | 聊天路径当前默认值 | 说明 |
| --- | --- | --- |
| 一轮任务总时间 | 600 秒 | 包含 Agent 执行与后续处理期间的任务取消检查 |
| 模型调用次数 | 40 次 | `calls.length`，不等于工具数；经过该入口的压缩请求也计入 |
| 累计模型 Token | 150,000 | 累计多次调用的用量，不是单次上下文窗口 |
| 单条普通命令超时 | 20 秒 | 部分固定工具程序另有显式超时 |
| 普通命令输出 | 32,000 字节 | 超出截断并标记，仍排空流避免阻塞 |
| 单次模型输出上限 | 最多 8,192 Token | 也受剩余预算约束 |
| 模型请求超时参数 | 45 秒 | 与整个任务时间限制不同 |

普通固定修复任务默认是 180 秒、15 次模型请求、12,000 Token，不能把它们当成聊天路径默认值。环境变量可覆盖部分配置；这里描述源码默认值，没有读取或公开本机密钥配置。

#### B. 模型调用次数

Node 包装 `ModelRuntime.streamSimple()`，每次开始请求前检查调用数量，达到上限则拒绝新请求。

`completeSimple()` 也被接到同一包装入口，避免 SDK 内其他请求路径绕过记账。SDK 自动重试与 Provider 请求重试被关闭，避免不透明的重试增加调用量。

计数是在发起请求前加入记录，不能保证每个计数都对应云端已经处理或计费的一次请求；它是本地调用尝试预算。

#### C. Token 校验与累计

代码既检查 Provider 原始 usage，也检查 SDK 归一化后的 usage：

- Token 计数必须是有效、非负安全整数。
- 原始 `prompt_tokens` 与 `completion_tokens` 需要有效。
- 若提供 `total_tokens`，需与两者之和一致。
- 正常完成的响应需要有有效的正用量，异常不能默默作为零消耗放行。
- 累计值超过预算时结束本轮；达到预算时也阻止后续工具调用和模型请求。

这些检查防止缺失、负数或归一化异常使预算逻辑失效。

**重要边界：Token 预算不是云端硬性计费上限。** 完整用量通常在响应后才能确认，且下一次请求仍有输入 Token；最后一次请求可能跨过剩余预算。本地可以阻止后续工具与请求，无法保证第三方服务已经停止计算或不会继续计费。

150,000 是多次调用累计预算，不代表一次模型请求支持 150,000 Token。runner 中模型上下文窗口与输出参数是本适配器的声明值，也不能当作 Provider 官方能力承诺。

#### D. 超时与取消

Python Worker 的 `aborted()` 同时检查：

- Worker 停止信号。
- 本轮总耗时。
- 数据库中的 `cancel_requested`。

bridge 在等待读取、写入 stdin 和执行消息处理前检查取消。容器命令执行期间也周期性检查，并在取消或命令超时后关闭容器。

Python finally 清理 Node 进程组，Node 在父管道关闭时中止会话。任务执行 finally 还会回收所属容器，再进入最终状态与发布处理。

这些检查是分层终止机制，不是严格实时系统；不能承诺点击取消的瞬间所有远端调用和资源都已释放。

代码：[Settings](src/sandboxcoder/config.py)、[模型调用包装](src/sandboxcoder/pi/runner.mjs)、[bridge 取消与清理](src/sandboxcoder/pi_bridge.py)、[Sandbox.run](src/sandboxcoder/runtime.py)、[execute_chat](src/sandboxcoder/chat_worker.py)。

### 9.4 面试怎么介绍

> 我对整轮任务设置模型调用次数、累计 Token 和墙钟时间预算，并限制命令超时与输出。所有 SDK 模型请求经过统一记账入口，检查原始和归一化 usage，预算耗尽后阻止继续调用工具或模型。Python bridge 与 Docker 执行层都能检查取消，最后清理 Node 进程组和容器。Token 用量是响应后记账，因此我不会把它描述成云端绝不超额的计费控制。

---

## 十、一轮编码的完整时序

以下是解释机制的可能流程，不代表模型每次都会采取同样步骤。

```mermaid
sequenceDiagram
    participant U as 用户
    participant W as Python Worker
    participant N as Node / Pi SDK
    participant L as 模型 API
    participant D as Docker 工作区
    participant S as SQLite / 前端事件
    U->>W: 请求增加 health 接口
    W->>D: 根据当前 revision 建立项目副本
    W->>N: start：上下文、工具、模型配置、预算
    N->>L: 请求下一步
    L-->>N: read_file(app.py)
    N->>W: tool(id=1)
    W->>D: 导出受限文件快照
    W-->>N: tool_result(id=1)
    N->>L: 继续请求，包含工具观察
    L-->>N: edit_file(...)
    N->>W: tool(id=2)
    W->>D: 校验后修改候选代码
    W-->>N: tool_result(id=2)
    N->>L: 继续请求
    L-->>N: shell(运行测试)
    N->>W: tool(id=3)
    W->>D: 执行命令
    D-->>W: 输出与退出码
    W-->>N: tool_result(id=3)
    N->>L: 根据反馈继续或完成
    L-->>N: 最终回复
    N-->>W: 本轮内部结果 Submitted
    W->>S: 期间持续保存模型、工具、文本增量事件
    W->>W: 导出候选、独立验证、清理与事务发布
    W-->>U: 正式回复、文件修改、验证结果
```

### “Submitted”不等于代码已交付

Pi runner 的 `Submitted` 是应用保留的内部返回契约，表示本轮 Agent 正常产出了最终回复。Python Worker 还要继续处理：

1. 导出受限候选文件并计算 diff。
2. Code 模式且配置了测试命令时，在新的验证容器运行测试。
3. 清理任务容器。
4. 检查取消和项目版本条件。
5. 通过 `finish_turn()` 保存正式回复、文件修订和任务终态。

当前聊天模式中，测试失败会带警告保存修改，方便用户下一轮继续修复；取消、执行异常、清理失败或版本冲突则不发布候选文件。不能把“执行链路完整”解释成“所有交付代码都正确”。

---

## 十一、面试讲稿与个人贡献边界

### 11.1 约 30 秒版本

> 我基于 Pi SDK 实现对话式编码，把模型与工具循环接到已有 Python 后端。模型使用原生 Function Calling，Node 将工具请求通过 JSONL 发给 Python，再由 Python 在 Docker 工作区执行并返回结果。我实现了 Code/Plan 工具权限、流式事件以及调用次数、Token 和超时控制，最终代码由应用验证和发布。

### 11.2 约 90 秒版本

> 这个项目的重点是让 Coding Agent 在受控环境里操作真实项目。Pi SDK 提供会话内的模型和工具循环，但它运行在 Node 中，而我的任务、容器和版本管理在 Python。所以我实现了双向 JSONL bridge：Node 发工具请求，Python 检查工具集合、模式和参数，在 Docker 中执行，再按请求 ID 回传结果。
>
> 我关闭了 SDK 默认宿主工具，只提供文件列表、读取、搜索、编辑、删除和 Shell 等自定义代理工具。Plan 模式只注册读取工具，Python 再次校验；Code 模式允许修改，但项目以副本进入禁网、非 root 的临时容器。
>
> 跨轮历史由应用管理，每轮根据已保存消息和当前代码 revision 创建新的 Pi 内存会话。执行过程中记录文本增量、工具输出和模型用量，经 SQLite 事件和 SSE 展示。模型调用次数、累计 Token 和任务时间都有边界，取消时清理子进程和容器。Pi 完成后还要经过验证、清理和事务发布，因此进度流与正式交付是分开的。

### 11.3 STAR：接入 SDK 时如何处理执行边界

**Situation：** 产品已有 Python 服务和 Docker 执行层，需要接入 Node 中的 Pi SDK，同时保持工具执行、取消和项目发布由应用控制。

**Task：** 让 SDK 能基于真实工具反馈完成编码，又不自动启用宿主文件、Shell 或用户扩展。

**Action：** 禁用默认工具和自动发现，注册代理工具；通过带 ID 的 JSONL 往返传输调用；Python 做权限和 Docker 执行；对协议大小、阻塞 stdin、Token usage 和子进程生命周期加入检查。

**Result：** 已有验收记录覆盖真实 SDK 工具往返、Plan 只读、取消、预算和凭证脱敏；并有 DeepSeek 多轮对话及固定修复任务验证。指标范围见后文，不能扩展成大型仓库能力或生产规模结论。

描述个人贡献时，应按自己实际理解和实现的范围讲。SDK 的循环、压缩能力可以明确归于 SDK；工具适配、应用上下文、桥接、权限、预算和交付流程是本项目接入层的重点。

---

## 十二、常见追问与准确回答

| 问题 | 回答要点 |
| --- | --- |
| 你自己写了 Agent loop 吗？ | 主要循环由 Pi 提供；项目实现受控工具、上下文接入、桥接、预算和交付 |
| 是不是只包了一层 SDK？ | SDK 不自动提供当前业务的 Docker 工具、任务取消、协议边界、项目版本和流式持久事件；这些是具体工程工作，需能指出代码与测试 |
| 为什么不用 Pi 默认工具？ | 默认宿主执行不符合当前工具必须作用于容器副本的要求，所以用自定义代理替换 |
| 原生 Function Calling 与文本 JSON 有什么区别？ | 前者沿模型协议的工具字段及消息处理，不从普通回答中猜测执行动作；但仍需参数和权限校验 |
| Function Calling 是否自动保证安全？ | 不保证；工具白名单、模式、路径检查和沙箱边界都由应用实现 |
| Node 是不是也在 Docker 中？ | 当前不是，Node 是宿主受信控制进程，候选项目代码在 Docker 中执行 |
| 容器禁网怎么调模型？ | 模型 API 由控制面的 Node 调用，执行容器不持有 API key，也不需要访问模型端点 |
| Python/Node 通信是否是 SSE？ | 不是，它们用本地 stdin/stdout JSONL；浏览器从 API 读取 SSE 任务事件 |
| Plan 是否只是提示词不同？ | 工具注册和 Python 执行白名单也不同，Plan 不开放 Shell 与编辑 |
| 文件搜索是不是 RAG？ | 当前是受限快照上的字符串检索，不是语义向量或 AST 索引 |
| 文件编辑成功就发布了吗？ | 编辑作用于沙箱副本，后续还需导出、验证、清理和事务发布 |
| 多轮对话是否复用一个永久 Pi Session？ | 每轮新内存会话，由应用重建有界历史和当前项目版本 |
| 能否执行中追加需求？ | 当前没有实现 Pi steering 或持久分支恢复 |
| 40 步是什么意思？ | 聊天默认最多 40 次经过包装入口的模型请求尝试，不是 40 个工具动作 |
| Token 限额是否保证绝不超支？ | 不能；最后一次请求可能超预算，本地阻止后续动作，不承诺第三方停止计费 |
| 取消是否立即生效？ | 各层检查并终止子进程/容器，存在响应与清理延迟，远端请求也不保证立刻停止 |
| 流式文本是否就是最终回复？ | 当前是执行记录，正式回复在后续发布完成后进入会话 |
| 测试失败是否保留修改？ | 聊天模式会带警告保存；执行异常或取消等情况不发布候选代码 |
| 是否支持任意大仓库？ | 当前文本快照有文件数和大小限制，未验证大型仓库性能与效果 |

---

## 十三、已有验证证据及其范围

依据 [迁移说明](docs/pi-migration.md) 和 [2026-11-16 验收摘要](docs/evidence/pi/summary.json)：

| 验证 | 历史记录 | 可以支持的结论 |
| --- | --- | --- |
| 完整回归 | 95 passed、10 subtests passed、1 warning | 对应版本的工程回归通过；部分使用本机模拟 Provider，不能全称云端模型测试 |
| DeepSeek 多轮对话 | 3 个完成回合，共 14 次 API 调用；另测写入后取消未发布 | 覆盖创建、继续修改、Plan 和取消的有限场景 |
| DeepSeek 固定修复 | 10 个任务通过，30 次调用，44 项行为检查 | 小型固定任务验收，不是通用 Coding Agent 修复率 |
| 浏览器 | 实际 Plan 回合及交互检查通过 | 对应工作台流程验收，不是公网多用户容量测试 |
| 清理 | 验收实例遗留容器为 0 | 该次验收观察结果，不是永久不存在泄漏的保证 |

各表中的 API 数是对应记录范围，不代表整个账户或调试过程总消耗。本文没有重跑这些验证。

### 关键测试对应

- [test_pi_agent.py](tests/test_pi_agent.py)：真实 SDK 配合本机模拟 Provider，覆盖原生工具往返、模型调用上限、Token 用量校验、预算恰好耗尽、等待 HTTP 时取消、阻塞 stdin 超时、未知宿主工具拒绝、父管道关闭和凭证脱敏。
- [test_chat_agent.py](tests/test_chat_agent.py)：上下文截断、Plan 只读工具、真实 SDK 聊天循环及工具注册集合。
- [conversation.json](docs/evidence/pi/conversation.json)：云端多轮对话与取消验收摘要。
- [benchmark.json](docs/evidence/pi/benchmark.json)：固定修复任务的独立验收结果。
- [browser.json](docs/evidence/pi/browser.json)：浏览器验收结果。

不需要在简历里塞入全部测试数量，但面试追问“怎么证明工具真执行了、取消有效、预算没有绕过”时，应能展示对应测试或脱敏记录。

---

## 十四、源码阅读顺序与自查练习

### 推荐阅读顺序

1. [chat_worker.py](src/sandboxcoder/chat_worker.py)：理解任务、沙箱、Agent、验证、发布的总流程。
2. [chat_agent.py](src/sandboxcoder/chat_agent.py)：理解系统提示、历史构造、工具定义和 Code/Plan 过滤。
3. [pi_bridge.py](src/sandboxcoder/pi_bridge.py)：理解启动配置、JSONL 往返、白名单、取消、超时、进程清理。
4. [pi/runner.mjs](src/sandboxcoder/pi/runner.mjs)：理解 SDK 初始化、原生工具代理、事件订阅与模型预算。
5. [chat_tools.py](src/sandboxcoder/chat_tools.py)：逐个看文件和 Shell 工具如何执行、如何报错。
6. [project_runtime.py](src/sandboxcoder/project_runtime.py) 与 [workspace.py](src/sandboxcoder/workspace.py)：理解受限快照和文件导入导出。
7. [runtime.py](src/sandboxcoder/runtime.py)：理解 Docker 参数、命令输出、超时和容器关闭。
8. [api.py](src/sandboxcoder/api.py) 与 [workbench.js](src/sandboxcoder/static/workbench.js)：理解事件如何到达用户。
9. [chat_store.py](src/sandboxcoder/chat_store.py)：区分 Agent 本轮完成与正式代码版本发布。

### 不看文档回答

1. 哪段代码真正调用 Pi，哪段代码真正执行 Docker 命令？
2. 模型调用 `edit_file` 时，请按 Node、Python、容器、Python、Node 的顺序描述数据流。
3. 为什么工具 Schema 和 Plan 提示都不能代替 Python 权限检查？
4. 什么内容属于初始上下文，什么内容通过读文件工具补充？
5. 多轮对话、Pi 会话内压缩、持久会话恢复分别有没有实现？
6. 如何处理工具返回的错误、非零退出码和命令超时？
7. 模型调用次数与工具次数为什么不同？Token 预算为什么可能被最后一次请求跨过？
8. 模型等待、stdin 阻塞、Shell 运行三种情况下，取消分别在哪里被检查？
9. 为什么看到流式回复不等于代码已经发布？
10. 如何用测试证明工具执行发生在容器中，而不是模型仅声称完成？

准备这条简历时，重点讲清“模型如何形成动作、动作如何执行、反馈如何回来、资源如何受控、结果如何交付”，再用相应代码和证据支撑。
