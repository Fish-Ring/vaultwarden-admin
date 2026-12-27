# Vaultwarden Admin

**简体中文** | [English](README.en.md)

[Vaultwarden](https://github.com/dani-garcia/vaultwarden) 的自建管理后台：挂在主站同域名的 `/vw-admin/` 路径下，使用 Vaultwarden 账号、主密码和 TOTP 登录，在服务端桥接官方 `/admin` 接口，提供 Ant Design 风格的中文 / English 管理界面、审计日志和带加密、定时、离线解密的备份中心。

> 本项目与 Vaultwarden、Bitwarden 官方无隶属关系。

## 快速部署（推荐）

适合全新部署。要求 Linux、Docker（含 Compose 插件）、Nginx、`openssl`、`curl`；安装一键恢复助手还需要 `python3` 和 `systemd`。

```bash
git clone https://github.com/Fish-Ring/vaultwarden-admin.git /opt/vaultwarden-admin
cd /opt/vaultwarden-admin
sudo bash deploy/install.sh
```

脚本会询问域名、管理员邮箱、是否安装一键恢复助手，然后自动完成：

- 生成随机 `SECRET_KEY`、`ADMIN_TOKEN` 和恢复助手共享令牌；
- 生成 Argon2id PHC 哈希写入 `vaultwarden.env`，网关 `.env` 保留原始令牌；
- 创建 `data/vaultwarden`、`data/gateway`、`backups` 并设置权限；
- 优先拉取 `ghcr.io/fish-ring/vaultwarden-admin:latest`，不可用时本地构建；
- 启动 `vaultwarden` 与 `vw-admin-gateway`，等待健康检查通过；
- 可选安装 `vw-restore-helper.service`（宿主机 root 受限恢复助手）。

部署完成后还有 3 步：

1. **配置 Nginx**：参考 [`deploy/nginx-site.conf.example`](deploy/nginx-site.conf.example)，或把你现有 HTTPS `server { }` 中主站反代到 `127.0.0.1:8080`，再 `include /opt/vaultwarden-admin/nginx.conf;`，执行 `nginx -t && nginx -s reload`。
2. **注册第一个账号并关闭公开注册**：打开 `https://<你的域名>`，用脚本里填写的管理员邮箱注册。注册完成后执行：

```bash
sed -i 's/^SIGNUPS_ALLOWED=.*/SIGNUPS_ALLOWED=false/' /opt/vaultwarden-admin/vaultwarden.env
cd /opt/vaultwarden-admin && docker compose up -d vaultwarden
```

3. **登录管理后台**：打开 `https://<你的域名>/vw-admin/`，使用该账号、主密码和验证码登录。

默认的 Vaultwarden 账号开启 2FA 后使用身份验证器（TOTP）；未开启 2FA 的账号可直接登录。

> 非交互部署可预设 `VW_DOMAIN`、`VW_ADMIN_EMAIL`、`VW_INSTALL_RESTORE_HELPER=0|1`；详情见 `sudo bash deploy/install.sh --help`。

### 部署后的目录

```text
/opt/vaultwarden-admin/
├── docker-compose.yml       Vaultwarden + 网关
├── .env                     网关配置（600）
├── vaultwarden.env          Vaultwarden 配置（600）
├── restore-helper.env       恢复助手配置（600，可选）
├── data/vaultwarden/        Vaultwarden 数据（1000:1000）
├── data/gateway/            网关数据 / 备份配置 / 恢复暂存（1000:1000）
└── backups/                 本地备份目录（1000:1000）
```

## 已有 Vaultwarden：仅接入管理后台

适合已经运行 Vaultwarden、只想加管理后台的情况（默认使用 `/opt/vaultwarden` 和 `/opt/vw-admin-gateway` 两个目录，路径不同时同步修改 `docker-compose.gateway.yml` 与 `.env`）。

1. 在 Vaultwarden 的 `.env` 中设置后台令牌（推荐 Argon2id PHC，**单引号包裹**防止 Compose 插值 `$`）：

```dotenv
ADMIN_TOKEN='$argon2id$v=19$m=65536,t=3,p=4$...'
ADMIN_RATELIMIT_MAX_BURST=20
ADMIN_RATELIMIT_SECONDS=300
ADMIN_SESSION_LIFETIME=120
```

原始明文令牌保留下一步写入网关 `.env`。可用 `docker run --rm -it vaultwarden/server:1.38.0-alpine /vaultwarden hash` 生成 PHC 字符串。

2. 获取仓库并配置网关：

```bash
git clone https://github.com/Fish-Ring/vaultwarden-admin.git /opt/vaultwarden-admin
cd /opt/vaultwarden-admin
cp .env.example .env && chmod 600 .env
# 编辑 .env：填写 SECRET_KEY、原始 ADMIN_TOKEN、ADMIN_EMAIL、RESTORE_HELPER_TOKEN
# 并设置 HOST_DATA_DIR=/opt/vw-admin-gateway/data
```

3. 准备目录与权限：

```bash
mkdir -p /opt/vw-admin-gateway/data /opt/backups/vaultwarden
chown -R 1000:1000 /opt/vw-admin-gateway/data /opt/backups/vaultwarden
chmod 700 /opt/vw-admin-gateway/data /opt/backups/vaultwarden
# 确保 /opt/vaultwarden/data 及其 db.sqlite3/-wal/-shm 对 UID 1000 可读写
```

4. 启动网关并配置 Nginx：

```bash
docker compose -f docker-compose.gateway.yml up -d --build
curl -fsS http://127.0.0.1:8090/healthz
```

把 [`nginx.conf`](nginx.conf) 加入主站 HTTPS `server { }`，reload 后打开 `/vw-admin/` 登录。需要后台一键恢复时，按 [`deploy/restore-helper.env.example`](deploy/restore-helper.env.example) 中注明的分体路径安装恢复助手脚本与 systemd 服务。

## 核心配置

网关 `.env`（通常由 `deploy/install.sh` 生成）：

| 变量 | 说明 |
| --- | --- |
| `SECRET_KEY` | 必填，会话 / 签名密钥，使用高强度随机值 |
| `ADMIN_TOKEN` | 必填，Vaultwarden 官方后台的原始明文令牌，仅服务端使用 |
| `ADMIN_EMAIL` | 必填，允许登录后台的邮箱白名单，多个用英文逗号分隔；**第一个为主管理员，其余为普通管理员**；留空会关闭校验，不建议 |
| `RESTORE_HELPER_TOKEN` | 必填，与宿主机恢复助手共享的随机令牌 |
| `HOST_DATA_DIR` | 宿主机网关数据目录，内置栈默认为 `/opt/vaultwarden-admin/data/gateway` |
| `VW_INTERNAL_URL` | 网关访问 Vaultwarden 的地址，默认 `http://127.0.0.1:8080` |
| `BASE_PATH` | 后台挂载路径，默认 `/vw-admin` |
| `COOKIE_SECURE` | 默认 `1`；HTTP 调试可设 `0` |
| `SESSION_MAX_AGE` | 会话有效期（秒），默认 8 小时 |
| `BRAND_NAME` / `BRAND_SHORT` | 界面品牌名称 / 徽标短名，默认 `Vaultwarden Admin` / `V` |

其余备份、上传、调度、超时等可选变量和默认值见 [`.env.example`](.env.example)。`vaultwarden.env` 使用 Vaultwarden 自身的环境变量（`DOMAIN`、`SIGNUPS_ALLOWED`、`ADMIN_TOKEN`、`SMTP_*` 等）。

审计日志保留可通过后台「审计日志 → 清理设置」由主管理员直接配置（保存后立即生效，无需重启），也可通过 `AUDIT_RETENTION_DAYS`（默认 180 天，0 关闭按时间清理）、`AUDIT_MAX_ROWS`（默认 100000 条，0 关闭总行数上限）、`AUDIT_EXPORT_BEFORE_PRUNE`（默认 1，清理前导出 JSONL 到 `data/audit-exports/`）和 `AUDIT_EXPORT_KEEP_DAYS`（默认 30 天）设置默认值。优先级为 **后台设置 > 环境变量 > 默认值**；后台点「恢复默认」会清除自定义值并回退到环境变量 / 默认值。每日后台维护还会清理过期会话、登录 challenge、过期分块上传和超过 24 小时的临时文件，并清理过期的审计导出文件；需要保持后台调度开启。

## 多管理员与权限

多个管理员通过 `.env` 的 `ADMIN_EMAIL` 配置，不新增管理员数据库表或后台管理界面；**第一个邮箱为主管理员**，后续邮箱为普通管理员，修改后重建网关容器生效。

| 能力 | 主管理员 | 普通管理员 |
| --- | --- | --- |
| 登录后台，查看概览 / 用户 / 组织 / 诊断 / 审计 | ✓ | ✓ |
| 用户日常操作（邀请、重发邀请、强制同步、重置 2FA、注销会话、启用 / 禁用、改组织角色） | ✓ | ✓，但目标为主管理员时禁止 |
| 系统设置、SMTP 测试、重置配置 | ✓ | ✓（隐藏只读环境配置） |
| 备份数据库（官方数据库备份）、生成 / 复制支持信息 | ✓ | ✗ |
| 审计日志清理设置（保留天数、最大行数、清理前导出、导出保留天数） | ✓ | ✗ |
| 查看 / 管理备份计划、存储目标、通知配置 | ✓ | ✗ |
| 手动备份 | ✓ | ✗ |
| 查看备份历史 | ✓ 完整信息 | ✓ 只读脱敏（时间、计划、类型、状态、文件大小、成功目标数） |
| 下载 / 导入 / 恢复备份，取消或删除恢复暂存 | ✓ | ✗ |
| 删除用户 / 删除组织 / 删除备份历史 | ✓ | ✗ |
| 修改加密策略、生成 / 更换加密密钥、查看 / 导出恢复密钥 | ✓ | ✗ |
| 官方 `/admin/*` 兼容入口 | ✓ | ✗（`/admin` 根路径仍跳回自建后台） |

- 普通管理员对主管理员账号发起的任何用户操作都会在服务端被拒绝，用户列表中也不显示操作入口。
- 普通管理员访问备份配置、存储目标、通知、加密、下载、恢复、分块导入等接口会被服务端拒绝；备份历史不返回存储目标详情、错误详情、校验和与元数据。
- 用户管理「账号类型」筛选支持 **全部 / 平台用户 / 管理员**，用户行显示「主管理员」或「管理员」标签。
- 主管理员不能删除自己的账号。

## 功能

- **概览**：用户数、启用 / 禁用、2FA、组织数量、版本与运行环境。
- **用户管理**：搜索、状态与账号类型筛选、分页（默认 50，可选 10 / 25 / 50 / 100 / 全部）、管理员标签、邀请、强制同步、启用 / 禁用、重置 2FA、注销会话、重发邀请、解除 SSO、删除（邮箱确认，仅主管理员）、修改组织角色（主管理员账号受保护）。
- **组织管理**：列表、搜索、分页、删除（UUID 确认）。
- **系统设置**：动态解析官方 `/admin` 表单，支持保存、重新加载、测试 SMTP、备份数据库、重置默认配置；敏感字段只写不读。
- **诊断与支持**：版本 / 运行环境 / 浏览器端检查和可复制支持信息。
- **审计日志**：登录、退出、2FA 和全部写操作可搜索分页查询，不记录密码和密钥；默认保留 180 天且最多 100000 条，清理前可导出 JSONL；主管理员可在页面「清理设置」中修改保留策略或恢复默认。
- **备份中心**：
  - `db`：SQLite 在线一致快照；`full`：完整数据 tar.gz（含 `db.sqlite3`、`attachments/`、`sends/`、`rsa_key.pem`、`config.json`）。
  - 目标：本地目录、WebDAV、S3 兼容存储；支持连接测试、CRUD、分页。
  - 计划：手动 / 每日 / 每周 / 间隔小时，保留份数 / 天数，调度租约与漏跑补跑。
  - 加密：可选 AES-256-GCM 流式加密（`VWBK2`，兼容旧 `VWBK1`）；支持恢复密钥导出和独立离线工具 `vw-decrypt`。
  - 上传与恢复：上传后校验远端大小并重试；大文件默认 8 MiB 分块；暂存校验后一键恢复，恢复前保留旧数据，失败自动回滚。
  - 通知：默认复用 Vaultwarden 系统 SMTP，也可单独配置自定义 SMTP；收件人支持多个邮箱（英文 / 中文逗号、分号或换行分隔）；支持 Webhook、失败 / 部分失败 / 成功通知与测试。

## 备份与离线恢复

- 备份加密使用 **AES-256-GCM**，口令经 `scrypt (N=16384, r=8, p=1)` 派生 256 位密钥；新备份为 `VWBK2` 1 MiB 分块流式格式。
- `data/gateway/backup.key` 保存恢复密钥，`data/gateway/backup-config.key` 独立加密 WebDAV / S3 / 通知凭据（`enc:v2:`）。**迁移或重装时请同时保留这两个文件**，并把导出的 `vw-backup-recovery-key.txt` 离线保存。
- 不依赖管理后台即可离线解密 / 解包：

```bash
./deploy/vw-decrypt info backup.tar.gz.enc
./deploy/vw-decrypt decrypt backup.tar.gz.enc -o backup.tar.gz --key-file vw-backup-recovery-key.txt
./deploy/vw-decrypt extract backup.tar.gz.enc -o ./restored-data --key-file vw-backup-recovery-key.txt

# 不使用 Docker 时
pip install cryptography
python3 vw-decrypt.py extract backup.tar.gz.enc -o ./restored-data --key-file vw-backup-recovery-key.txt
```

- 后台一键恢复通过宿主机受限 Unix Socket 调用 `vw-restore-helper`（systemd，root），再执行 `vw-restore`：校验 → 保存当前数据副本 → 停止 `vaultwarden` → 替换数据 → 启动并检查 `/alive`，失败自动回滚。恢复前副本保存在 `/root/backups/vw-restores/`。
- 浏览器上传恢复受反向代理 / CDN 请求体上限影响（Cloudflare 免费套餐约 100 MB）；大归档建议走服务端可直接访问的本地 / WebDAV / S3 目标恢复。

## 安全设计

- 管理员身份由 `ADMIN_EMAIL` 白名单 + Vaultwarden 登录校验 + 服务端桥接 `ADMIN_TOKEN` 共同决定，不依赖“第一个用户”。
- TOTP 使用 5 分钟服务端 challenge，只保存主密码哈希，单 challenge 最多 5 次失败；`ADMIN_TOKEN` 不下发浏览器。
- 服务端可吊销 SQLite 会话、支持退出所有设备；IP 5 分钟 20 次失败返回 429，账号连续失败渐进延迟。
- 严格 CSP 与安全响应头；写 API 校验 `X-VW-Admin: 1`；`/admin` 写请求校验同源 `Origin` / `Referer`。
- 网关容器非 root `1000:1000`、只读根文件系统、`/tmp` tmpfs（`noexec,nosuid`）、`cap_drop: ALL`、`no-new-privileges`、固定镜像与依赖版本、日志轮转。
- 恢复助手只监听本机 Unix Socket，校验共享令牌和暂存路径，不向网关容器暴露 Docker socket。
- 审计日志每次写入后按保留期与总行数上限确定性清理，每日后台维护再执行一次；默认清理前先以 `0600` 权限把被清理记录追加到 `data/audit-exports/audit-YYYYMMDD.jsonl`（UTC 日期），导出文件默认保留 30 天；导出失败时保留原日志不删除。过期会话、限流记录、登录 challenge、过期分块上传和超过 24 小时的临时文件由定期维护清理；容器标准输出日志由 Docker `json-file` 轮转（10MB × 3）。

## 测试

```bash
docker build -t vaultwarden-admin:test .
docker run --rm \
  -e ENABLE_BACKUP_SCHEDULER=0 \
  -e PYTHONDONTWRITEBYTECODE=1 \
  -v "$PWD:/src" -w /src --entrypoint python \
  vaultwarden-admin:test -m unittest discover -s tests -v
```

共 60 项 `unittest`，覆盖加密解密、归档安全、离线解密、会话与限流、多管理员角色与权限、敏感配置隔离、脱敏备份历史、多收件人通知、审计日志保留与导出、后台清理配置校验、每日维护、过期上传与临时文件清理、恢复状态协调、2FA challenge、定时备份记录、分块上传、通知与系统 SMTP 复用、调度租约、配置密钥迁移、上传校验重试、WebDAV identity 长度校验与 PROPFIND 回退等。

## API 概览

接口位于 `BASE_PATH + "/api/"` 下，除登录外需要会话 Cookie；非 GET 请求需要 `X-VW-Admin: 1` 头。主要包括：认证（`login`、`login/2fa`、`logout`、`logout-all`、`me`）、审计（`audit`）、设置（`settings` 及重置 / 备份 / SMTP 测试）、用户与组织、诊断、备份（目标、计划、执行、历史、下载、恢复、分块导入、通知、加密密钥）。普通管理员仅可访问脱敏的 `GET backups/runs` 备份历史，其余备份与敏感配置接口仅主管理员可用。完整路由见 `app.py` 和 `backup_core/restore.py`。

## 已知限制

- 网关登录只支持 **TOTP（`twoFactorProvider=0`）**；仅启用 Passkey / WebAuthn 的账号需先在 Vaultwarden 启用身份验证器。
- 备份 / 恢复面向 **SQLite**；外部 MySQL / PostgreSQL 不适用 `db` / `full` 备份。
- 建议保持 `gunicorn -w 1`；多 worker 虽有 SQLite 租约保护，但单 worker 是设计默认。
- 中文设置标签来自内置映射；Vaultwarden 新增字段若未收录会回退显示官方英文标签。
- WebDAV 已对多个真实服务验证（含 `HEAD` 返回 `Content-Length: 0`、Apache 压缩响应不返回长度等情况，支持 `Accept-Encoding: identity` 与 `PROPFIND getcontentlength` 回退）；S3 已通过本地 S3 兼容服务验证代码路径，尚未连接真实公有云 S3 集成测试。
- 后台一键恢复需要宿主机 root 权限和 systemd；不安装恢复助手时仍可使用管理后台、备份、下载和离线解密。
- 管理员角色只由 `.env` 的 `ADMIN_EMAIL` 顺序决定，后台不提供管理员增删改界面。

## 许可证

本项目基于 [GNU Affero General Public License v3.0](LICENSE)（`AGPL-3.0-only`）开源。Vaultwarden 本身采用 GPL-3.0，本项目为独立的管理界面与备份工具，与 Vaultwarden 官方无关。