# 持久事务的准确恢复

进程中断后，先用 `pennix recover --json` 读取现存事务，再按原 transaction、step 和 owner 可证明的结果恢复。不要删除真实 journal、锁、receipt 或恢复副本来解除阻断。

## 只把实际达到的目标记为完成

`not-started` 证明未执行，`restored` 证明已恢复前值；两者使步骤保持 `pending`，不能释放依赖该步骤的后续操作。Codex 配置、Taste、普通组件和 Ponytail 固定发行都遵循这个规则。`completed` 必须证明目标及必要归属，才能记 `verified`；已经核验的步骤继续跳过。

写锁使用现有 schema 2 journal 的步骤 `observed.lock_write` 保存目标路径和精确前后摘要，不改变 `components.lock.json` 格式。锁原子替换和 journal 检查点之间中断时，恢复只认同一步骤已冻结的字节；外部修改保留现场。Arch 记录步骤还须重验同次原生包完成回执，不因锁已写好就确认原生事务。

npm 的版本和旧 receipt 不足以证明新工件。恢复核对冻结归档中的每个文件；CodeGraph 还核对固定的平台归档。旧的同版本工件不能结算成新候选。

## 保护外部文件和恢复副本

手工 `AGENTS.md` 即使与模板完全相同，没有 Lifecycle receipt 时也保持外部归属。已有完整文件摘要审阅入口仍可明确采用；采用后才允许升级或撤回。

集合迁移在复制备份之前，将旧 receipt、来源与目标写入同一步骤的 `observed.collection_migration`。备份已落而 `migration.json` 尚未写入时，只有这份冻结证据与现存旧树一致，且备份为相同内容的子集，才可续接。未知旧备份、旧 receipt 或备份中的外部改写不会被覆盖。原有直接 owner 调用不借此自动接管已有暂存目录。

## 卸载与旧发行清理独立于活动入口

工具自身卸载复用原有 `release-switch.json`，在改动前保存原入口、原 receipt、发行位置及待删除内容清单。先把发行移到准确墓碑，再撤回入口和 receipt，最后删除自有内容。每一步中断都保留同一次意图，重复卸载可继续；不再尝试把部分删除的目录恢复成活动发行。

清理中断后，只允许删除冻结清单的剩余子集。新增文件、内容或权限漂移、入口替换及 receipt 改写均阻断。清理已经活动的新发行之前的旧目录时，也保留同次切换意图；同一新发行可续接，旧发行不能接手。

入口已经缺失或成为悬链时，从独立、已校验的发行包执行 `python3 -B /path/to/verified-release/scripts/install_tool.py uninstall --yes`。该入口复用同一个卸载 owner，只依赖标准库；没有 `--yes` 或仍有未完成的组件 journal 时拒绝操作。没有同次卸载意图的旧孤立资产保留现场，不凭缺失入口报告已卸载，也不推断旧墓碑的来源。

纯用户级 npm 全量更新、禁用系统升级且没有原生 Arch 事务时，确认摘要不绑定无关的 `real_sync_sha256`。完整 Arch 库存、包解、实际来源候选、配置与锁仍参与核对；真实原生 Arch 事务继续严格绑定原生配置、包工件与同步库摘要。

## 隔离验证入口

所有新增中断用例都在临时 HOME、状态目录、锁及发行树中运行，进程退出后由父进程重新读取磁盘。没有执行真实用户安装、服务操作或公开发布。

| 范围 | 回归入口 |
| --- | --- |
| R003：锁意图、写锁、检查点和 verified 前后退出；外部字节拒绝；原生 Arch 归属记录 | `test_transaction_recovery.py`、`test_noninteractive_updates.py`、`test_apply_journal.py`、`test_component_lock.py` |
| R004：相同版本 A/B 实装与冻结归档；可信旧 receipt | `test_transaction_recovery.py`、`test_npm_recovery.py`、`test_codegraph_bundle.py` |
| R005：Codex 未开始、恢复和完成；普通集合恢复后重试；Ponytail 恢复后保持 pending | `test_transaction_recovery.py`、`test_codex_config_recovery.py`、`test_collections.py`、`test_ponytail_release.py` |
| R006：卸载意图、墓碑、入口、receipt、部分删除和意图清除前后；活动新版下旧目录清理中断与漂移 | `test_release_owner.py` |
| R012：未接管等字节 AGENTS、明确采用、已有归属与漂移 | `test_transaction_recovery.py`、`test_config.py` |
| R030：备份前、复制后、备份 receipt 后及迁移记录后退出；未知与漂移备份拒绝 | `test_collections.py` |
| R081：只改变无关 Arch 库字节时复用纯 npm 确认；实际包解和原生事务变化拒绝 | `test_noninteractive_updates.py` |
| HA06、HA07、COV09：两条基础撤回、四个入口切换断点、确定 no-op、写前拒绝、已核验包不重装 | `test_base_environment.py`、`test_release_owner.py`、`test_noninteractive_updates.py`、`test_audit_regressions.py` |

原生 Arch 用 `PENNIX_TEST_ARCH_TRANSACTION=1` 开启，测试使用临时包根、数据库、密钥及签名包；隔离 makepkg 用例还需 `PENNIX_TEST_ARCH_BUILD=1` 和可用的 bubblewrap。需要公开固定载荷或真实宿主的可选测试，仍按各自显式环境条件启用，不能用跳过结果声称已完成真实加载验收。
