# Pennix Lifecycle

`pennix` 管理 Pennix 工作流的用户级配置和已登记组件。安装器本身位于
`~/.local/share/pennix-lifecycle/releases/<version>`，入口位于 `~/.local/bin/pennix`。

bootstrap 是独立 Bash 入口：它准备 Arch 基础依赖，从固定 GitHub Release 下载运行包并校验 SHA-256；无需 clone 仓库、Codex 或已安装的 Skill。执行前确认目标账户、完整 `pacman -Syu`、工具安装及后续配置写入均在已有授权内；只批准某个组件不自动批准系统准备，后面的 `plan` 不能补批已经发生的写入。需要逐包审阅时先走原生系统包流程。已有同范围批准不重复询问，原生权限确认仍须履行。

复现已验收部署时，将下面变量替换为该次接受的准确 tag；脚本地址和载荷参数使用同一值：

```sh
release='<本次已接受的固定tag>'
curl --proto '=https' --tlsv1.2 -fsSL "https://github.com/PennixRv/pennix-lifecycle/releases/download/${release}/bootstrap.sh" | bash -s -- install --release "$release"
pennix config init
pennix config edit
pennix plan
pennix apply
```

未预先固定版本的初次发现可使用 `releases/latest/download/bootstrap.sh`；该便利入口不是某个已验收 tag 的复现证据。root 调用必须显式传入 `--user USER`，工具自身卸载使用 `bootstrap.sh uninstall`。bootstrap 只准备工具运行依赖，不安装 AUR helper 或工作流组件。
普通安装拒绝用旧发行覆盖可核验的活动版本。确需回退时，从活动工具运行 `pennix tool rollback --release vX.Y.Z --confirm <归档 SHA-256>`，使用同一官方来源的精确旧发行；先结束待恢复事务并核验共享 Paseo 运行边界。
如果直接下载归档不完整，可从同一 GitHub Release 另行取得归档，再给回退命令加 `--archive <归档绝对路径>`。命令仍在线核对该固定发行的公开摘要，校验本地归档后走同一原生回退事务。

支持范围为 Arch Linux / WSL2 Arch、x86_64。bootstrap 先查询 curl、CA/keyring、系统 Python 和 uv 的系统包是否齐备；齐备时不执行包写入，可直接重建同版本私有工具环境。缺少依赖时仍执行完整 `pacman -Syu`，不以局部依赖升级替代完整系统准备。Kconfiglib、TOML、YAML 按发行内的完整哈希锁安装到工具私有 `.runtime`，不再要求系统 Kconfiglib/AUR 包或全局 pip。普通用户的 HOME 必须与目标账户一致；root→用户调用清空宿主环境。自定义 XDG 目录可在普通用户入口保留。发现未结事务时 bootstrap 先停止，不能用重装清除 unknown。

## GPT with Taste 的固定完整配置

`PENNIX_COMPONENT_GPT_WITH_TASTE` 默认关闭；旧配置省略该项时不改变既有选择。显式选择后，Lifecycle 消费 catalog 固定的 Pennix fork GitHub 归档及 SHA-256，管理完整 Main／Sub、原生插件和精确信任，不调用上游安装器。`codex-config` 是 Main 引用的唯一 writer；Sub 文件不自动注册生产角色。插件登记和缓存由 Codex 原生 CLI 管理，Lifecycle 不手改缓存。

`PENNIX_TASTE_HOOKS=y` 采用完整三事件模式，要求既有全局 Hooks 策略允许。关闭该项时保留完整资产和 Main 引用，通过原生配置接口禁用插件并撤回自有信任，不修改 Ponytail、其他插件或全局 Hooks 策略；省略某个安装参数不表示关闭。

已有受管 Codex 配置时，定向首装只处理 Taste 及其 Main 引用，不执行全量计划中的系统升级、Paseo 或其他组件动作；其他偏好不一致、外部 Main、漂移或未知事务均保留现场。原生已安装插件清单仍核验所有 marketplace 的同名冲突，但不查询远端未安装目录。

```sh
pennix plan --component gpt-with-taste --json
pennix apply --component gpt-with-taste --json
```

普通 apply 只收敛已固定来源，不隐式升级 Taste。显式更新先展示当前来源、候选和精确确认摘要：

```sh
pennix update gpt-with-taste --plan --json
pennix update gpt-with-taste --confirm <当前确认摘要> --json
```

状态分开说明文件、原生登记、启用、精确信任及 Main 引用；这些不证明模型已收到事件或实际体验改善。源内容变化但 plugin 版本未递增时拒绝替换同版缓存。其他同名安装、未知信任、外部 Main 引用或受管文件漂移不会按品牌自动接管；repair 不覆盖未知漂移，也不借修复升级固定来源。

取消组件选择后先由配置 owner 撤回 Main，再移除自有原生登记及文件。显式卸载若仍有 Main／Sub 引用则拒绝，需先修改选择并 apply；保留原引用文件、外部配置和非自有状态。中断沿原生 recover 的同目标、同事务、固定来源证据处理；restored／not-started 只使该步骤可安全重试，不把未应用的期望状态标成 verified。正式发行资产、实际安装与新会话验收仍分别核对。

## 主动项目初始化策略

`PENNIX_PROJECT_INIT_CODEX_TRUST` 和 `PENNIX_PROJECT_INIT_CODEGRAPH` 默认关闭，可在现有声明中分别开启。具备对应能力的 `trellis init --codex` 读取该策略，自动接入明确项目的 Codex 信任、已核验 Trellis Hooks 和 CodeGraph local／索引；显式关闭、未知配置及修改过的受管脚本仍保留。系统安装、普通会话和目录创建不触发项目初始化，也不安装 Git 同步 Hook。

`pennix config policy --json` 只读返回版本化的两项布尔策略，不输出完整配置或秘密，不查询包锁和组件运行态。缺少项目能力由 Trellis 明确报告，系统部署和项目操作仍分属原生 owner。

## Paseo 单实例政策

`pennix config paseo --json` 只读返回版本化的 `instance_policy: "single"`、
规范化 `home` 和配置中的 `enabled`，不创建目录、读取秘密或启动服务。
Trellis 的 Pennix 集成以该目录接入多个 Agent；不同 submodule 可共用同一实例，
不要求各自的数据目录。未配置、读取失败或目标不符时应明确处理，不能静默改用默认实例。
历史其他实例的委派仍须安全收尾，不能借单实例政策跳过共享组件替换保护。

维护范围按实际写集判断：同用户的共享 Skills、命令和配对运行时会影响其他宿主及 CODEX_HOME，升级、路径迁移和退回均须核对，不只卸载如此。切换 Paseo home、禁用或卸载与仅替换已准确停止实例的程序载荷不同；后者的窄例外不证明持久队列为空。普通业务 Agent 运行不是全站停机理由，核验并暂停真正受影响的写者。

安装或升级 `trellis-cli`（含 Core）及可选 `trellis-paseo-adapter` 前，Lifecycle 检查当前 `node` 是否为 22.16.0 或更高版本，并在内存数据库验证内置 SQLite 的事务和逐行读取能力。卸载不依赖这项能力，仍须核对现有委派写入者。

## 盘点和回收

- `pennix system-gc` 只读盘点 Arch 系统和开发缓存。确认缓存可以重建、相关作业已经停止后，用 `pennix system-gc --apply uv`、`--apply pip` 或 `--apply go` 调用工具自己的回收命令。自定义缓存根只盘点。目录占用字节不等于实际释放空间，进程检查也不能保证不会有并发。Pacman 下载暂存先以管理员身份运行 `pennix system-gc --pacman`；确认具体候选后追加 `--confirm <预览确认值>`，执行时持有 Pacman 原生锁。保留完整安装包、诊断、配置、容器数据及其它系统临时文件。
- `pennix workflow-gc` 只读列出工作流资源及原生处理入口。`pennix cache clean` 保留冻结审阅候选和未登记为可删的内容。
- `pennix scratch run -- <命令及参数>` 为单命令提供私有目录，成功后回收，失败保留。多步任务用 `scratch open`、`scratch use` 管理临时范围；正式成果另存。绑定 Trellis 的范围由成功归档回调收尾，交接或 `no_go` 不触发。`pennix config scratch-hooks reminder --json` 审阅提醒配置；传入原生确认值才写入，之后还需在 Codex 中信任。提醒不会删除文件或阻断回合。

## Codex 引用 Hook

如果备用网页搜索的内部编号出现在 Codex 回复中，可在使用该 `CODEX_HOME` 的机器上定向配置：

```sh
pennix config citation-hooks reminder --json
pennix config citation-hooks reminder --confirm <预览返回的-confirm>
```

`reminder` 只在受支持的备用搜索返回可用结果后提醒使用经核验的出处。仅当这个 `CODEX_HOME` 的所有输出端都采用便携引用时，才选 `portable`；它另外在 Stop 检查已知坏标记并最多请求一次改写。原生网页引用可正常解析或出口不明时使用 `reminder`。两种模式都需要现有 `features.hooks = true`；用 Codex 的原生 Hooks 界面检查并信任审阅过的命令，随后在新会话验证。已发送或已保存在历史中的字符不会被 Stop 收回。

撤回时用 `off` 同样先预览、再以该次 `confirm` 应用。预览包含实际前后分组；Lifecycle 不自动扩大信任，不移动其他 Hook 的信任位置，与外部 handler 共组时拒绝整组替换。命令变更后仍须原生信任审阅。对运行中会话使用的 `CODEX_HOME` 不需要重启 Paseo daemon；由新 Codex 会话读取配置。

`0.3.69` 起，引用 Hook 通过稳定的用户级 `pennix` 入口运行，Lifecycle 版本切换不会使该命令失效。已在 `0.3.68` 配置引用 Hook 的用户，用原模式重新预览和确认，并审阅新的 Hook 命令。

## 原生网页搜索

新配置默认明确选择 Codex `web_search="live"`；“保留现有配置（不接管）”不会清除旧的 `disabled`。Copilot 仅使用其原生 `web_fetch`，不承诺独立搜索。Windsurf 代码定位保留。

显式配置自定义 Responses provider 且选择 Live／Cached 搜索时，同时写入原生 `supports_standalone_web_search=true`。后端仍须支持这个接口，以新 Codex CLI 或 Paseo 会话实际搜索为准。选择保留现有 provider 时不改写其元数据，关闭或不接管搜索时恢复该字段的原始基线。

若从旧版本升级时发现私有配置仍有退役的搜索凭据或 Skills 收据，先用原版本的配置和卸载入口撤回旧部署，确认现役组件正常后再升级。新版不接受已移除的凭据组或旧 Skills 后置安装动作。

## 开发基础环境

普通工具安装保持最小默认。显式选择开发基础环境时，使用同一固定发行的公开 bootstrap：

```sh
bash /path/to/bootstrap.sh install --release v0.3.8 --profile development --git-name 'Your Name' --git-email 'you@example.org'
```

这会生成或合并 `development` profile，展示基础范围计划，再要求确认完整系统升级与应用。Git 白名单身份只绑定在目标机，不带入认证。已有工具可使用：

```sh
pennix config init --profile development --git-name 'Your Name' --git-email 'you@example.org'
pennix plan --scope base --json
pennix apply --scope base
pennix check --scope base --json
```

新配置只选择基础能力、共享 pnpm/uv/tmux/tmux-config 和文档组；已有配置仅合并这些选择，保留其他组件和设备专属值。`--scope base` 不配置、卸载或启停范围外的工作流集成和 Paseo。基础包清单由 `references/base-packages.json` 唯一维护；软件继续归 pacman/AUR 数据库，不建立机器级全依赖锁。系统使用 Node.js 24 LTS、官方 pnpm、系统 Rust/Cargo 和 Go，不增加语言版本管理器。base 的基础包筛选要求 AUR 候选有维护者且未被标记过期，不作为通用 AUR 解析器前提；Oh My Zsh 的 VCS 版本由原生 `pkgver` 生成。

稳定公共配置位于 `$XDG_CONFIG_HOME/pennix/base`。Bash 登录文件和 `.bashrc` 共用 `env.sh`，systemd 用户服务使用 `environment.d`。PATH 保留项目 venv 优先级，去重并移除旧 `.npm-global`、无来源 `~/bin`、Windows PATH 及 Codex 临时注入路径。直接执行的非登录 Bash 使用其启动方提供的环境。只有交互且有 TTY 时加载 Starship、ble.sh、bash-completion、fzf 和 zoxide。个性化配置可使用 `bashrc.local.bash`、`STARSHIP_CONFIG` 和 `nvim.local.lua`。Yazi 通过 `PENNIX_COMPONENT_YAZI` 显式选择，默认关闭。

ble.sh 在输入停顿 150 毫秒后以暗灰字显示历史联想，沿用终端背景。按 Tab 打开补全菜单，每页最多 6 行。Bash 窗口通过 ble.sh 原生方式共享历史，未加载 ble.sh 时使用 Bash 内建的历史同步。

plan 展示目标、前后摘要、接管对象和原生设置。迁移已有 Zsh 基础环境时，Lifecycle 更新其受管启动段并保留用户文件。对经审阅的旧受管 Shell 启动文件漂移，将目标绝对路径与当前 SHA-256 写入 `PENNIX_BASE_ADOPT_FILES` 的 JSON 映射。无法匹配已审阅值的差异、符号链接和错误标记会阻止应用。Git 通过原生 include 加载公共偏好与私有身份，保留项目覆盖和认证。tmux 仅升级可证明的上一版受管段，保留外部内容。

基础部署会生成指定中英文 locale、启用本地 Docker 服务并加入 docker 组。通过 Bash 语法和登录 PATH 检查后，设置目标用户的默认 Shell 为 `/usr/bin/bash`。新登录后核验组权限及命令入口。保留现有 Docker 数据，不开放 TCP API。已有 npm pnpm 只有在旧锁、receipt 和实际身份一致时才退出原 owner；精确旧归档作为私有恢复材料保留，官方安装、后置验证及新锁提交成功后才退出。pnpm 迁移中断使用同一事务的 `recover --resolve completed` 续接，或 `recover --resolve restored` 从已核验的旧归档恢复原 owner 和锁；未知系统包归属会阻断撤回，不手写归属。

`repair base-environment` 可补回缺失的自有配置；用户修改继续阻断，缺失软件须回到有完整升级确认的 apply。`uninstall base-environment --confirm base-environment` 精确恢复原配置及适用原生设置，保留软件、文档和共享依赖；Docker 已有容器或镜像时保留服务和组设置。工具自身卸载不删除稳定基础配置。Python ABI 变化时通过同版本 bootstrap 重建私有工具环境，切换或回执失败保留原活动身份。

同设备同用户仅维护一个目标，允许非默认 CODEX_HOME。共享锁和目标登记不随 XDG_STATE_HOME 改变；切换状态目录或目标会阻断，不能绕过已有事务。跨设备只传递 `workflow.config` 的配置意图；目标机重新解析包身份并建立本机锁、receipt、秘密和 journal，不复制这些运行记录。

新机可直接使用仓库内的公开 WSL 默认配置生成主机配置；主机专属 URL、ID 和路径
在生成后编辑，秘密仍单独填写：

```sh
pennix config init --defconfig /path/to/pennix-lifecycle/config/defconfig-wsl
pennix secrets edit
```

已有可信 SSH alias 时，也可以按服务选择性导入固定 owner 凭据文件。该快捷方式只
读取登记的凭据字段，不复制认证文件、URL、ID 或路径：

```sh
pennix secrets import-ssh --alias office-wsl-via-nas --service codex
```

来源已使用 Lifecycle 中央库时，选择精确字段，由可信 SSH 子进程私有管道传送：

```sh
pennix secrets check --json
pennix secrets import-ssh --alias home-wsl-via-nas --field codex.api_key --field siyuan.api_token
pennix secrets check --json
```

中央库仍是私有明文 TOML。`check` 只返回当前配置所需字段及缺失项，包括保留的 Codex provider 已使用本工具 auth.command 的情况。`--field` 与旧 `--service` 来源互斥；接收端核验版本、精确字段集合、重复键、上限和配置未变后一次合并，不覆盖不同的非空值。失败保留原值。源端 `secrets export --private-stdout --field …` 仅供原生受控子进程使用，拒绝终端；**不得把该命令的输出交给 Agent、日志或任务记录**。SSH 使用已有信任，不自动接受主机密钥。OAuth、SSH 私钥、会话、数据库及 Paseo 身份不经此入口复制。

新增的 `PENNIX_COMPONENT_COPILOT_CLI` 默认关闭，旧配置省略时也保持关闭，保留既有外部 Copilot 的两项接入选择。全新设备可显式选择它，通过 AUR 安装 `github-copilot-cli-bin`，随后完成独立原生认证。原生模板检查等待依赖安装，但用户禁用 Hook、外来配置和漂移仍阻断。relay 首装等待 Paseo 原生配置生成独立 server-id 后才登记远端，不复制身份文件。

旧 CCH 状态栏已退役，不再提供安装、配置、凭据导入或运行副本维护。
使用旧版本的其他主机须先保留旧 owner 完成原生 runtime／连接撤回及精确包卸载，
再移除公开配置中的旧 CCH 选择／URL 和私有 `[cch]` 表，最后升级工具；不能先删除
owner 或手删 receipt。通用 tmux 和会话指标插件的 CCHP 接入保留。会话性能和费用使用 CCHP，ChatGPT 账号总览使用 Sub2API 的受限只读管理 Key；配置与 CPA 指标退役顺序见 `docs/tasks/paseo-session-insights.md`。
历史任务记录只描述当时版本，不是当前维护入口。

包步骤已 verified、连接仍 pending 时，从原 `update <component>` 入口继续同一冻结尾步，
不会因包 current 返回 no-op；unknown 仍须按原事务核验。新连接步骤绑定输入摘要，
秘密或连接配置改变不能冒充旧候选完成。SiYuan 两个 owner 的合成效果、外部字段保留及
同 operation 的成对提交、补偿与冲突停止条件见 `docs/tasks/connection-recovery.md`；旧 CCH 分支随退役撤除，
不再发布其修复版本。

单组件更新的原生候选已与当前锁一致时，无 TTY 也返回 no-op，不要求虚假的写入确认。实际变更仍走交互确认；机器确认使用现有 `update --all --plan` 与准确 `--confirm`，以实际计划为准。已选择的 Codex native_config 与该组件更新属于同一事务尾步，分别核验包与宿主连接。

普通 npm 组件首装使用 `pennix plan --component <组件> --json` 和 `pennix apply --component <组件> --json`。只处理已选择的准确组件及其已选择连接，不读取无关组件现场或隐式安装依赖；依赖须已就绪。已有正确受管包不会升级，外部安装、漂移和未知事务仍拒绝。Paseo CLI 首装需要官方 Skills／服务配置，Arch 包需要完整系统升级边界，二者继续使用原完整 `apply`，不能借此入口绕过；受支持集合和 Taste 的原定向入口不变。

非交互全量更新中断且没有未知副作用时，用 `pennix update --all --resume` 续接同一事务。该入口只执行与原候选一致且尚未开始的步骤，已核验步骤不重放；有目录检查点时，仍须先按提示核验目录。

存在活动 `model_catalog_json` 时，单项 Codex CLI 更新拒绝未经证明的新二进制；
使用统一 `update --all`，在依赖完成后的目录检查点审阅新来源。目录采集、预览与提交
均使用恢复首次 provider 基线后的最终有效配置，不拿旧 provider 生成新候选。

`workflow.config` 是带格式主版本的 Kconfiglib 配置文件。`config edit` 和无 TTY
的配置文件路径使用同一个模型；`plan` 只读，`apply` 才改变组件。一次性
`uninstall <component> --confirm <component>` 不修改配置；要永久取消组件，先在
`config edit` 中取消选择，再执行 `apply`。取消选择会保留共享 Skill 集合；显式卸载集合影响同一用户下的全部宿主配置。文档 Skills 仍引用 MarkItDown 时保留其运行环境。
`config init --json` 返回包含 `operation` 和 `config` 的 JSON 对象；普通输出仍是路径。
空 `XDG_CONFIG_HOME` 使用 `$HOME/.config`，相对路径在写入前拒绝。

准备阶段会立即把当前阶段和已用时间写到 stderr；`--confirm --json` 的 stdout
只保留约定结果，包安装子进程的普通输出也进入 stderr。需要保存机器预览时可用
`pennix update --all --plan --json >review.json 2>preparation.log`。
同一计划内复用组件身份查询，确认、候选变化、恢复及写入后的重新计划仍重新读取；
阶段计量与隔离对照见 [计划准备与查询复用](docs/tasks/plan-preparation.md)。

文档阅读可选择 `PENNIX_DOCUMENT_READING` 分组：MarkItDown 的四项 extras 和固定附加 Python 库共用一个 uv tool 环境，配合 Pandoc、LibreOffice、Poppler、中英文 Tesseract 数据及 Noto CJK 字体。各依赖仍可独立选择；默认配置不自动开启此组。现有外部系统包只验证原生包名、来源及可执行文件归属，保持 external，不写接管 receipt，也不因取消选择而卸载。首次缺包遵守完整系统升级门禁。

已受管的 Arch 包需要同版重装时，先运行 `pennix repair <组件> --plan`，再用 `--confirm <审阅摘要>` 执行。官方包使用锁定的仓库工件及分离签名；AUR 包使用管理员已批准的同版本、同配方提交和签名工件。两条路径都要求配套的特权执行器，且只允许一项同版重写、零删除。执行回执缺失时，用 `pennix recover` 核验，不能把版本相同当作重装完成。

`package.extras` 是 uv extra 名称数组，`package.with` 只接受 `name==version` 固定需求，`package.imports` 映射所需模块和发行包名。安装、升级与恢复都从同一 catalog 生成参数；状态检查核对 uv receipt、入口归属、实际导入及固定版本。`package.identity_only=true` 仅用于无可执行入口的官方系统包；`external_satisfies=true` 仅允许已核验的外部官方依赖保持原归属。`resolve_dependencies=true` 允许 Pandoc、LibreOffice 和字体在已确认完整系统升级的边界内，使用 pacman 对固定签名本地包作原生依赖预览和安装；共享间接依赖由 pacman 管理，不伪造单独 Lifecycle 归属，也不在回退时递归删除。普通 npm/uv 包和有原生配置的组件不能使用这些系统包策略。新增组件还须登记 APPLY_ORDER、候选解析器和 Kconfig/defconfig，现有闭合集合测试负责发现遗漏。

catalog 的 `components.*.owner` 表示组件部署责任，三套共享 Skill 集合均由 `pennix` 管理；实际动作由 `adapter` 及其已声明入口分派。它不同于 `configuration_targets.*.owner` 的原生连接协议标识，不能因方法名称相同就互换程序字段。

固定 AUR 候选只在同目标、同事务已核验完整系统升级时，通过原生 `makepkg --syncdeps`
补齐声明的依赖。普通 repair 或单组件 update 没有该边界时不自动补依赖。缺失 AUR
包的首装中断可用 `recover --resolve completed` 沿冻结候选续接，须保有同次完整升级
证据，并在实际安装、精确身份及归属验证后才能核验步骤；包缺失本身不释放 unknown。

用户 Skill 集合保留 `pennix-skills` 和 `pennix-skills-extra` 层级，统一安装到
`$HOME/.agents/skills`，同一用户的宿主配置共用这份内容；CODEX_HOME 继续管理
配置与认证，不选择集合版本。旧 CODEX_HOME/skills 集合由 `pennix repair <collection>`
在原锁定提交迁移，`pennix update <collection>` 单独升级来源。plan/status 显示
`migration-required` 时先 repair；未知归属、内容漂移和新旧目标冲突拒绝覆盖。
迁移中断保留私有恢复副本及 journal，由 `recover --resolve completed` 核验并续接。
取消一个配置中的集合选择保留共享资源；显式卸载集合会影响此用户的全部宿主配置。
主集合升级在前置检查失败时记录无副作用。旧工具留下的单步升级未知事务，可用
`recover --transaction <事务> --step pennix-skills:upgrade --resolve restored` 请求核验：
只有原锁、完整集合、命令归属及原配对运行时均匹配时才归档为已恢复，目标升级仍未完成。
内容漂移、配对失败或锁变化均保留事务，不提供强制清除入口。
Context Mode 的三个命令 Skill 由其原生计划渲染，Lifecycle 按新旧回执核验和迁移，
卸载单个宿主接入时保留可能仍由其他宿主使用的共享 Skill。

### 演示制作：配对安装与上一代恢复

主集合的新演示入口为 `pennix-pptx`，旧 `pptx` 名称完整退役，读取能力保留。首次安装可用
`pennix plan --component pennix-skills` 审阅，再运行同作用域 `apply`；已有集合升级仍走
`pennix update pennix-skills` 的同次 TTY 确认，不全机 apply。

`pennix status --component pennix-skills --json` 只查本地主集合及 `pptx_runtime`。
ready 表示固定制作载荷、私有解释器、依赖和字库与集合配对；旧集合为 not_applicable，
错误或缺失不返回可误调用的路径。状态不安装、不修复、不联网探测其他组件。

制作载荷和 Lifecycle 工具分别发行。MiSans 从小米官方按协议为各设备取得，不进入公开
载荷；本软件使用 MiSans 字体。思源宋 SC 与 JetBrains Mono 保留各自官方许可。字库、
依赖、原生图表／表格及工作簿、备注和离线渲染在切换前实际验证，首次制稿不再下载。
原只读不要求制作载荷，MarkItDown 保护同时识别新入口和恢复点的旧 `pptx`。

`pennix repair pennix-skills --restore-previous --plan --json` 审阅与当前集合配对的
唯一上一代；确认相同摘要后以 `--confirm` 执行，恢复集合、命令和准确锁，复验其运行时。
首次安装前态为空时撤回本次集合。不能指定任意 ref，不能手改回执；失败保留原生事务。
若工具也需退回，先恢复集合、确认可用，再使用工具原生 rollback。已有编辑或渲染进程
先自然结束，不能为更新终止其他会话。

Copilot CLI 接入必须显式选择 `PENNIX_TARGET_COPILOT_CONTEXT_MODE` 或
`PENNIX_TARGET_COPILOT_CODEGRAPH`，两项默认关闭；`PENNIX_COPILOT_HOME` 决定实际配置根。
`PENNIX_CONTEXT_MODE_CODEX` 保留既有 Codex 默认选择，程序安装可与宿主接入分别管理。
CodeGraph 从原生 global installer 取得 MCP 和 Codex 分层路由 Hook 定义，不创建索引。
Codex 的两个 handler 由 Lifecycle 通过真实 `hooks/list` 核验身份和当前摘要后配置确切信任，
保留其他 Hook 的顺序与信任；更新迁移旧 MCP 回执，失败按原字节撤回，漂移拒绝覆盖。
项目仍须由宿主信任且有本树独立可用索引；不自动初始化、同步或重建图。
CodeGraph 接入的 `current` 只证明配置与信任；新 MCP server 的加载代和下一模型 turn 仍须分别验收，旧线程 ACK 不证明新载荷已加载。
Context Mode 使用固定包的
`setup --print copilot-cli --json` 计划，核验四类 Hook、三个命令 Skill 和 MCP 后再执行；
不复用 Codex TOML、Hook 信任或认证。共享命令包含各宿主的原生工具名，私有命令仍由原生发现。

Copilot 回执和目标登记按宿主、组件、实际目录区分，历史 `native/{key}.json` 只属于 Codex。
共享集合缺失时通过 `copilot skill add <目录>` 登记，记录新增项并精确撤回，不复制集合。
plan/status/check、组件 update/repair、取消选择后的 apply 与 recover 共用原有锁和事务。
repair 只恢复缺失的自有内容；未知编辑、回执损坏、用户禁用或管理策略禁用均保留现场。
失败的 configure 可沿原生 recover 恢复已记录前值，未完成的撤回只继续核验精确移除；
不调用 Context Mode 全局 remove，也不覆盖其他 MCP、用户 Hook 或已有目录登记。

与 `workflow.config` 同目录的 `components.lock.json` 记录每个动态组件已核验的
来源、版本、提交或发布引用和摘要。它由 Lifecycle 原子写入，不应手工编辑。首次
安装缺少锁时，`apply` 只解析一次当前候选，完成安装和后置核验后写入锁；已有可信
receipt 会先回填锁。已有安装缺少可信 receipt 时，`apply` 会阻断并要求先完成归属
核验。显式开启 `PENNIX_ADOPT_EXISTING_PACKAGES` 后，普通 npm／官方包可接管同来源、同版本的安装：预览冻结候选，npm 另核对已装文件与固定归档，执行前再次核验，然后在原事务中写 receipt 和锁，不借接管升级。无法证明来源、版本或载荷时保持 blocked。AUR 配方不能证明既有二进制的构建来源，不走这条普通接管路径。

已有可信 receipt 的锁回填、旧 pnpm 来源迁移、Ponytail 专用接管以及共享集合路径迁移各有原生入口，不以通用接管代替。普通 `apply` 按锁执行，不自动升级；明确升级使用
`pennix update <component>`，该命令先展示精确候选和影响，再在同一次交互确认后
执行单组件替换。

普通单组件更新需要同次 TTY 审阅与确认，不支持将它的交互提示拆成独立机器审批。Context Mode／CodeGraph 更新会在确认前列出所选 Copilot 连接的 configure 步骤；确认后的 journal 使用同一份步骤，并重新检查连接准入。没有选择该连接时不追加步骤。CodeGraph 的 Copilot 接入不查询或修改无关的共享 Skill 集合；卸载 Copilot CLI 前，须先撤回仍选择或仍受管的宿主连接。

CodeGraph 平台包下载不完整时，可从其正式发行取得同版主包和 Linux x64 包，放入同一目录，然后执行 `pennix update codegraph-cli --version <精确版本> --codegraph-artifacts <目录>`。保留正式工件名 `pennixrv-codegraph-<版本>.tgz` 和 `pennixrv-codegraph-linux-x64-<版本>.tgz`。该入口仍须读取登记 npm 仓库的元数据，逐包核验完整性、包名、平台和版本，再展示与普通更新相同的审阅计划；缺包或字节不符时不安装。

Trellis CLI、Trellis Paseo adapter 和 Paseo CLI 的新安装及明确更新固定 npm 传递依赖。
计划显示 `npm_closure`，绑定登记 Registry、当前平台的锁文件及安装脚本白名单；确认时若重新解析出的锁不同，需重新审阅。安装用 `npm ci`，原有全局命令由 npm 链接到 Lifecycle 保留的依赖树，恢复时核对同一棵树及原发行归档。已有仅固定顶层归档的锁仍可用，明确更新或对同一版本执行 `pennix update <组件> --version <当前版本>` 后才取得传递依赖锁。

Arch/AUR 在外部升级后，使用 `pennix reconcile <component>` 显式接受当前精确身份。
它核对既有 receipt、旧锁、包名和可执行文件 owner，只同步记录，不安装、升级或降级。
官方 pnpm 回执使用 pacman 的完整包版本（含打包修订），不使用 pnpm 解释器报告的版本。
如果旧发行留下同源、同版的单步 `pnpm:adopt` 事务，从支持该步骤的正式发行运行
`bootstrap.sh recover --release <tag> --confirm <事务 ID> --config <原配置绝对路径> --step pnpm:adopt`。
该入口使用冻结目标和可信回执续接，不替换当前工具或重新安装系统包；事务空闲后再更新工具。
`pennix reconcile paseo-cli` 也支持收敛已受管的正式 npm 包：要求旧锁与本机 receipt
一致，并核对登记目录中的包文件与当前版本的官方 npm 工件。确认后仅更新锁及 receipt，
不重启 daemon；中断后从同一入口复核已冻结的同一工件。其他 npm 组件不适用。
`outdated` 保留兼容字段，表示实际身份与锁不相等，不代表实际版本更旧；输出另列实际
身份、锁定身份及既有受管记录。

`pennix update --all --plan --json` 是只读预览。包含 Arch 更新时，非交互提交要求
管理员独立审阅和部署 `/usr/lib/pennix-lifecycle` 的固定执行器，并准备与候选一致的
真实同步库、受信包工件及分离签名；普通 bootstrap 和 `tool update` 不部署这套特权载荷。
缺失或无法核验时，预览仍返回完整步骤，状态为 `blocked`、`execution_ready=false`，
并在 `blockers` 中列出具体原因与下一步，不签发 `review_sha256`。退出 0 只表示预览
成功，不表示可以执行；`--confirm` 仍拒绝，且不会创建事务、安装执行器或降级到旧路径。
系统本身尚无更新时，不需要为纯用户级组件更新部署 Arch 执行器。

没有管理员准备的固定执行器时，可在真实终端单独运行 `pennix plan --scope base --json`、
`pennix apply --scope base`，确认系统级完整升级的宽范围。此入口运行 `pacman -Syu --noconfirm`，没有第二次精确包清单确认，不能替代逐包审阅。需要先批准精确包事务时，应由管理员准备固定执行器、工件和签名，或先在原生 pacman 交互中审阅并完成系统升级，再生成新的 Lifecycle 候选。

`--scope base` 不启停范围外的 Paseo；它不是 `--confirm` 的自动回退，AUR 仍须另走其构建、审批及安装流程。准备或升级后必须重新预览，不复用旧摘要。固定执行器的构建和信任边界见
`docs/tasks/noninteractive-upgrades.md`。

Ponytail 只接受原上游的公开正式发行。Lifecycle 生成专用的本机 Marketplace 清单，
以完整提交固定 `ponytail@ponytail`；安装仍由 Codex 执行。`status` 分别显示登记、
实际载荷、锁和正式发行标签。同名标签改变、归档摘要冲突、共享或未知登记、用户禁用
均停止；不使用 `reconcile` 接受未发行载荷，也不以相同版本号判定安装成功。

旧受管 Git Marketplace 必须先执行 `pennix update ponytail-plugin --json`，审阅旧登记，
实际旧载荷、正式候选和 `review_sha256`。确认时使用
`pennix update ponytail-plugin --confirm <review_sha256>`；普通 `apply`、`repair`
和 `update --all` 不隐式迁移。中断后用 `pennix recover --json` 查事务，再传入
同一 `--transaction`、`--step` 与 `--resolve completed`（续接）或
`--resolve restored`（精确回退）。找不到已验证的前后值时保留现场。Lifecycle 不改
Hook 信任；需要复审时由使用者在 Codex 原生界面处理。

npm 组件可用 `pennix update trellis-cli --version 0.7.1-beta.0` 选择精确版本，仍由
登记的 registry 校验版本、包名和完整性，并沿同一次确认、事务、锁及 receipt 完成
替换；不修改组件的默认通道。此参数不接受 tag 或版本范围，也不适用于非 npm 组件。
恢复未完成的 update 时，指定版本必须与事务已确认目标一致；省略参数仍恢复原目标。

当前外部 Copilot CLI 的单项接管：`pennix update copilot-cli --takeover --json`。
只支持经过审查的 HomeWSL AUR `1.0.114-1 → 1.0.116-1`；预览核验两个固定提交的载荷、
现役文件、单包事务及 Hook。使用原摘要加 `--confirm` 才替换，替换通过后才记录回执和锁。
遇未知结果先用 `pennix recover --json` 核验；相同摘要仅能在已证明目标载荷全部实装时
完成记录，不重放包管理事务。已核验退回工件留在本机私有状态目录。

#### Paseo 插件

`pennix paseo-plugins` 管理 Chat Polish、Phone notify 和 Paseo 会话指标。设置
`CONFIG_PENNIX_PASEO_PLUGIN_PROFILE` 为共享声明的绝对路径后，以同一份 JSON 声明
在每台主机运行 `plan` 和 `check`。可从已审核的基线主机用
`pennix paseo-plugins capture` 提取声明。声明仅保存已审核的 Git 提交、插件启用状态和
受管的主机级设置。组件锁、本机回执、配对、凭据和事务仍由各台分别保存。

写入命令先预览并返回确认摘要，再用 `--confirm <摘要>` 执行同一操作。已有插件使用
`adopt <插件 ID>`。Chat Polish 的注册表来源切换会先记录原设置，再以同一提交原生复装、
恢复设置并校验。Phone notify 的同源同提交可原位接管。新安装和已声明设置变更使用
`apply`，外部漂移用 `repair <插件 ID>`。修改声明中的启用状态可暂停或恢复插件。

预览中的 home、server 和共享范围指向准确实例。同一实例的全部工作区共用插件运行代，替换或停用会中断该插件的在途调用及订阅；这不表示所有 Agent 都应停止。按实际使用安排维护窗口，不把单插件当成单工作区。原生更新成功但旧代清理失败时，结果和归档事务保留 `warnings`；新代已生效不等于旧代已清理，不自动递归删除残留。

通用 `pennix updates` 在 `paseo_plugins` 中展示登记 GitHub 源的稳定发行 tag、精确提交、
已装提交和声明目标。`pennix update --all` 显示同一信息，Git 插件仍沿单项确认执行。目标由操作者写入共享
声明，使用 `pennix update <插件 ID> --json` 预览，随后用 `--confirm <摘要>` 逐台执行。
原来的 `pennix paseo-plugins update` 入口等价。候选和回退提交均从登记 Git 源取得，
核验原生插件 ID 及受管设置实现，使用 Paseo 原生预览和更新。设置实现变化时需要重新验证
迁移和回退。Paseo CLI 升级会对已配置插件声明预检公开插件 SDK。
Chat Polish 从 `v0.16.4` 迁移到 `v0.19.0` 时，运行中的 Paseo daemon 必须至少为
`0.18.2`。保留原声明的启用状态和设置，仅新增 `timeline` 的 `mentions`、`stash`、
`fileRefs`、`fileLinks`（均为 `"on"`）以及 `uiTracking`、`codeTracking`（均为 `0`）。
回退时使用原版声明；确认迁移完成后如需调整新增设置，另行预览并应用设置变更。
从已受管的 Chat Polish `v0.19.0`（`4ad7bcce`）升级至已审查的 `v0.21.0`
（`34dabcfe`）前，先确认实际 daemon ≥ `0.20.0`。在共享声明中只更改提交，
完整保留启用状态、主题和 timeline 设置；回退时恢复该声明的旧提交并重新预览确认。
从 `v0.21.0`（`34dabcfe`）升级至 `v0.21.2`（`603dfa4a`）时，除声明的提交外，
仅在 `theme` 增加 `"bubble": ""`，保留 Paseo 默认消息气泡配色；其余主题、timeline
设置与启用状态不变。回退时恢复原声明（不含 `bubble`），重新预览并确认定向更新。
从 `v0.21.2`（`603dfa4a`）更新到已核验的 `v0.21.3`（`ba5e09ac`）时，只改提交，
保留全部主题、时间线设置与启用状态；回退到 `v0.21.2` 同样只恢复提交。
`reconcile <插件 ID>` 只接受已严格达到共同声明的外部版本变化。单个插件暂停时，
由已核验的本机设置文档提供读取。启用中的设置写入使用原生 RPC 和 revision；禁用设置只有在固定设置合同、原生 version-1 存储及运行 catalog 均可核验时，才按原始字节 revision 比较后替换同一设置文件，不临时启用。恢复启用后仍由原生接口校验。

已停用的插件先应用声明的设置，再启用。原生首装接口会立即加载插件，不能原子预设停用或非默认设置；这类首装和来源切换在首次加载前拒绝，不先加载后补救。默认启用且设置与已审核源码默认值一致的安装保持可用，仍核验固定提交与设置合同。

从共享声明移除某项后，可用 `detach <插件 ID>` 释放归属并保留安装。
`uninstall <插件 ID>` 需要当时仍有归属证据，Paseo 会同时删除该插件设置。
使用 `pennix recover --json` 看未完成事务，用
`pennix paseo-plugins recover --confirm <事务 ID>` 按已记录状态继续。
普通静态文件动作在写入前将准确路径和前后摘要存入原事务，丢失回执后可由 `recover --resolve completed` 核验全部后态。全部前态只证明未执行或已恢复；混合态或未知字节保留事务。确需放弃已证明无副作用或已恢复的整笔计划时，使用 `recover --transaction <事务> --step <步骤> --resolve restored --close-rejected`；证明未执行时将 `restored` 换为 `not-started`。原生入口要求其余步骤也未执行，且没有已完成写入；不加该选项仍保留原计划供续跑。
若旧工具的事务阻止替换工具，先从已核验且支持该恢复入口的固定发行运行 `bootstrap.sh recover --release vX.Y.Z --confirm <事务 ID>`。它不安装系统依赖、不替换活动工具、不重放插件动作。原锁、配置、插件声明或归属不同，或缺同一 daemon 上的原生完成回执时，保留原事务。常规恢复输出的 `tool_transaction` 独立显示工具自身的发行切换状态；`state` 和 `transaction` 仍描述组件事务。

若决定保留原插件，可为同一 `bootstrap.sh recover` 加 `--retain-previous`。仅当受支持的同一 daemon 已结清排队的插件更新、仍运行原来精确的插件和设置、没有遗留安装代或暂存，并且原锁及归属回执不变时，工具才原样保留旧插件与锁，并归档旧事务为 `retained-previous`。这不认定旧更新已完成，也不会重放它。后续升级须另做原生预览。
命令作用范围限定在已登记的 Git 插件。
设置写后丢回执须读回准确值和启用／运行态；安装、更新或启停的原生运行代回执丢失时保留 unknown，不因清单相同重放或声称回退。详见[插件中断与运行态](docs/tasks/paseo-plugins-lifecycle.md#禁用设置与中断后的运行态)。

会话指标插件的 ID 为 `paseo-session-insights`，声明中的 `settings` 为 `{}`。接入 CCHP 时，在配置菜单的 Paseo 选项中启用会话指标 CCHP 取数，并填写控制面 HTTPS 源地址和推理密钥 ID。通过 `pennix secrets edit` 在私有 `secrets.toml` 的 `[cchp]` 中填写 `usage_token`。令牌需要目标组织的 `usage:read` 权限。切换令牌后，符合目标 `PENNIX_PASEO_HOME` 的插件服务端会在下一次配置刷新中取得新值。

接入 GitHub Copilot 指标时，先核对 Viewer 能看到完整的当前额度周期，并且没有启用按密钥隔离。然后在 Paseo 配置中启用 Copilot 取数，填写 Viewer HTTPS 源地址（不包含接口路径），通过 `pennix secrets edit` 在 `[copilot]` 下填写现有 `viewer_key`。这是网关的 Viewer Key，不是 GitHub 上游 Token。用 `pennix secrets check` 检查字段；要从另一台受信 WSL 转入时，只选择 `pennix secrets import-ssh --alias <源主机> --field copilot.viewer_key`。

#### Paseo 工作流 Provider 工具

在 `workflow.config` 启用 `CONFIG_PENNIX_PASEO_MANAGED_PROVIDER_TOOLS`，并在
`CONFIG_PENNIX_PASEO_MANAGED_PROVIDER_IDS` 中列出确切 Provider ID。对尚无持久覆盖的
Provider，预览会从目标 Paseo 实例的原生目录核实 ID，然后才允许建立最小字段覆盖；
撤回时仅移除由此策略增加且没有用户内容的字段。
再运行 `pennix config paseo-tools --json`，以本机返回的 `confirm` 值确认：

```sh
pennix config paseo-tools --confirm '<该次预览的 confirm 值>' --json
```

策略修订 1 只为选中的 Provider 禁用 AI 可见的 `create_agent`，不影响人工新建、Teamwork 或
SDK 委派。命令只写持久配置，不调用 daemon 重载；重载后用新会话核验工具列表。取消选项后按
同一流程预览和确认即可撤回本工具添加的条目；用户已经禁用的工具会保留。发现受管列表已被
外部改动时，命令会停止并提示对应 Provider。

启用 `PENNIX_SYSTEM_UPGRADE` 时，`apply` 会在完整计划中显示并确认
`sudo pacman -Syu --noconfirm`；缺少或更新 Arch/AUR 组件时，必须沿这条同次确认的
路径执行。Lifecycle 变更会在私有状态目录写入 journal，步骤只有完成后置核验才标记
为 verified；副作用状态未知时保留 journal 并阻断自动重试。`update` 只能在当前
owner 的完整恢复事实成立时恢复原先确认的目标；版本相同不足以释放 unknown。
repair 和 uninstall 同样写持久事务。系统升级后只刷新原生 official 包记录，重新计划剩余步骤；不为外部改变的 AUR 包补造受管记录。

缺少 npm／uv 或 AUR helper 构建前置时，计划给出阻断原因，apply 在创建 journal 前拒绝。全量精确更新预览复用 apply 的依赖与连接准入；即使包没有变化，所选依赖或连接仍 blocked 时也不签发可确认摘要。Paseo 插件更新仅在当前状态可执行时返回 `confirm`；`unselected` 先要求修改共享声明，`current` 返回 no-op。通用 AUR 来源和配方预览列出维护者、孤儿状态和过期标记，缺字段保持 `unknown`，不因孤儿或标记过期默认拒绝；来源可查询不代表已构建、已安装或已通过冷机验证。

`pennix recover --json` 只读展示事务。带 `--transaction <id> --step <id> --resolve <not-started|completed|restored>` 时，在同一目标锁内重新核验：未执行须由 pending 状态或原生 none 回执证明；restored 须有同一步骤的恢复事实；completed 须证明原生后置条件并补齐必要锁记录。未执行或已恢复前值的步骤保持 pending，不归档为已完成；只有目标实际达到后才记 verified 并按完整事务归档。没有 force 清除未知副作用的入口；证据不足保留现场。

活动 Paseo 委派会在共享组件包写入前阻止更新，并保留可继续的步骤。旧版若将一次独立的 Trellis CLI 或 adapter 更新留为 `unknown`，可用新版 `recover --resolve not-started` 核对同一事务、旧锁、实装身份、归属回执和正式旧载荷。全部一致才恢复到 pending；收口委派后继续同一精确 `pennix update`。已替换或有漂移的安装不能按未开始处理。

定向 AUR 升级将下载、构建与 Pacman 写入分开记录。下载或构建中断时，`recover --resolve not-started` 只有在旧锁、实装和归属回执一致且能证明未进入包写入时，才让该步骤回到 `pending`。旧版没有写入检查点时，还须核对标准 Pacman 日志：能定位同一旧包的实际安装，且此后无该包的安装或包写入尝试。日志截断、包身份变化或已进入写入时保留 `unknown`。活动旧版不支持此核验时，可从支持恢复的固定正式发行运行 `bootstrap.sh recover --release <tag> --confirm <事务 ID> --config <原配置绝对路径> --step <组件>:upgrade`。此操作不替换活动工具或安装软件；核验后用 `pennix update <组件>` 继续同一冻结候选。

写锁前，journal 记录同一步骤的精确前后摘要。锁已落盘但检查点中断时，同次 `recover` 可核对并接回；非冻结字节、不同目标或缺少 Arch 原生完成证据仍拒绝。npm 恢复还须核对冻结归档与实装文件，CodeGraph 包须同时核对平台载荷。同模板字节的手工 `AGENTS.md` 没有 receipt 时仍不接管；显式采用继续使用已审阅的完整文件摘要。

工具自身卸载的持久意图复用原有 `release-switch.json`。中断后重试 `pennix tool uninstall --yes`，可识别缺失入口、原入口悬链及部分删除的自有墓碑；外部文件、改写的 receipt 或内容漂移会阻断。新发行已活动而旧目录清理中断时，保留同次切换意图，以同一固定新发行的 bootstrap 续接；旧发行不能接手。恢复实现与隔离断点验证见 [事务恢复说明](docs/tasks/transaction-recovery.md)。

同版私有 Python 环境重建中断时也使用同一固定发行的 bootstrap 续接，不依赖中断的解释器。恢复会核验旧环境与新回执；未完整构建的目录保全在发行数据目录下的 `runtime-interrupted-*`，不会作为活动环境使用。
若 `pennix` 入口已经缺失或成为悬链，从独立且已校验的发行包运行 `python3 -B /path/to/verified-release/scripts/install_tool.py uninstall --yes`。这个原生入口只需标准库，不依赖待删除的私有运行环境；它仍会拒绝未完成的组件 journal。
若旧 `apply` 仅剩 Paseo 服务步骤为 `started` 或 `unknown`，且配置、锁未改变，
配置步骤已核验，当前 unit、daemon、配置及 Skills 同步均达到期望，重新执行 `apply`
只核验并结束该旧事务，不重启服务，也不执行新计划；其他未知步骤仍保持阻断。

秘密位于 `secrets.toml`，由 `pennix secrets edit` 打开并以明文编辑，文件权限为
0600；其中只保存凭据字段，普通 URL、ID 和路径属于 `workflow.config`。JSON 输出
不会包含秘密值。

Windsurf 可显式开启 `PENNIX_WINDSURF_OWNER_CREDENTIAL`，不再要求中央 `windsurf.api_key`。
缺专属文件时由 Windsurf owner 原生 Devin resolver 导入；秘密不经过 Lifecycle 进程。
既有中央模式保持兼容。外部文件、漂移、环境覆盖或不安全权限会阻断，不自动接管。

catalog 的 `configuration_targets.windsurf.secrets` 仅描述中央输入映射，不是专属凭据模式的必填清单。显式选择原生 owner 模式时，按其原生条件核验，不据此要求新增中央 Key 副本。

连接 owner 通过原生 validate 复用自己的输入与安全校验，声明协议能力，执行回执绑定事务步骤身份。validate 不创建目录、不写 receipt、不请求网络；超时、旧协议、错误身份或响应不完整均保留 unknown。孤立 receipt 只有在目标缺失和归属可证时才受控撤回，不把外部文件当成自有文件。取消 Windsurf 连接只移除自有凭据副本和 receipt，保留中央输入与 Devin 登录。

Paseo 自启 unit 只在用户 manager 启动时执行一次原生 `daemon start`，不持续管理 daemon。
登录自启无需开启 `PENNIX_PASEO_RUN`；该键只表示本次 apply 的明确启动请求。
日常启停使用原生 `paseo daemon start/stop/restart`；关闭入口不停止 daemon，普通
apply 不复活已停止实例。自启配置、daemon 健康和版本分别核验；停止时运行版本为
`not_run`，依赖实际运行的操作仍需健康条件。旧前台 unit 仅凭精确 receipt 识别迁移，
实际承载 daemon 时须活动保护；当前独立 daemon 不为匹配 unit 而重启。

Paseo 官方 Skills 使用候选 CLI 自带的公开 SDK，按实际导出、方法和操作结果核验，不使用版本白名单，也不要求 CLI、client、server 或 daemon 恰好同版。CLI 候选仍须与冻结载荷身份一致；Skills 清单取自该原生 server 包实际随附的 `dist/server/skills` 载荷，不固定名称数量。CLI 与运行中 daemon 版本不同时，实际 Skills 状态调用成功后才报告兼容。首装自动调用原生安装接口，覆盖 `.agents/skills`、`.claude/skills` 及原生自有的旧 `.codex/skills`；原本停止的 daemon 仅为该动作临时启动，并按同一实例停止。新 CLI 候选先在隔离前缀暂存、检查公开接口，再改变用户安装。安装或启停结果未知时保留已提交字段与事务，不恢复旧前台启动造成潜在双实例。远端 relay 登记和本地 daemon relay 配置分别记归属；register=n 仅表示不访问远端，不表示本地配置已撤回。

共享组件维护预检通过 Paseo CLI 自带公开 SDK 逐页读取原生 agent 标签和状态，包含 background 和 archived；Trellis Agent 即使已 closed，也须核验原生队列和 provider background work 为空。返回有界扫描摘要，不依赖可选 Trellis adapter。普通用户会话和历史数量不构成全局阻断；未关闭委派、排队输入、后台工作、身份改变、坏页、分页循环及不可核验均阻断。旧版缺失所需公开 API 时不把未知当作空数据。

唯一配置 home、受管服务 receipt 中的旧 home，以及本用户原生 Paseo daemon/supervisor 进程声明的 home 都参与保护；不登记任意离线外部目录。原生配置编辑在提交 home 切换或禁用前核验旧委派，手工修改配置也不能隐藏已知旧实例。工具自身 `tool update` 在实际切换前同样检查。

防护按动作区分：原生 status 精确证明同一 home 的 daemon 已停止时，程序安装、升级和工具版本切换允许仅替换载荷，同时提示“持久队列未核验”。这不表示队列为空，不启动 daemon、不恢复执行，也不核销 Trellis 资源。运行中实例仍须完整核验；home 切换／禁用和卸载不采用离线例外。停止状态、目录或身份不明时继续拒绝。启动、Skills 配置、数据迁移及恢复按各自原生入口和明确计划执行；不能把换包成功当成运行验收。Lifecycle 不为队列检查而自行复活旧实例。

配置中缺省为 n 的可选组件保持关闭；缺失可能启用新能力的选择仍须核对，不能静默新增安装。

Context Mode 通过 `@pennixrv/context-mode` 包、Codex 原生 MCP 和四个 Hook 接入；不叠加 plugin，也不改写用户 AGENTS。旧 FastCtx 的撤回由旧安装的原生入口完成，新配置格式 5 不接受旧组件键或旧格式。

Codex Context Mode MCP 通过原生 `env_vars` 动态继承两个 user bus 变量及标准 XDG 用户目录变量，未设置时保持缺省；不转发任意秘密，也不固化主机的 UID 或总线地址。CODEX_HOME 与 PATH 继续显式绑定受管目标。Codex 和 Copilot 的已有受管 Context Mode 接入均沿用回执中的 PATH，不因检查进程环境不同而提示配置更新；首次配置及缺少 PATH 的旧回执迁移须从已核验的原生环境执行。执行器的 shell、TTY、工作目录和预加载隔离仍遵守 Context Mode 合同，不能据 doctor 通过就认为它与交互式终端完全等价。

AoE 通过固定提交的 `agent-of-empires-bin` AUR 配方安装。核验 x86_64 上游发行资产和配方摘要，不运行上游 `install.sh`。AoE 的 Codex Hook 由 Lifecycle 按归属管理：无 AoE 实例时保持 quiet；存在实例但 callback 缺失或执行失败时返回真实失败与处置提示。NAS 与其他主机上的服务端由各自的原生入口维护。

Relay 远端变更将准确 server-id、NAS／router 身份及资源绑定在现有 journal 步骤内，写后及超时读回沿同一对象。首次 add 丢回执时，即使读回 present 也不补造新归属；已有归属的 remove 只有读回同一对象 absent 后才清 receipt。丢回执后仅凭读回完成的撤回返回 `verified-absent`，不冒称收到原生 removed 回执。部分撤回、身份变化或读回失败保留事务和归属证据；不因 SSH 别名仍相同而接受另一目标。

从 0.3.41 起，Peon Ping 已退役。已选用的主机先在 0.3.40 以 `pennix uninstall peon-ping --confirm peon-ping` 撤回原生接入和运行文件，再关闭旧的组件与 Hook 选项，最后升级工具。0.3.41 可读取仍含关闭状态的旧配置。原生卸载保留音效包、偏好和相邻数据，其他宿主的外部接入由其各自 owner 撤回。

正确的既有包可通过 `PENNIX_ADOPT_EXISTING_PACKAGES` 显式纳管，接管前核对原生包名、版本和命令归属；更新须使用 `pennix update <component>`。对无 receipt 的客户端既有文件，先审阅 `plan` 的摘要，再用 `repair <component> --expected-sha256 <摘要>` 精确迁移，未知旁侧文件保留。

`check` 将本地安装/配置结果与功能请求分开输出。`PENNIX_FUNCTIONAL_CHECKS` 默认关闭；明确开启后才运行已选连接的原生功能入口，Windsurf 仅使用临时合成项目。失败、超时或没有入口均不能通过，不回显响应正文。SiYuan 的实际 MCP 会话连接仍由宿主原生工具核验，不能用本地 receipt 代替。

只升级一个普通组件时，在 `pennix update <component-id>` 的同一次终端交互中审阅候选、连接和影响，再确认。整套维护用只读 `pennix updates --json` 盘点实际安装、锁定身份、登记来源候选、配置接入、重启影响及全部 Arch 系统包的可更新清单。Arch 查询使用独立临时数据库，不写真实同步库；缺少能力或来源查询失败显示 `blocked`／`unknown`，不能视为最新。固定集合跟踪 catalog 的固定提交；允许保持外部归属的官方依赖标为 `external`。

`pennix-system-devel-skills` 默认关闭；选择它同时启用宿主工具要求。先用 `pennix plan --scope system-devel-tools` 审阅完整工具基线及缺项。缺包时用 `pennix apply --scope system-devel-tools` 进入仅限官方包的原生审阅；Arch 补包可能需要完整系统升级，实际事务不同就拒绝。工具已齐或未选集合时，该作用域不升级系统、不安装或接管已有包。`pennix check --scope system-devel-tools` 检查包和实际 PATH，不代替代表操作测试。

工具就绪后，首装用 `pennix plan --component pennix-system-devel-skills --json` 和 `pennix apply --component pennix-system-devel-skills`，升级用 `pennix update pennix-system-devel-skills`。这些定向入口不隐式执行系统升级、服务或其他组件动作；锁、归属或事务不符时停止。取消选择不删除共享集合或已装的系统包；显式卸载集合使用 `pennix uninstall pennix-system-devel-skills --confirm pennix-system-devel-skills`，也不撤回共享系统包。新建 Codex 会话检查共享集合发现与工具实际操作，不需要执行 Paseo 官方 Skills 安装。

需要更新时使用 `pennix update --all`，在真实终端统一审阅并确认。原生执行复用单一 journal 冻结候选、配置、锁、中央秘密摘要和 catalog，确认期间变化即停止。官方包必须处于完整系统升级边界内；清单包含非工作流包。实际系统包集合超出清单、配置漂移或副作用 unknown 时保留事务并停止，不自动接管或盲目重放。仅对同一事务已证实完成的系统升级，可用 `pennix update --all --review-system-changes` 展示额外实际差异并明确重新接受，原审阅仍保留；该入口不释放 unknown。已证实步骤续跑时跳过。`pennix update <component>` 保持原有单组件行为；`reconcile` 仍负责接受可证明的同源外部更新。

工具本身使用 `pennix tool update` 从固定公开发行发现、审阅和升级；核验固定版本载荷、公开 SHA-256、布局和身份后切换。切换后在**新进程**按实际范围审阅组件；旧进程不继续执行内存中的组件 catalog，不后台自动更新。工具升级成功后只保留当前发行。完整、归属和权限安全的旧安装目录可清除；未知文件、符号链接和漂移会阻断。AGENTS 的正常升级要求归属凭据中的摘要仍匹配；人工审阅的迁移可用 `pennix repair codex-agents --expected-sha256 <完整文件摘要>` 精确确认当前字节，摘要不符不会写入。

已有 Codex 会话绑定 provider ID，切换网关时应保留该身份；由用户直接维护的既有 provider 选择 PRESERVE。若旧受管 provider 字段已人工恢复首次基线，可在审阅完整配置后使用 `pennix repair codex-config --expected-sha256 <完整文件摘要>` 释放不再选择的归属。未知漂移、仍被选择的漂移字段、缺少可信记录或摘要不符仍拒绝。普通 apply/inspect/uninstall 不放宽漂移保护。已移除的 remote_compaction_v2 feature 不再生成，旧 Kconfig 选项仅作兼容输入；原生配置迁移只清除可证明归属的旧 feature，保留 provider 的 capabilities.remote_compaction。

自定义 Responses provider 可在 `workflow.config` 选择
`CONFIG_PENNIX_CODEX_PROVIDER_WEBSOCKETS=y`，生成该 provider 的
`supports_websockets=true`。公开 `defconfig-wsl` 默认启用；既有配置省略此项仍保持
关闭选择，不接管原字段。取消选择恢复首次字段基线，PRESERVE provider 不受影响。
网关反代和上游账号也须支持 WS；该选项不保证缓存命中率或首字时间提升。
已有受管模型目录时，传输字段改变来源作用域，须按下节执行
`pennix update codex-config --plan --json` 并确认新候选，不直接复用旧来源证明。
新配置供后续读取配置的客户端进程使用；运行中的长会话不保证自动切换传输。

### 受管模型目录与 Default 规则

`PENNIX_CODEX_MANAGED_CATALOG` 默认关闭，并依赖已选择的 Codex CLI 和 `codex-config`。开启后，Lifecycle 将规则写入各模型的 `model_messages.collaboration_modes.default`；从 Codex `0.174.0` 起，还写入首次进入时使用的 `initial`。Plan、权限文本、模型集合及其余元数据保持不变。源规则随 Lifecycle 发行维护，完整源、派生目录及首次字段基线保存在本机私有状态中。

最低版本为 Codex 稳定版 `0.172.0`，并要求明确的 Responses provider 和既有外部认证命令。版本达标后，工具仍在独立临时 HOME 中验证原生目录结构，并检查本次缓存的新鲜度、精确二进制版本及作用域。目录协议不符、刷新失败、回退来源、外部漂移或不安全路径均拒绝，不把旧目录标为最新。历史代际仍按原登记的派生内容读取和修复；刷新后生成新的代际。

1. 在 `workflow.config` 中明确开启该选项。若已有外部 `model_catalog_json`，先审阅 `plan` 的 `catalog_adoption_sha256`，再将精确摘要填入 `PENNIX_CODEX_CATALOG_ADOPT_SHA256`；接纳只管理引用，不取得原目录文件的所有权。
2. 运行 `pennix update codex-config --plan --json`。它取得隔离候选并返回 `review_sha256`，但不改变活动配置、目录归属、锁或 journal。候选材料只保存在私有暂存目录。
3. 核对候选后，运行 `pennix update codex-config --confirm <review_sha256>`。确认只消费已冻结候选；配置、锁、归属、生成器、二进制或 provider 身份变化会使摘要失效，不能沿旧摘要继续。
4. 后续 `apply` 只复用固定源，规则升级也只从固定源重新派生；它不自动刷新远端目录。显式 `updates` 重新查询原生源，区分配置当前、源已验证和来源 unknown。源及规则均未变化时，显式更新返回 no-op，不另建代际或重复要求确认。

`update --all` 将目录更新放在依赖核验之后：源候选尚未知时，不提前批准配置写入。执行抵达目录检查点后，返回 `catalog-review-required`，同一 journal 保留为 pending；按返回的精确摘要执行上述单项确认，再使用 `pennix update --all --resume` 继续该事务的其余已批准步骤。`--resume` 不创建新计划，不重试 started／unknown，也不重放已经 verified 的步骤。上游源、二进制或当前身份不能证明时，只停在对应检查点，保留已完成的包事务证据。

代际先完整写入并验证，随后切换配置引用和归属；首次字段基线不因更新、取消选择或重装而重置。取消选择恢复安全的首次引用，保留可证明归属的目录供回退及退出；显式卸载先撤回引用，再删除精确自有资产。旧工具不识别 schema 4 记录时必须拒绝接手。工具自身卸载保留这些组件数据，不能留下依赖已删除程序目录的引用。

固定源、规则与来源证明完整时，`plan` 可给出损坏派生目录／清单的 `catalog_repair_sha256`。使用 `pennix repair codex-config --expected-sha256 <该摘要>` 只重建已登记产物，不刷新来源，不覆盖未知相邻文件，也不放宽配置字段漂移保护。该摘要与上文释放旧字段归属的完整配置摘要用途不同。来源材料本身丢失或漂移时，修复拒绝；不能通过重新计算摘要把未知来源变成可信源。

进程终止、取消或磁盘失败后，先用 `recover --json` 核对同一 transaction／step，再按 owner 可证明的结果处置。目录修复可在同次 `completed` 恢复中完成已审阅输出，但不能把未知损坏内容重新写回活动目录；第三方新值保留 unknown。文件存在或版本相同都不能替代来源与后置条件证明。

发行 tag 和资产不可覆盖。同版本失败重试只复用摘要完全匹配的已暂存发行；工具卸载保留其他 CLI 仍需的 PATH、共享 linger、用户数据、组件归属及未结事务元数据。`tests/test_release_payload.py` 以实际构建载荷验证隔离 bootstrap、入口恢复和重装；Arch 包、下载使用明确替身，不代表真实新机、跨登录、PAM 或所有外部服务已经实测。
