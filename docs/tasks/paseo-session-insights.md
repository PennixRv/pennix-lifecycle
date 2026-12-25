# Paseo 会话指标接入

对应根仓任务 `11-24-paseo-session-insights`，目标分支 `main`。登记 `PennixRv/paseo-session-insights` 的固定 Git 来源，复用 `pennix paseo-plugins` 的预览、确认、版本核验和恢复流程。通过专用秘密管道向匹配的 daemon 提供 CCHP 输入。配置由目标机管理，Git 声明只用于安装来源、版本和启用状态。

验证覆盖空配置、秘密缺失、daemon 目标不匹配、专用管道输出和插件固定提交预检。先用全部合成配置，真实网关和三端验收由根任务记录。

## ChatGPT Status

使用 `pennix config edit` 开启 Sub2API 取数，填写控制面的 HTTPS 源地址和固定 OpenAI OAuth 账号 ID。插件核对账号身份后，分别读取额度、订阅和 `days=1|7|30` 的统计；额度较慢时不阻塞用量。

在 Sub2API 原生安全页面创建资源级只读管理 Key，限定目标账号所属分组、OpenAI、OAuth，只授予 `accounts.read`、`accounts.identity.read`、`accounts.stats.read`、`openai.quota.read`。不启用全站或写权限，不使用推理 Key。通过 `pennix secrets edit` 保存到 `[sub2api] account_read_key`；`pennix secrets check --json` 只检查完整性，不显示秘密。其他受信设备用 `pennix secrets import-ssh --alias home-wsl-via-nas --field sub2api.account_read_key` 精确导入。

服务端通过 `secrets paseo-session-insights --source sub2api --private-stdout` 私有子进程管道取得输入，不能将其输出交给终端、Agent、日志或任务记录。账号用量按上海自然日统计；模型分项与摘要无法对齐时，缓存命中率未知，不算作零。

CPA 指标接入、SSH 选项和专用投影已移除，不读取或迁移旧累计。升级前先删除普通配置中的 `PENNIX_PASEO_SESSION_INSIGHTS_CPA*` 选项，再升级 Lifecycle 并配置 Sub2API。新链路验证后，按实际归属撤销旧指标专用 SSH 授权、身份和投影；不删除 CPA 服务、业务数据库或共享密钥。
