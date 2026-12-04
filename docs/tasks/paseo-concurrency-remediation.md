# Paseo 并发整改：单实例政策、队列保护与正式安装

本组件任务承担根任务 `../.trellis/tasks/in_progress/12-04-paseo-concurrency-remediation/` 的 L1。
用户已在根 `decisions.md` D11 接受设计 revision
`5edf5e73dd15679a6a13f75fe728f49de564e1cd4d8635016ff83c0d488abdc6`
并批准当前会话串行实施；根原生任务继续管理跨仓阶段和最终接受。
本仓沿既有 `docs/tasks/` 记录，不擅自初始化项目 Trellis。

## 范围与归属

维护当前 `main`。实现只读 `pennix config paseo --json`，将唯一受支持的配置 home
投影给 Trellis，不返回全量配置或秘密，不启动 daemon。沿配置 owner 的既有加载和
快照校验，不增加第二套配置存储或多实例登记平台。

共享组件替换保护核验准确实例、全部委派分页、活动回合、原生队列及 provider
后台工作；历史其他 home 和配置切换必须安全收口，不借政策限制漏过已知资源。
登记官方 Paseo `0.19.1` 和本次 Trellis 正式候选，核对实际 Node >=22.16.0 能力。
工具自身升级、组件重装和恢复继续通过原生计划、精确候选确认和事务记录。

## 预计修改与验证

- `scripts/pennix.py`：只读配置入口和共享组件防护调用者。
- `scripts/paseo_service.py`、`scripts/paseo-skills.mjs`：公开 SDK 观察及有界安全摘要。
- 对应 config/SDK/service/CLI tests、README 和必要 catalog/version：完整正负例及发行身份。

验证包含单 home 匹配／拒绝、旧配置过渡、队列和后台工作未结的拒绝、全分页和坏页、
未知实例、正确关闭后的允许、工具恢复与实际候选安装。根 R1 负责当前 WSL 与真实
双 submodule 的正式组合验收。已知旧版无法提供的新证据须明确分类，不能返回空数据
当作“没有活动”，也不能破坏旧安装来试探。

## 记录

2026-12-04：已建立组件任务。源码基线 `a748dcdd40175aab69ee1fe423802db1e38379f8`，
维护远端一致，fetch 后本地／远端为 `0/0`。

已完成只读单实例配置投影和可选 adapter 的 Node >=22.16.0／内存 SQLite
事务检查。6 项针对性配置／CLI／安装前置测试通过。完整队列／后台工作保护、
配置切换迁移、正式版本登记与发行安装仍在实施，不能据此放行共享组件替换。

已补已关闭委派的公开 queue/background 检查、完整分页去重，以及配置 home、
服务 receipt 旧 home、本用户原生运行实例的保护。配置 init/edit 在切换或禁用前
核验；edit 保留独立原始配置，避免 menuconfig 原地修改掩盖旧 home。tool update
在实际切换前也检查，计划预览不切换；缺 CLI、旧 API 或停止态已知 home 不当作
队列为空。停止态须用匹配版本原生启动后完成 controller 收口，不自行复活实例。

第一次完整套件执行 497 项、跳过 23 项，发现 tool 子命令无 config 属性的错误；
已修正调用者并补工具升级阻断与交互式 home 切换回归。最终套件 499 项：476 通过、23 项依赖外部原生环境而跳过。候选工具版本为 `0.3.70`；正式安装通过原生精确候选选择官方 Paseo `0.19.1` 及 Trellis/core/adapter `0.7.2-beta.30`，不把可变 npm 通道当作冻结安装身份。

发行、当前 WSL 的原生安装及真实数据恢复仍待完成。

D15 经根原生补充合同接受并授权：按动作区分准确停机的纯载荷安装／升级与在线资源接受，避免与既有非交互更新 stopped 前置互相拒绝。准确 stopped 分支允许换包并明确警告“持久队列未核验”，不调用启动或在线清单；缺 pid 字段、错 home 或无法证明停止仍拒绝。工具自身切换使用同一条件；配置 home 迁移／禁用和卸载仍保留严格检查。对应 10 项防护测试和 27 项非交互更新测试通过。实际官方 0.19.1 已停止 fixture 的新 guard 通过，daemon 保持 stopped；原严格配置检查仍拒绝。根维护此补充合同和安装接受，不引入新维护事务或 Paseo 修改。

D15 后最终完整套件为 501 项：478 通过、23 跳过。发行候选仍为 0.3.70，未增加维护调度器、离线队列数据库或自动启动检查。

## 最终交付与接受

2026-12-04：L1 已完成。`v0.3.70` 从 main 的 `8cd96060e5cf0ca50eba5fd276b7ddf82b4c4040` 正式发行，CI `47342902280` 成功，含实际 tar 载荷隔离测试。当前 WSL 通过原生 tool update 的精确计划与同摘要确认安装 0.3.70；新进程 policy/schema/home 正确，recover=idle。

用户完成独立终端生产 Paseo 更新后，CLI/daemon 均为官方 0.19.1，原 serverId 与 home 保持，服务 healthy/current；Paseo、Trellis CLI/core/adapter beta.30 的实际身份与 Lifecycle receipt 匹配。主控通过实际已安装的本发行 `paseo-skills.mjs inspect` 盘点生产实例：两个隔离测试 Agent 执行期间 delegations_open=true，准确 owner 接受并关闭后扫描 3 个 Agent、delegations_open=false；当前普通会话继续运行。

真实未知创建／发送／关闭、队列撤回、后台服务及实例重建验证在独立官方 0.19.1 现场完成；生产实例另通过双 submodule 原目录并发、同语境续接与关闭复验。数据恢复保持原生 0.19.1 兼容入口，不将降回 0.18.2 当作数据库回滚。根 R1 的 verification.md、release-evidence.md 和 closeout.md 保存完整组合接受；本次后续提交仅补组件任务交付记录，不改变 0.3.70 的发行载荷。
