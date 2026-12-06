# 连接尾步与最终有效配置

## 包 current 以后继续原连接

单项 `update <component>` 的包步骤已 verified，而连接仍 pending 时，原入口沿同一
transaction、operation ID、包目标和现场摘要继续尾步，不重新安装包，也不报告 no-op。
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

私有 npm release 的查询和解析共用 tag／资产文件名检查；暂存后还核验内包 name／version、
工件摘要和固定来源。仅改 tag 或内包版本不能使两个入口各自接受不同身份。
普通外部 npm 安装在未批准接管时，仍在任何 npm prefix 写入之前拒绝。

## 磁盘状态不代替当前进程

`config init --json` 输出结构化路径，普通模式仍输出路径。Lifecycle 对空 XDG 使用 HOME
默认目录，对相对或含穿越的 XDG 路径拒绝写入。

Shell 启动文件的落盘不改变已有 shell 环境；CCH runtime lifecycle 不即时 source 活动
tmux server，文件撤回也不证明 live server 已撤回。停止的 Paseo daemon 不表示在线健康
已验证。未知宿主或没有当前进程证据时，保留 unknown，不猜测已使用的服务。
Relay schema 2 的远端／server 身份保护保持不变；各台 WSL 的 SSH 直连与手机 Relay
路线不因本包验证改变。已退役 Tavily／Grok 不重新成为活动探针。

## 尚需原生 owner 提供的能力

以下是当前源码和隔离原生反例确认的缺口，不是已完成的成对恢复：

- **SiYuan 成对提交／补偿。** `pennix-skills` 的 `connection.py` 在自己的私有文件内
  回滚，但 Lifecycle 随后写 MCP 失败时，私有连接可能已经变为 B，MCP 仍是 A。
  现有协议只有 validate／configure／inspect／unconfigure 和 execution-effect，没有
  基于同一 operation 的跨 owner 提交或可校验补偿接口。journal 保留 unknown，
  不证明旧旧／新新成对。需要原生连接 owner 与 Lifecycle 共同确定该接口，不向日志
  导出旧凭据，也不由 Lifecycle 直接写另一 owner 的配置副本。
- **CCH orphan 撤回。** runtime owner 能识别 owned orphan，也能通过 validate；
  当运行文件与 `.tmux.conf` 均缺失时，unconfigure 的预期仍包含 tmux 空文本摘要，
  实际缺失状态不能满足它，原生返回 blocked／restored 并保留 orphan receipt。
  需要 CCH runtime owner 按真实缺失后态完成同一 operation 的撤回；Lifecycle 不删除
  原生 receipt 或手工创建 `.tmux.conf` 来骗过核验。

这两条需主控协调实际源码 owner 后再完成本包接受。其余改动的隔离回归入口为
`test_connection_recovery.py`、`test_model_catalog_lifecycle.py`，并联核既有
secrets／config／Codex 恢复／CCH runtime／Relay／native policy 回归。
这些检查不证明真实宿主已加载、线上 SiYuan 请求成功或正式发行已安装。
