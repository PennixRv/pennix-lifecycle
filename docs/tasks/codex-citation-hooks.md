# Codex 用户级引用 Hook

根协调任务 `12-02-pennix-codex-citation-rendering` 已批准源码实现、隔离回放和打包。维护目标是本仓 `main`；HomeWSL 激活另核对精确候选。

- `scripts/citation_hooks.py` 实现已核验的搜索后提醒和便携引用 Stop 检查；只使用 Codex 原生事件输入和输出。
- `scripts/hook_integrations.py`、`scripts/pennix.py` 复用用户级 Hook 读写、归属、锁和原生信任位置检查。定向配置单独预览和确认，不经过模型目录更新。
- 测试覆盖 Hook 字面量保护、单次纠偏、无关搜索、并存与撤回。构建沿用 `scripts/build-release.sh`，通过现有版本化发行工具安装候选。撤回先移除自有 Hook，再根据需要恢复制品。
- `0.3.68` 固定 `pennix-skills` 的 `24f40d1a3353204594ac489175f3ba39a4b5551f`。新版本同时交付 Hook 提醒、Skill 的 Markdown 和引用检查，以及中文加粗定界的正反例；行为回放与回退测试在隔离环境完成，HomeWSL 只核对实际安装回执。
