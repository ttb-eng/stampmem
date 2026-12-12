# stampmem @VERSION@

stampmem 是项目级的本地记忆服务。宿主负责项目绑定和写入授权，stampmem 保存原文、时间和版本，并通过 MCP 返回结构化的检索结果。

宿主提交原文、来源标识和时间，服务负责校验、落库、检索与回读。已归档的对话才能被检索，旧对话需要手动提供并导入。安装后的自动归档由接入宿主提供。

## 跨平台安装与部署

stampmem 的接口适用于任何能够接入本地 MCP 或运行本地适配器的 Agent 宿主。DSH 是其中一个适配示例。判断是否能自动归档时，以用户正在使用的宿主、版本和运行环境为准。

### 1.3.0 一键本地安装

下载对应版本的完整 ZIP 并核对官方 SHA256SUMS，解压后运行以下命令（替换路径和项目名）。

```sh
python install.py --target "<project-memory-directory>" --project "<project-id>" --timezone Asia/Shanghai
```

安装器检查 Python 和 FTS5，验证 wheel 哈希，创建独立虚拟环境、初始化数据库、生成 `mcp.json` 并执行真实 stdio 诊断。配置文件生成于指定目录，已有宿主配置不会被覆盖。安装使用正常 TLS 证书验证。若安装失败，先检查网络和依赖源。

将生成的 stampmem 条目合并至宿主实际支持的 MCP 配置入口。WorkBuddy 桌面版 5.12.3 实测，直接修改配置文件并关闭主窗口不会保证重新加载；窗口关闭可能只是隐藏至托盘。进入「专家·技能·连接器 → 连接器 → 自定义连接器 → 添加 MCP」，核对生成的合法 JSON，通过界面保存并返回服务列表。首次出现「信任」时由用户自己确认。必须核对指定连接器处于启用状态、新会话实际发现其完整工具名，并调用 `session_context`、`search_memory` 和 `read_source`，才能确认接入成功。

**项目权限边界：** 每个服务实例固定绑定一个项目库，但宿主若将多个项目的 MCP 工具同时暴露给同一个会话，Agent 仍可能误选另一个连接器。禁止把连接器名称相似当作同一项目。只有当前项目对应的确切连接器可用时才调用；若缺失、未信任或返回的项目不符，则停止，不回退到另一项目的同名工具。工作区级工具隔离需要宿主支持，不能由 Skill 提示词或独立 stdio 传输单独保证。首次验收先使用仅含合成数据的独立记忆库。

可使用该环境的 Python 重跑诊断：

```sh
"<venv-python>" -m stampmem_mcp.mcp_deploy doctor --db "<database>" --project "<project-id>" --timezone Asia/Shanghai --config "<generated-mcp.json>"
```

诊断输出区分配置校验、数据库检查和独立 stdio 工具探测。宿主连接与自动归档须由对应宿主真实使用测试单独确认。手动写入可用显式 `import` 或 `archive-message`；若宿主提供可信授权 inbox，安装时可额外传入 `--inbox`，诊断时使用同一选项。

安装包内 `adapters/workbuddy/` 与 `adapters/dsh/` 提供已验证的适配代码和说明。WorkBuddy 的手动导入与持续归档均使用同一个转换器；统一来源、消息 ID、角色和原始时间。默认只采集用户直接发送的纯文本，助手文本需明确启用。实际日志格式变化后应重新验证。

| 希望启用的能力 | 需要准备 |
| --- | --- |
| 本地存储和手动导入 | Python 3.10+、支持 FTS5 的 SQLite、独立 MCP wheel、可写的项目数据目录 |
| 在 Agent 内查询与回读 | 本地 MCP stdio、连接上述项目库的配置。宿主支持 Skill 时可额外安装 `stampmem` Skill |
| 自动写入新消息 | 宿主有可用的消息生命周期事件和本地执行能力、匹配该事件格式的适配器、用户已开启该项目的归档 |
| 新会话自动读取 | 宿主有可用的会话启动事件，并在第一次回答前调用 `session_context` |

### 安装步骤

1. 从 [GitHub 的独立安装包目录](https://github.com/ttb-eng/stampmem/tree/main/mcp-dist) 下载 ZIP，解压得到 wheel 和 `mcp.example.json`。有 `SHA256SUMS` 时先校验。独立 MCP 使用模块 `stampmem_mcp.mcp_server`，建议单独创建 Python 虚拟环境。
2. 在解压目录执行以下命令。Windows 使用 `.venv/Scripts/python.exe`，macOS 和 Linux 使用 `.venv/bin/python`。

   ```sh
   python -m venv .venv
   "<venv-python>" -m pip install "<wheel-file>"
   "<venv-python>" -m stampmem_mcp.mcp_server --version
   ```

   `<wheel-file>` 替换为解压后实际的 wheel 路径，例如 `./@MCP_WHEEL@`。

3. 确定项目标识、时区和绝对数据库路径。父目录需先创建。在同一虚拟环境中初始化项目库。

   ```sh
   "<venv-python>" -m stampmem_mcp.mcp_server --db "<absolute-db>" --project "<project-id>" --timezone "Asia/Shanghai" init
   ```

4. 在宿主的 MCP 配置中用该 Python 的绝对路径启动服务。参考 `mcp.example.json`，将数据库、项目和时区设为与初始化完全相同的值，以 `serve` 作为子命令。按宿主原有配置格式合并 entry。重载连接后，通过 `tools/list` 确认 `search_memory`、`read_source`、`session_context` 可用。用下面的合成导入样例验证查询。
5. 需要自动归档时，确认当前宿主有合适的消息事件，然后配置对应的项目级适配器。它应筛选获准的已提交消息，并将消息对象通过标准输入交给 `archive-message`。需要自动续接时，再独立接入会话启动事件。

### 给负责部署的 AI 或脚本

- 部署前读取宿主现有配置，确认版本、本地 Python 路径、允许的 Hook 或插件机制，以及项目可写目录。以上步骤中的尖括号都是占位符，生成配置前替换为真实值。Windows PowerShell 调用带引号的程序路径时，在路径前使用 `&`。
- 项目尚未明确开启自动归档时，先部署读取和手动导入。需要接入写入时，只应用到已获授权的项目和消息范围。既有对话按用户选择的来源手动导入。
- 先在隔离项目验证。归档关闭时正常聊天，库中应无新增。开启后在宿主正常发送一条合成消息，确认适配器得到写入回执。重放应返回 `duplicate`，再新开会话按原始日期查出同一条原文。
- 完成后报告宿主和版本、MCP 工具探测结果、归档触发与读取各自的验收状态。手动导入和查询分别验证后再标记可用。只有真实会话触发写入并完成回读后，才标记自动归档已通过。

## 架构与数据流

```mermaid
flowchart LR
    Host["宿主或本地导入"] -->|"原文、来源和时间"| MCP["stampmem"]
    MCP -->|"单事务提交"| DB["项目 SQLite<br/>原文、时间索引、FTS5"]
    Client["MCP 客户端"] -->|"查询或原文引用"| MCP
    MCP -->|"查找"| DB
    MCP -->|"原文片段、时间和来源引用"| Client
```

| 环节 | 接口 | 结果 |
| --- | --- | --- |
| 初始化或导入 | `init` 或 `import` | 建立绑定项目与时区的数据库，导入时保存原文与已知时间 |
| 宿主写入 | `remember` | 提交已授权引用，返回写入状态。相同消息版本可重复提交 |
| 宿主自动归档 | `archive-message` | 宿主进程通过 stdin 提交单条已授权消息，返回写入回执 |
| 检索 | `search_memory` | 按关键词和日期查找，返回片段、时间和引用 |
| 会话续接 | `session_context` | 返回当前项目时间、最近观察时间和原文片段 |
| 回读 | `read_source` | 返回引用对应的原文，支持分页。旧引用失效后可重新检索 |
| 运维 | `check`、`backup`、`delete` | 检查、备份和删除指定消息 |
| 日期归档浏览 | `export-calendar` | 将当前记录导出为本地年／月／日 JSONL 快照 |

## 运行 MCP

使用 Python 3.10 或更高版本以及具备 FTS5 的 SQLite。MCP 发行版建议安装在独立虚拟环境中。

```sh
python -m pip install ./@MCP_WHEEL@
python -m stampmem_mcp.mcp_server --version
```

本地检索无需模型或模型 API。可选的 WAL 支持见 `--journal` 和 `--sqlite-driver`，常规接入可保留默认设置。

先把以下合成样例保存为 UTF-8 的 `example.jsonl`，再导入测试库：

```json
{"source_system":"example","conversation_id":"chat-1","message_id":"turn-1","text":"11 月 24 日切换到方案 B，因为方案 A 未通过高峰压测。","observed_at":"2026-12-03T09:00:00+08:00","event_times":["2026-11-24"]}
```

`observed_at` 表示消息被记录在原会话中的时间，`event_times` 可包含多个事件时间，`recorded_at` 是服务写入时生成的时间。搜索结果在 `time` 下返回前两个字段的规范化时间区间。旧 JSONL 和宿主写入仍可用 `observed_time`，旧 MCP 客户端解析搜索结果时应改读 `time.observed_at`。

```sh
python -m stampmem_mcp.mcp_server --db ./memory.sqlite3 --project example-project --timezone Asia/Shanghai import ./example.jsonl
```

参考 `mcp.example.json` 连接本地 stdio。示例使用常见的 `mcpServers` 配置结构，启动参数按宿主格式填写。在 Windows 上将 `command` 指向虚拟环境的 `Scripts/python.exe`。数据库路径、项目名和时区应与导入时对应。新开一个会话，按事件日期 11 月 24 日查询「方案」，再通过 `read_source` 核对原话。

空项目可用同一组数据库、项目和时区参数运行 `init`。服务打开已有数据库，路径错误时在 stderr 报告失败。预览版创建的 MCP SQLite 库可用相同参数打开，升级前可用原环境执行 `backup`。迁移到另一设备时，先备份到独立文件，在新环境执行 `check` 并抽查检索后再切换连接配置。旧 Chroma 库转换属于独立迁移流程。

`mcp_contract.json` 定义工具的参数、返回形状及错误码。宿主可通过 `tools/list` 获取已经启用的工具。 成功结果提供符合 outputSchema 的 structuredContent；从 1.3.1 起，业务错误以 isError=true 和含 code、message、retryable 的 JSON 文本返回，不提供违反成功 schema 的 structuredContent。时间区间左闭右开：查 12-12 当天，from=2026-12-12，until=2026-12-13。

## 会话续接与按时间检索

宿主可以在创建会话时、生成首轮回复前，调用 `session_context`。传入宿主时钟给出的带时区时间戳 `current_time`，可选 `limit` 控制返回的片段数。结果包含项目时区的当前时间、`last_observed_at` 时间区间及原文片段，空库或只有未知日期时，最近观察时间返回 `null`。它描述最近归档消息的观察时间。宿主负责在每轮刷新当前时间，并将工具结果交给模型。

对明确日期，给 `search_memory` 传 `time`，默认先限定日期范围，再按可选关键词检索。对今天或昨天，宿主可传 `relative_time`，包含 `axis`、`current_time` 和 `days_ago`，其中 0 表示当天，1 表示昨天，按项目时区计算。消息日期用 `observed`，事情发生日期用 `event`。语义判断和总结由宿主处理。

## 年／月／日浏览目录

对已有库执行 `export-calendar ./calendar-snapshot`。目标目录应是尚不存在的路径，父目录需已存在。导出是一次性快照，SQLite 仍是写入与检索的依据。精确到日或更细的记录写入项目时区的 `YYYY/MM/DD/messages.jsonl`。仅有月份、仅有年份、日期范围、日期未知的记录分别进入 `YYYY/MM/unknown-day.jsonl`、`YYYY/unknown-month.jsonl`、`date-ranges/messages.jsonl`、`undated/messages.jsonl`。每行含原文、来源标识、版本和三个时间字段。

## 为上架平台制作适配包

| 适配项 | 平台侧负责的工作 |
| --- | --- |
| 安装与启动 | 提供平台认可的运行时和安装方式，将项目目录、时区与 stdio 启动命令配置好 |
| 展示与审核 | 添加平台所需的名称、图标、分类、复现样例、依赖和数据用途说明 |
| 项目权限 | 绑定工作区与记忆库。多项目使用各自的连接配置，跨项目查询由宿主明确授权 |
| 主动归档 | 在宿主提供正式消息事件时，提交获授权的原文、会话及消息身份、原始时间 |

`serve` 默认注册搜索和原文回读。支持授权写入的宿主可以配置 `serve --inbox /path/to/authorized-inbox`。宿主以随机 32 位小写十六进制 ID 加 `.json` 为文件名，把消息写到受操作系统权限保护的任务目录。将不带扩展名的 ID 作为 `message_ref` 交给工具，撤销授权时移除相应文件。宿主需要限制消息来源与项目，并避免把该目录交给不受信任的进程写入。支持聊天事件的宿主可在项目启用自动记忆后主动提交重要消息。没有自动接入时可使用显式导入。

首轮平台验收覆盖安装、同项目换会话查询、项目隔离、回读来源及授权写入。平台配置和提审材料随各平台单独交付。

## 宿主自动归档

宿主在项目启用归档后，将允许保存的消息转换为与 JSONL 导入相同的单条消息对象，通过 stdin 提交。此命令要求项目库已初始化。它只接收一条 UTF-8 JSON，最大 256 KiB，沿用消息正文和字段的校验规则。stdout 返回 JSON 回执，非零退出表示写入失败。重试使用同一个 `source_system`、`conversation_id`、`message_id` 和 `source_revision`，重复事件返回 `duplicate`。

```sh
python -m stampmem_mcp.mcp_server --db ./memory.sqlite3 --project example-project --timezone Asia/Shanghai archive-message
```

适配器负责选择已授权的消息、保留稳定标识、传入可信的原始时间，并处理失败重试。拿不到原始时间时，留空 `observed_at`，服务会单独记录入库时间。此命令由宿主进程执行，未注册成 MCP 工具。MCP 可使用默认读取配置，模型不参与决定每条已授权消息是否实际落库。连接相同项目库的其他宿主可以读取已有记录。

| 宿主 | 候选接入点 | 验收状态 |
| --- | --- | --- |
| DSH | 原生插件的持久会话事件 | 已验证现有 MCP 读取配置，待真机归档 |
| Codex | 受信任的生命周期 Hook | 官方文档提供机制，待验证当前运行环境 |
| Claude Code | 项目 Hook 与会话事件数据 | 官方文档提供机制，待真机验收 |
| WorkBuddy | WorkBuddy Code CLI 或 Enterprise 的 Hook | 官方文档提供机制，桌面市场版待单独核验 |
| Cursor | 项目 Hook，验证消息事件与保存位置 | 已找到 Hook 接入点，待真机验收 |

统一验收使用隔离项目和合成消息。确认开启前无写入，开启后原文被归档且可按原始日期找到，同一事件重放不产生两份记录。换会话或换到第二个连接同一数据库的宿主，核对返回的时间和原文。不能提供消息事件或本地执行能力的宿主可以在已接入 MCP 时提供只读检索，历史可用显式导入。

## DSH 接入排查

DSH 的通用 MCP 连接可用于读取已归档的记忆。独立安装包的启动模块是 `stampmem_mcp.mcp_server`。使用包内的 `mcp.example.json` 作为配置参考，并确保初始化与启动使用相同的数据库、项目和时区。

用 `tools/list` 检查连接。默认提供 `search_memory`、`session_context` 和 `read_source`。配置 `--inbox` 时，列表还会出现 `remember`。DSH 自动归档需要宿主适配器监听已提交的消息，再调用共用的 `archive-message`。没有适配器时，可通过 `import` 将用户选定的原文写入本地库。
