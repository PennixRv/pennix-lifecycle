# Paseo 插件生命周期接管

目标分支为 `main`，对应根仓任务 `11-23-paseo-plugins-lifecycle-management`。在 Lifecycle 中接管 Chat Polish 和 Phone notify 的固定 Git 提交、启用状态与受管设置。Paseo v0.17.1 的公开 SDK 执行插件变更，配对、凭据、daemon 和 Relay 继续由既有原生入口管理。

按 [CLI 说明](../../README.md#paseo-插件) 使用限定范围的 `pennix paseo-plugins`。复用原有组件锁、事务记录和工具发布流程。验证覆盖固定提交首装、Chat Polish 同提交注册表迁移、Phone notify 原位采用、设置漂移和启停、版本更新和降级，以及解除接管、卸载和断线续接。根仓保留发布和各端验收证据。

更新接入通用 `pennix updates` 与 `pennix update <插件 ID>`。GitHub 稳定发行独立发现，注册来源和设置兼容证据固定在 catalog，三端目标提交固定在共享声明。Paseo CLI 候选同时核验已配置的插件所用 SDK。以 Chat Polish v0.15.5 的升级、回退和三端对齐验收。

通过插件原生界面更新后，用 `reconcile` 接受已生效的版本及设置。它要求可信的原归属和锁，以及现场来源、完整提交、启用／运行状态和全部设置与当前声明一致；只更新管理记录，不再执行升级或设置写入。普通 `update` 仍要求跨版本时保留已验收设置，设置变更在版本更新后单独应用。

## 禁用设置与中断后的运行态

预览披露准确 home、server 及同实例全部工作区共享的插件运行代。替换或停用仅中断该插件的调用和订阅，不据此要求全部 Agent 停机。原生更新的清理警告在命令结果和归档事务中保留；新代就绪不证明旧代可删。后续清理先核暂存、未暂存、未跟踪、忽略文件、子模块、未推送提交及邻居引用，按真实 owner 处置；普通核销或干净 Git 状态不自动授权删除目录。

修改禁用插件的设置不会临时启用插件。Lifecycle 先核对固定 Git 设置合同、原生 `disabled` 状态及运行 catalog 中没有该插件，再按原生 `plugin-settings/<id>/<block>.json` 的 version-1 envelope 和原始字节 revision 比较后替换。没有 catalog 能力、存在运行贡献、设置版本不符或 revision 改变时拒绝，不借短暂启用取得设置 RPC。启用中的插件仍走原生设置 RPC；只有声明明确选择启用时才执行 enable。

设置写后回执丢失，可从同一 server、插件身份、设置值和启用／运行态读回；禁用设置续接仍保持 disabled。安装、更新、enable 或 disable 的回执丢失则保留原事务 pending 操作，不根据相同 `listPlugins` 重放或宣布回退。已接受 U01 的正式 0.19.1／0.19.2 反例证明：运行激活成功后持久化失败，旧清单仍可显示旧 path／running，实际 catalog 已是新束。原生 owner 必须核清实际运行代；当前 SDK 不提供足够运行代证据时，Lifecycle 保留 unknown，不提供跳过开关。

原生成功回执、磁盘安装、daemon catalog 与 App 客户端加载分别取证。catalog 没有贡献只用于否定“仍有该运行贡献”，不冒充完整客户端 UI 验收；源码隔离回归不证明真实设备已加载。
