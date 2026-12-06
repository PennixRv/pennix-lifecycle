# 预览、接管与升级确认

要判断一次预览能否执行，先看依赖、归属和所选连接，再看是否有包版本变化。全量精确预览与 apply 共用准入检查；缺依赖或连接 blocked 时不产生可执行摘要。固定 Arch 执行器尚未准备好的预览仍可展示完整步骤，但明确返回 blocked 且不签摘要。

## 为目标选择合适的入口

| 目标 | 入口和确认范围 |
| --- | --- |
| 普通已选组件更新 | `pennix update <component>`，在同一 TTY 展示候选及连接步骤后确认；普通组件不提供独立 `--plan`／`--confirm` |
| 全量精确更新 | `pennix update --all --plan --json` 后提交当前摘要；系统包仍须固定原生执行器和管理员已准备的可信工件 |
| Taste 更新 | `pennix update gpt-with-taste --plan --json` 后使用本次 `--confirm`；定向 Taste 首装仍用 `apply --component gpt-with-taste` |
| Codex 模型目录更新 | `pennix update codex-config --plan --json` 后确认冻结候选 |
| Paseo 插件更新 | 共享声明与实际状态一致时预览；仅可执行状态返回 `confirm`，未选为 blocked，无变化为 no-op |
| 旧交互全量升级后的实装差异 | `--review-system-changes` 只重审同一已证明完成系统升级的旧事务，不是新事务的独立审批，也不释放 unknown |

base 的系统升级确认覆盖整次系统范围。预览及提示明确显示 `pacman -Syu --noconfirm`，没有第二次精确包清单确认。需要逐包审阅时，先走固定执行器准备，或独立在原生 pacman 交互中完成升级，再生成新候选。不新增另一套系统冻结或恢复平台。

## 普通接管与迁移分开处理

没有 receipt 的普通 npm／官方包，只有显式开启接管、证明同来源同版本，并通过相应载荷／原生包身份核验后，才可写入归属和锁。接管不升级包；npm 不修改 prefix 配置来完成归属接纳。错字节、缺少精确来源或身份不符时停止，保留外部文件。

已有可信 receipt 的锁回填、旧 pnpm 来源、Ponytail Marketplace 以及旧 CODEX_HOME 集合迁移继续走各自原生入口。AUR 候选的维护状态和固定配方是来源证据，不能单独证明现有二进制来源，更不能替代实际构建、管理员审批或安装验证。

通用 AUR 来源查询和配方预览展示 `maintenance`：`maintainer` 为维护者，`null` 表示孤儿；`orphaned` 明确标记孤儿状态；`out_of_date` 为过期标记时间，`null` 表示未标记。缺少对应字段时保持 `unknown`，不推断为健康。孤儿或标记过期本身不使固定配方无效，也不默认禁止候选；错误身份、无效版本、RPC 结构错误及固定 ref／`.SRCINFO` 不一致仍拒绝。按锁恢复固定候选不新增实时 RPC 前置，未记录的维护信息仍为 `unknown`。base 的既有基础包筛选单独维护，不把其政策扩展为通用解析器前提。

维护状态不写入组件锁，也不把同源同版本同 ref 的已装组件伪报为待更新；确认期间仍重新核对完整来源观察，维护信息或候选变化都要求重新审阅。

单项 CodeGraph 的 Copilot 接入只处理其 MCP，不把共享 Skill 查询成功作为前置。Context Mode 接入仍核验自身命令 Skill、Hook 与相关共享集合。Copilot CLI 卸载会检查所选和仍有归属回执的宿主连接，先撤回连接再卸载包。

定向更新在提示确认前列出包、连接及需要的服务步骤。连接将使用更新后包的原生模板，输出明确说明这一条件；已知现场先校验，确认后再次核验准入，不能把新出现的连接步骤追加到旧批准中。

宿主内核证据无法读取时为 unknown，不默认宣称 native Linux。CCH／tmux 的磁盘配置撤回不证明活动 server 或旧 pane 已换代；需要独立检查实际 live 状态，不能仅据磁盘文件判断。

## 回归范围

`test_preview_admission.py` 覆盖缺 npm、无锁精确接管／错字节、全量 blocked／依赖缺失、Copilot 反向依赖、AUR 正常／孤儿／标记过期／缺维护字段的来源与配方预览、无效 AUR 身份及固定来源不一致拒绝、helper 写前前置、未知宿主、离线发行错误、Taste 帮助、插件确认状态和定向连接步骤的确认前展示及漂移拒绝。`test_copilot_integrations.py` 验证 CodeGraph 不受无关 Skill 清单失败阻塞，并保留 Context Mode 的原生目录注册、撤回与恢复行为。

这些隔离回归不等于冷 Arch／WSL2、跨 UID／HOME 或真实发布成品的首次安装通过。冷环境 G1 及完整成品、真实安装和宿主加载由对应验收 owner 持有；已有受管包或模拟查询结果不补造这些现场证据。
