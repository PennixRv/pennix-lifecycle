# Paseo 会话指标接入

对应根仓任务 `11-24-paseo-session-insights`，目标分支 `main`。登记 `PennixRv/paseo-session-insights` 的固定 Git 来源，复用 `pennix paseo-plugins` 的预览、确认、版本核验和恢复流程。通过专用秘密管道向匹配的 daemon 提供 CCHP 输入。配置由目标机管理，Git 声明只用于安装来源、版本和启用状态。

验证覆盖空配置、秘密缺失、daemon 目标不匹配、专用管道输出和插件固定提交预检。先用全部合成配置，真实网关和三端验收由根任务记录。

## ChatGPT Status

在 CPAMP 主机上用 `scripts/cpa_account_projection.py` 提供单账号只读投影。NAS 的管理员配置应固定 `credential_id`、`panel_origin` 和本机 `panel_key_file`，通过 OpenSSH `restrict,command=` 把每台客户端的专用公钥绑定到该投影。命令不接收客户端参数，CPAMP 管理凭据不复制到 daemon。更换绑定账号时撤销旧公钥并发放新的专用公钥。

账号投影按上海自然日返回今日、七日和 30 日用量；无法确认档案覆盖或凭据匹配时省略对应列或缓存命中率。部署扩展字段前先更新每个读取端，确认新版插件仍能读取旧投影；三端都就绪后再更新 NAS 固定命令使用的脚本。回退时先恢复 NAS 旧投影，再降级插件。此更新不改 SSH 权限。

使用 `pennix config edit` 开启 CPA 取数，填写 SSH 主机名、端口、用户，以及仅当前用户可读的专用私钥绝对路径。旁边需有同名 `.pub` 和 `.known_hosts`，后者仅填已验证的 NAS 主机公钥。旧 Sub2API 配置在渲染后不再保存；私有秘密文件中旧表仍可读取以便迁移，但不会用于取数或导入，可通过 `pennix secrets edit` 定向移除该表。
