# WorkBuddy 会话日志增量归档（验证版）

针对本机 WorkBuddy 5.12.3 已观察到的 JSONL 会话格式。每秒检查获准的单个项目日志目录，将新增的用户文本转换成独立 MCP 1.2.0 的消息对象。首次运行只记录现有文件末尾，随后发现该目录内的新会话文件。进度独立持久化，只有成功写入或去重才推进已归档消息的位置；写入失败后保留位置等待补写。

## 运行

先按 [独立 MCP 部署说明](https://github.com/ttb-eng/stampmem/tree/main/mcp-dist) 初始化授权项目库。确认实际会话日志目录和工作区绝对路径后，以同一个 MCP 虚拟环境的 Python 运行：

```powershell
& "<venv-python>" watch.py --logs "<workbuddy-project-log-directory>" --workspace "<workspace>" --db "<database>" --project "<project-id>" --timezone Asia/Shanghai --state "<progress-json>"
```

进度文件应位于用户授权的可写目录，数据库路径、项目和时区须与检索端一致。一个项目运行一个监听进程。首次用隔离项目及测试库验证，添加 `--once` 只检查一次新增记录后退出。长期运行前由用户启用所需归档范围，停止可使用 Ctrl+C。重启时复用同一个进度文件。

默认处理直接用户纯文本消息，可用 `--include-assistant` 同时归档助手的文本消息。首次显式导入既有会话时，可加 `--import-existing --once` 并使用新的进度文件。手动导入和增量归档使用相同转换与来源标识 `workbuddy-jsonl`，保留角色、原始标识和原始时间，过滤工具输出、内部提醒和不匹配工作区的消息。附件与无法识别的消息格式暂时跳过；日志替换或截断时等待人工核验，避免自动重读旧记录。日志物理格式可能随 WorkBuddy 更新改变，升级后应重新验证。

旧的 AI 临时批量导入脚本使用另一来源或未写入角色的记录，可能与这里的规范冲突。先在新数据库导入核验，保留旧库作为备份。

本地合成日志回归测试：

```powershell
& "<venv-python>" smoke.py
```

该测试覆盖首次排除历史、增量写入、跨会话发现、部分行、项目隔离、进度恢复和失败重试。正式 WorkBuddy 聊天持续监听仍需验收。
