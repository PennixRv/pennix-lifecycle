# 连接尾步与最终有效配置

## 包 current 以后继续原连接

单项 `update <component>` 的包步骤已 verified，而连接仍 pending 时，原入口沿同一
transaction、operation ID、包目标和连接输入摘要继续尾步，不重新安装包，也不报告 no-op。
连接步骤 unknown、包工件变化或配置变化时保留 journal，不能重放或换候选后清除。

新的 apply 连接步骤将原生 `desired_digest` 冻结为 `target.inputs_digest`，执行与恢复
都核对同一输入。journal 不保存秘密正文。旧 journal 沿原有恢复合同处理，不补造其
未记录的输入证据。

SiYuan 的返回值合并私有连接 owner 与本地 MCP owner 的效果：私有连接已 current，
MCP 仍发生变更时返回 changed。撤回后可以保留外部 MCP 字段；恢复核验的是两个
owner 均已释放归属，而不是要求整个 `mcp_servers.siyuan` table 消失。
metadata 读取失败或超时只阻断 SiYuan 目标，不中止其他连接的只读计划。

## 同一最终 provider 供采集、预览与提交

Codex 配置由共同投影函数应用所选字段，并把已取消管理的字段恢复到首次基线。
目录来源采集、候选回读、兼容检查和真正提交均使用该投影；外部字段保持原值。
用户取消自定义 provider 时，采集不得仍指向即将退出的 provider。

有活动 `model_catalog_json` 时，单项 Codex CLI 更新不能证明新二进制与固定目录兼容，
因此在确认与包写入之前拒绝。现有统一 `update --all` 在已批准依赖完成后进入模型目录
检查点，再审阅该二进制和最终 provider 实际产生的新来源。旧目录损坏或来源不兼容
继续拒绝，不刷新旧确认或把 unknown 变成成功。

普通外部 npm 安装在未批准接管时，仍在任何 npm prefix 写入之前拒绝。

## 磁盘状态不代替当前进程

`config init --json` 输出结构化路径，普通模式仍输出路径。Lifecycle 对空 XDG 使用 HOME
默认目录，对相对或含穿越的 XDG 路径拒绝写入。

Shell 启动文件的落盘不改变已有 shell 环境；tmux 文件撤回也不证明 live server 已撤回。
停止的 Paseo daemon 不表示在线健康
已验证。未知宿主或没有当前进程证据时，保留 unknown，不猜测已使用的服务。
Relay schema 2 的远端／server 身份保护保持不变；各台 WSL 的 SSH 直连与手机 Relay
路线不因本包验证改变。已退役 Tavily／Grok 不重新成为活动探针。

## SiYuan 按原 operation 恢复两个 owner

Lifecycle 使用原生 `connection.py lifecycle <action> --json` 的 protocol_version=1、显式 `paired=true` 和 `paired-recovery` 能力。旧 producer 未声明该能力时，预检在任何配置写入前拒绝，不能退回两次单 owner 写入。普通、未配对的 producer 用法保持原合同；未结配对期间，普通 inspect 返回 pending，单 owner 写入拒绝。

配对依次完成两个 owner 的只读预检、非秘密身份冻结、MCP 私有基线持久化、SiYuan 私有写入、MCP 写入和读回、SiYuan complete、MCP 结算。journal 的 `observed.siyuan_pair` 仅记录原请求身份、owner 命令及脚本来源指纹、CODEX_HOME、尝试编号和阶段；不保存令牌、旧私有连接或 MCP 配置正文。SiYuan 自己保留私有连接基线；MCP owner 在 `${XDG_STATE_HOME:-~/.local/state}/pennix-lifecycle/native/siyuan-operation.json` 保留自己的受管字段和归属基线，文件为 0600。两者均先持久化终态身份，再清除私有基线。

第二写拒绝或超时后，Lifecycle 先读回同一 operation。两个 owner 已达到新后态时完成结算；可确认的写前或受控中间态恢复两个 owner 的前值，并将步骤留为 pending／restored，不能将补偿当成配置完成。外部受管字段冲突、配置期间用户禁用 MCP 或结果无法判明时保全两个 owner 的材料并阻断。无关 MCP 配置和归属收据字段在提交及补偿中都保留。

进程退出留下 started／unknown 时，先运行 `pennix recover --json`，取得当前 transaction 和步骤 ID。按实际目标使用已有恢复入口：

```bash
pennix recover --transaction <原事务> --step connection:siyuan:configure --resolve completed --json
pennix recover --transaction <原事务> --step connection:siyuan:configure --resolve restored --json
```

撤回步骤使用 `connection:siyuan:unconfigure`。`completed` 只结算同操作已完成的私有写入及其 MCP 后态；私有写入尚未完成时使用 `restored`。恢复从 journal 取原 operation_id／operation／desired_digest，不重新传输令牌，也不把后来修改的中央秘密当成原候选。错误 owner 命令、CODEX_HOME 或候选拒绝恢复。已经 complete 的私有操作不再允许补偿；若此后出现受管冲突，先处理准确冲突，不能强行回滚或删记录。

`restored` 成功后从原 apply／update 入口继续。只有两个 owner 的前值已证明且步骤仍 pending 时，新的写入尝试才使用同一冻结步骤下的 `.retry-N` operation ID；恢复始终使用原尝试的 ID。旧 journal 没有配对身份时不能仅凭当前配置吻合将 unknown 标为 verified。

旧 CCH 状态栏已决定完整退役，原 orphan 缺口不再继续维护或发版；退出仍须由旧原生
owner 证明后态，不能手删 receipt 或创建空文件伪通过。

`test_siyuan_pair.py` 将真实 producer 和 helper 安装到临时 HOME，与本仓 MCP owner 联合运行，覆盖配对、进程断点、超时、补偿和外部冲突。默认从相邻 `pennix-skills` checkout 读取 producer；独立运行此仓时，可用 `PENNIX_TEST_SIYUAN_OWNER` 指向已接受的 `connection.py`。没有真实 producer 时该联合测试明确 skipped，不能作为配对验收通过。

其余隔离回归入口为 `test_connection_recovery.py`、`test_model_catalog_lifecycle.py`，并联核既有 secrets／config／Codex 恢复／Relay／native policy 回归。
这些检查不证明真实宿主已加载、线上 SiYuan 请求成功或正式发行已安装。
