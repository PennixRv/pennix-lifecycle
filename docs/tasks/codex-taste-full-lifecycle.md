# Taste 完整生命周期接入

本仓库沿 main 实施根任务 `codex-continuation-routing-and-output-convergence` 已接受合同 W4；根合同 revision 为 `37c0b5d78c7345b8a94baa039640a9aec2a5fd699259e05d3281abffd976de72`，用户 D17 已授权完整推进至正式发行、HomeWSL 重装和 Git 收尾。本仓库无 Trellis 项目，沿已有 docs/tasks 记录，不新增任务状态文件或擅自初始化框架。

## 修改边界

新增 Taste 固定资产／只读计划与插件适配，接入既有 Kconfig、catalog、配置 owner、事务／恢复、状态与显式更新。Main 引用由 codex_config 现有 owner 管理，Taste adapter 不成为第二个 Main TOML writer；Codex 原生接口管注册与缓存。不开启根项目 agents，不动 Ponytail、Default、Plan、模型、权限或外部 trust。

固定来源阶段包先作隔离验证，正式 pin／发行遵循根合同的人工体验接受及发行顺序。普通更新只消费本发行 catalog 明确固定的 Taste 来源，不追 latest；首次基线与本次操作前快照分别保留。

## 已核验接口

2026-12-01，临时私有 CODEX_HOME、Codex 0.172.0、Node 本机真实路径：只读 fork 计划可原生登记 `pennix-gpt-with-taste` 并安装 0.1.1；plugin list 给出精确 local source，hooks/list 返回三个 plugin 来源定义，sourcePath 为原生 cache 中 hooks/hooks.json。临时插件与 marketplace 已经原生移除，未写当前用户 trust、未调用模型。

重要兼容事实：plugin Hook `currentHash` 为两个 `sha256:…` 段以 `/` 连接，而不是既有 user Hook 的单段格式。key 为插件逻辑身份，不以用户 hooks.json 的索引计算。

继续原生验证发现：把复合展示值直接写进 `trusted_hash`，真实 hooks/list 会返回 modified，并不构成信任。核对 OpenAI Codex `rust-v0.172.0` 的 `codex-rs/config/src/hook_config.rs`、`codex-rs/hooks/src/engine/discovery.rs:847–892` 及 `codex-rs/app-server/src/config_manager_service.rs:458–485`，原生 writer 将声明摘要与内容摘要分别持久化为 `trusted_hash`、`trusted_content_hash`。因此 adapter 保留原生两个完整段，通过 `config/read` 的 user layer version 与 `config/batchWrite` 提交，禁止猜算摘要或把复合值作为单字段信任。已有其他 owner 的复合旧字段会阻止写入，避免借本次操作顺便归一化外部信任。

## 验证要求

验证固定路径／内容／来源、Node 命令与三事件、外部安装与漂移拒绝、分层启停、首次基线、每个写入间隙中断及更新恢复、信任保留／撤回、原生缓存完整性和真正发行载荷。正常、失败、未运行分别留证，不把 plan／版本字符串或 emitted 当实际送达。

## 进度

- 已实现固定来源计划解析、11 个完整目标、原生注册及缓存只读核验、精确信任、显式模式切换、首次基线、不可变内容寻址意图与同事务恢复；正在接入原生 CLI／Kconfig／配置 owner。未写真实用户配置或部署。
- 隔离真实 Codex 0.172.0 完成 full → disabled → full → uninstall，三事件实际 trusted，关闭时撤回自有信任，保留外部配置与全局 hooks 策略。仅初始化／配置／插件协议，无模型请求。
- 首轮验证暴露的复合信任写法错误与原生删除留下空 table 的语义差异已修正；字段读取、原生 CAS 及排除自有叶子后的外部配置比较分别验证。临时原生注册均已移除。
- catalog 工作区目前是候选归档的精确定位，不是已发布来源；正式提交／发行前必须按根合同回读受测公开资产及实际摘要，不把候选 SHA 当作公开发行通过。
- 完整 Lifecycle 回归正在运行。故障间隙覆盖、修复／迁移、发行载荷、W2 四臂与人工判断尚未完成。
- 两轮完整源码回归均为 475 项通过、19 跳过；后续增加 scoped `status --component gpt-with-taste`，避免组合检查顺便查询其他组件或 SSH 连接。新入口还需随当前差异重跑。
- 另核对原生 add 自动启用的中间状态：重装前同时禁用自有插件并撤回旧声明／内容信任，安装后的自动启用仍无旧信任可用；最终原生 batchWrite 才提交当前精确信任及期望启用。恢复明确识别这一已记录的撤回阶段，不能把中间状态当外部变化或完成。
- 本地候选版本准备为 0.3.63，尚未 tag、push 或正式发行；待构建提交后的真实载荷验证及根行为接受后再发布。
- 当前最终完整源码回归为 476 项、19 跳过，无失败，包含新增 scoped 状态入口及显式开启的真实 Codex 隔离插件／11 个中断点测试；日志 `/tmp/lifecycle-final-source.0GEmYh/tests.log`。此结果不替代构建后载荷、真实四臂、人工作出接受及 HomeWSL 部署。
- 根 D19 在全部四臂、两组 Paseo 和明确限制展示后实际接受行为候选，允许继续正式发行与真实重装。Taste 首个 tag 未形成发行，保留历史后以前进 `.2` 发行；正式 CI `46748021748` 成功，公开下载 SHA-256 `ca5c53c7d3fc23e31c9fa8d549160ad4b6b552048728a3569f8e3c88dcbaf9d2` 与本地确定包一致，SOURCE.json 绑定 `9c17372e2ad831f735a406342ab1eb39b084c0ba`，原 plugin 0.1.1 及五份行为提示不变。
- 本发行 catalog 改为上述正式 Taste 包和已完成 owner 任务的 Skills 来源 `939474273569054ccc88a5e11e3dacde557aedbe`；Skills 运行差异在 `7f0dd573e7bd6f26a49f06877dfeea3f3233a292` 的 CI `46749516984` 已通过，后续仅任务归档，最终来源 CI 另核对。真实原生 Taste 测试改用当前 catalog 的精确 release／commit／摘要，不再从被测归档自填期望摘要或沿用旧测试发行名；新的公开 `.2` 包和最终载荷待本轮完整复验。
- 最终 catalog 与公开 `.2` 包全量复验通过：476 项、19 跳过，含真实 native full／关闭／重启用／卸载及 11 个中断点；日志 `/tmp/continuation-lifecycle-public-final.aWM4el/tests.log`。已将未知归档与已登记来源保持为不同事实，不放宽源码或 trust 校验。下一步从此提交构建 0.3.63 真正载荷，再运行其 bootstrap／重试／恢复／重装检查及正式发行。
- 0.3.63 的正式 CI `46752669266` 成功；公开归档 b44bc077… 与本地 793bf685… 的 69 个成员及完整解压 tar 字节相同，仅压缩结果不同。公开载荷再次通过 bootstrap／重试／恢复／重装检查，HomeWSL 已通过原生 tool update 实装该版本。
- 真实 Home 首装前发现必须修复的当前范围缺口：全量 apply 会根据保留的 SYSTEM_UPGRADE=y 建立系统升级步骤，且无关 Paseo configure 也会入 journal；不能为安装 Taste 临时改用户偏好或直接调用内部 writer。需复用现有定向计划／journal，提供 Taste 与其唯一 Codex Main owner 的受限首装。真实 Native CLI 的全局 plugin list 又因远端 marketplace 查询超时而阻断本地组件，正在按确切 Codex 0.172.0 的原生安装清单 API 查证；不删除冲突检查、不按本地 cache 猜装机身份。0.3.63 已发行，不覆盖其 tag／资产，修复采用下一补丁发行。
- 0.3.64 修复已完成源码验证：`plan/apply --component gpt-with-taste` 只建立 Taste install 与 Codex Main configure 两步，保留系统升级偏好但不执行系统、Paseo 或其他组件动作。既有配置 owner 拒绝其他偏好变更、外部 Main、未固定模型目录与归属漂移；精确目标、输入、未知副作用及中断沿原事务恢复，不重装已验证步骤。全局冲突清单改用原生 `plugin/installed`，自有版本和来源仍由精确 marketplace CLI 核对；远端同名禁用插件也阻止接管。
- 真实 Home 只读候选计划已在 60 秒内返回：Taste missing、Codex pending、system_upgrade=false；未执行写入。483 项全量源码回归通过、19 跳过，包含正式公开 Taste `.2` 的真实 full／启停／卸载、11 个中断点和新增真实定向首装／重复无操作；日志 `/tmp/continuation-lifecycle-0364.CdoEUD/tests.log`。初次新增单元夹具误用配置键、把 Main 写入 TOML 子表的失败已修正并重跑；这不是生产安装成功证据。待从此提交构建真实 0.3.64 载荷、发布和原生应用。
- 0.3.64 本地实际载荷测试通过，但正式 CI `46761048438` 在新增 inventory 单元夹具失败：该测试已模拟 CLI／RPC，却未模拟构造时的 Codex 路径发现，错误依赖 runner 预装 Codex。CI 的 483 项中仅此 1 错误、22 跳过，未构建或发布资产。修正纯单元测试的路径发现；真实 native 测试仍显式执行，不加跳过、不弱化合同。保留 v0.3.64 的失败 tag 与记录，前进到 0.3.65，待完整重验及发行。
- 最终 0.3.65 已正式发布：tag/source `f008add0f1764970f2f5e812f8eed5edf07f6ea5`，CI `46761790672` 成功。本地 483 项／19 跳过，包含真实 Codex 三项显式测试；CI 在未安装 Codex 的 runner 为 483 项／22 跳过。实际公开归档 SHA-256 `61afd364ef0cbb0cfea9a10088aa66019b395cfe54534bfcc59e9d6e6010513a`，与本地构建的完整解压 tar 相同；公开载荷 bootstrap／重试／恢复／重装另 1 项通过。
- HomeWSL 已原生实装 0.3.65，再按受限计划完整安装 Taste `.2` 与 Main；读回 owned／selected／available=true、state=match、mode=full，文件／原生插件／精确信任／Main 分层匹配，重复 apply 为 no-op，journal idle。安装前后排除自有字段的完整配置投影相同，Ponytail、Default、模型／权限及外部信任不变；未升级系统、修改生产 Paseo 或部署两台外部 WSL。
- 根 W5 两个真实 HOME 新入口随后完成 Main 实际加载、Ponytail full、同步问答、压缩和恢复。初次私有核验脚本的“先归档再读旧路径”与“把 daemon stop 的纯文本当 JSON”分别按原生回执恢复审计；六个已完成 native turn 全部复核，无重跑模型或重置计量。完整矩阵最终为 16 个含父子线程、359 次请求。行为接受沿根 D19，限制仍保留：真实 wait 超时未触发 AgentSteer 注入，样本不证明统计性收益。W4 交付完成；根 W5 的最终组合、任务归档与 Git 收尾仍由现有根任务负责。
