# 计划准备与查询复用

命令开始读取配置、检查计划或暂存固定候选时，stderr 会立即显示阶段。Paseo 的 npm 依赖闭包和原生 SDK、CodeGraph 的主包和 Linux x64 平台包分别计时；失败阶段显示“未完成”，保留原错误及退出状态。这里的完成只指该准备阶段，不代表安装、运行或整个事务成功。

```sh
pennix update --all --plan --json >review.json 2>preparation.log
```

审阅 `review.json` 中的准确候选及影响后，再沿既有 `--confirm` 入口确认摘要。`--confirm --json` 的 stdout 只包含约定结果；普通安装子进程输出和进度进入 stderr。旧交互流程可能先输出预览、再输出结果，其多次 JSON 输出合同不变。

## 只合并同一计划内的重复工作

`_plan` 读取一次配置、catalog 和锁，并将该次 catalog 留给直接的 apply、updates 和 functional check 消费者。消费者不再为了取回 catalog 重新 `_load`。进入下一次 `_plan` 仍完整读取并核对输入，不复用上一计划的载入结果。

`_engine.plan_queries()` 只在一次只读 `_plan` 内复用成功的可执行文件版本和包管理器身份查询。缓存以该计划持有的组件对象及具体版本查询参数区分；退出或抛错即释放。写入组件的身份检查、确认后重新计划、系统升级后的重新计划、冻结候选核对和恢复检查都在新范围执行，不使用全局 TTL。

未选但仍有受管 receipt 的包继续核验实际身份、原生缺失与归属；不会为了少查一次而遗漏卸载、orphaned 或 blocked 后态。L01–L03、L05 的 journal、来源、锁、双 owner 配对和未知副作用保护保持原语义。

## 同输入隔离对照

2026-12-06 以 `9274b90ae5c59d021d028b7550fe693688bc7fba` 为修改前源码，从 Git 只读载入旧模块，与修改后的模块交替运行三次。两侧使用相同的 fixture 生成器、配置、receipt、锁和确定性归档；没有网络查询、真实凭据或生产服务。

- 计划 fixture 调用真实 `_plan`、`_component_status`、`package_identity` 和 inventory。配置载入和无关服务由 fixture 替代，tmux／pacman 是每次等待 5ms 的独立可执行进程。因此，计量只归因身份查询，不用于估计真实 Kconfig 解析成本。两侧都得到 `action=keep`、来源状态 `current`。
- npm 闭包使用真实 npm，在私有 prefix 中安装固定的合成 Paseo tarball。fixture 包含本地 bundled client／server 依赖，npm wrapper 强制 offline。SDK 运行真实 Node 桥接脚本，解析该合成包的公开导出，不连接 daemon。
- CodeGraph 使用真实主包／平台包解析器与完整性校验，登记元数据和下载字节由本地确定性归档提供。主包与平台包的组合身份两侧相同。此项没有测生产网络下载。

下表列出每次实测耗时，单位为毫秒：

| 区间 | 修改前，三次 | 修改后，三次 |
| --- | --- | --- |
| 一次计划及 inventory | 219.777、219.334、229.578 | 92.681、99.204、95.517 |
| Paseo npm 依赖闭包 | 318.320、317.203、307.590 | 317.469、312.571、309.299 |
| Paseo 原生 SDK | 32.776、33.940、31.597 | 33.971、33.985、33.110 |
| CodeGraph 主包解析 | 0.393、0.141、0.129 | 0.219、0.148、0.137 |
| CodeGraph 平台包解析 | 0.090、0.079、0.063 | 0.215、0.160、0.199 |

每次 inventory 的 `_load` 从 2 次降为 1 次；`_plan` 仍调用一次。tmux 版本命令保持一次，pacman 的包版本、可执行文件归属和官方来源各从三次降为一次，合计查询从 10 个进程降为 4 个。该受控负载的中位耗时从 219.777ms 降为 95.517ms，下降约 56.5%；收益来自少做重复身份查询。

npm、SDK 和平台包校验路径没有被跳过，分段样本也不支持这些路径取得性能收益的结论。以上数字不能解释或预测真实主机曾出现的 1–2 分钟等待；实际耗时还受真实依赖闭包、磁盘及网络影响。阶段提示用于定位等待发生在哪里，不承诺固定总时长。

## 验证入口

```sh
python3 -B -m unittest discover -s tests -p 'test_plan_efficiency.py'
python3 -B -m unittest discover -s tests -p 'test_preparation_stages.py'
python3 -B -m unittest discover -s tests -p 'test_noninteractive_updates.py'
python3 -B -m unittest discover -s tests -p 'test_runtime_environment.py'
```

新增回归检查真实 PTY 中慢 stage 完成前已有反馈、包 owner 的真实子进程噪声与 JSON 分离、单计划查询计数、取消选择后的受管包、异常退出后的重新读取，以及写入前发现身份漂移时拒绝创建 journal。npm／Node fixture 检查完整准备仍经过固定归档和原生 SDK。它们不替代正式发行、真实安装或宿主新加载代的验证。
