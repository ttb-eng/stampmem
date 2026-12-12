# DSH 自动归档适配器（验证版）

此适配器监听 DSH 的 `session/event`。当宿主正式提交用户直接发送的文本消息时，它将消息 ID、会话 ID、原文和事件时间交给 stampmem MCP 1.2.0 的 `archive-message`。同一会话的写入顺序由队列维持，DSH 的 `session/flush` 等待当前队列完成。

已用本机安装的 DSH Cordis、SessionStore 和 dsh-llm 运行合成消息验收。真实 Web 聊天端安装及自动触发仍待验证。

## 接入

1. 安装 stampmem 独立 MCP 1.2.0，初始化项目级 SQLite 库。参考 [跨平台安装与部署指南](https://github.com/ttb-eng/stampmem/tree/main/mcp-dist)。为首次验证准备独立测试工作区和库。
2. 将此目录作为本地 DSH 插件添加到所用 profile。Web profile 的安装命令可使用 `dsh plugin --profile web add <adapter-directory>`。添加前核对当前 DSH 版本的插件管理方式。
3. 按当前 profile 的配置方式修改该插件已有条目的 `config`。下面仅是这个条目的配置值示例，路径与项目标识均需替换为实际值。

   ```yaml
   enabled: true
   workspace: "D:/example-project"
   python: "D:/stampmem-venv/Scripts/python.exe"
   database: "D:/example-project/.stampmem/memory.sqlite3"
   project: example-project
   timezone: Asia/Shanghai
   ```

   数据库路径、项目和时区必须与初始化及 MCP 读取配置一致。只有在用户开启此工作区归档后才启用。
4. 在测试工作区正常发送一条合成消息。通过 `check` 确认记录数增加，以 `search_memory` 按观察日期查找，再用 `read_source` 核对原文与原始时间。

## 本地复验

```powershell
node smoke.js "<Python executable with MCP 1.2.0>" "<DSH node_modules/@deepseek-ai directory>"
```

第一个用例检验开关、工作区隔离、重复投递及注入和压缩替换过滤。第二个用例通过安装的 DSH SessionStore 发布消息事件，等待该会话 flush 后检查 SQLite 和日期导出。第二个参数省略时只运行第一个用例。

当前归档范围为启用后的直接用户纯文本消息，需单独验证助手最终可见文本、附件与中断回复的采集策略。写入失败记录告警，队列在内存中等待，持久补写与异常重试尚待实现。其他 Agent 宿主可以复用同一个 `archive-message` 接口，事件绑定需按其各自支持的方式适配。
