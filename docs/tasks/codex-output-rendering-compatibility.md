# Codex 输出渲染兼容性

根协调任务：`11-30-codex-output-rendering-compatibility`。用户已批准单规则实现、正式发行 `v0.3.62` 与 HomeWSL 的定向重装和验证。

- 来源基线：`main` 上的 `fc2f4b9a43fae036c818a3d2bd0b1eddd1215331`（`v0.3.61`）。
- 产品变更：只在 `templates/AGENTS.md.install` 补充中文加粗定界和网页来源呈现规则。其他差异只包含发行版本和本记录；不改客户端、Skill 集合、catalog 或既有资产归属。
- 发行：走已有标签触发的正式发行工作流。来源差异、实际包或摘要未通过，不部署。正式发行后如需撤回行为，由本仓在后续版本恢复原规则，不覆盖旧标签。
- HomeWSL 验收由根任务记录：核对公开载荷、精确安装身份和受管模板回执，并在 Codex 新会话验证完成态及来源。仅更新本工具和 `codex-agents`。
