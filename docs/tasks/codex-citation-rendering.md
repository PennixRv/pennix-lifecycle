# Codex 引用与 Markdown 呈现

根协调任务：`12-02-pennix-codex-citation-rendering`。Lifecycle 维护 Codex 原生引用 Hook，`pennix-skills` 维护 Markdown 和来源呈现规则。

`v0.3.68` 的 Hook 注册指向发行目录；标准工具升级回收旧发行后，该命令会失效。`v0.3.69` 改用稳定的用户级 `pennix` 入口。已有 `0.3.68` 注册用同一模式重新预览、确认并审阅新命令的信任；注册位置和其他 Hook 保持原样。

验收用隔离目录回放真实 Codex 并检查先后两代发行能否通过同一个命令处理事件。公开发行和 HomeWSL 定向安装结果由根任务记录。
