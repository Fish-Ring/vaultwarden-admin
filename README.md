# Vaultwarden Admin

**简体中文** | [English](README.en.md)

[Vaultwarden](https://github.com/dani-garcia/vaultwarden) 的自建管理后台：挂在主站同域名的 `/vw-admin/` 路径下，使用 Vaultwarden 账号、主密码和 TOTP 登录，在服务端桥接官方 `/admin` 接口，提供 Ant Design 风格的中文 / English 管理界面、审计日志，以及支持加密、定时和离线解密的备份中心。

> 本项目与 Vaultwarden、Bitwarden 官方无隶属关系。

## 功能

- **概览**：用户数、启用 / 禁用状态、2FA 数量、组织数量、服务端与 Web Vault 版本、数据库和运行环境信息。
- **用户管理**：搜索、状态筛选、分页（默认 50 条，可选 10 / 25 / 50 / 100 / 全部）、邀请用户、强制同步、启用 / 禁用、重置 2FA、注销会话、重发邀请、解除 SSO、删除（输入邮箱确认）、修改组织角色。
- **组织管理**：组织列表、搜索、分页、删除（输入组织 UUID 确认）。
- **系统设置**：动态解析官方 `/admin` 设置表单，字段随 Vaultwarden 升级自动跟进；支持保存、重新加载、测试 SMTP、备份数据库、重置默认配置；敏感字段只写不读，内置常用字段中文标签映射。
- **诊断与支持**：版本与运行环境检查、浏览器端网络检查、生成和复制支持信息。
- **审计日志**：记录登录 / 退出 / 2FA 和全部后台写操作，支持搜索与分页；不记录密码、密钥等敏感内容。
- **备份中心**：
  - 备份类型：`db`（SQLite 在线一致快照）与 `full`（完整数据 tar.gz，包含 `db.sqlite3`、`attachments/`、`sends/`、`rsa_key.pem`、`config.json` 等）。
  - 存储目标：本地目录、WebDAV、S3 兼容存储；支持连接测试、删除、分页与 CRUD。
  - 调度：手动执行、每日 / 每周 / 固定间隔计划、保留份数 / 天数、调度租约与漏跑补跑。
  - 加密：可选 AES-256-GCM 流式加密（`VWBK2`，兼容旧 `VWBK1`），支持独立恢复密钥、导出恢复密钥文件、离线解密工具 `vw-decrypt`。
  - 上传与恢复：上传后校验远端大小并重试；大文件分块上传（默认 8 MiB）；从历史或上传文件暂存校验后，一键调用宿主机受限恢复助手执行恢复，恢复前自动保留旧数据，失败自动回滚。
  - 通知：SMTP 与 Webhook，支持失败 / 部分失败 / 成功通知及测试发送。
- **登录与安全**：
  - Vaultwarden 主站账号 + 主密码 + 身份验证器（TOTP）登录。
  - 服务端可吊销会话、退出所有设备、SQLite 登录限流（IP 硬限制 + 账号渐进延迟）。
  - 2FA 使用服务端 5 分钟短时 challenge，只保存主密码哈希，前端不保留主密码。
  - `ADMIN_TOKEN` 只在服务端使用，不返回浏览器；Vaultwarden 侧支持 Argon2id PHC 哈希令牌。
  - 严格 CSP、安全响应头、`/admin` 写请求同源校验、审计日志。

## 架构

```text
Browser
  │ HTTPS
  ▼
Nginx (same domain)
  ├─ /vw-admin/* ──► vw-admin-gateway (127.0.0.1:8090) ──► Vaultwarden (127.0.0.1:8080)
  │                    │  official /admin with ADMIN_TOKEN
  │                    ├─ admin.sqlite3      sessions / rate limits / audit / challenges
  │                    ├─ backups.sqlite3    destinations / plans / runs / notifications
  │                    └─ backup.key, backup-config.key
  ├─ /admin, /admin/* ─► vw-admin-gateway ──► Vaultwarden official admin (fallback)
  └─ /* ───────────────► Vaultwarden (127.0.0.1:8080)

One-click restore:
vw-admin-gateway ──Unix socket + shared token──► vw-restore-helper (host, systemd, root)
                                                   └─ vw-restore: validate → snapshot
                                                      → stop/replace → start → health
                                                      → rollback on failure
```

- 网关容器以 `gunicorn -w 1 --threads 8` 运行，备份调度器在网关进程内轮询；多 worker 场景通过 SQLite 租约和 CAS 抢占避免重复执行。
- 浏览器只持有随机会话 ID 的签名 Cookie，服务端会话保存在 `admin.sqlite3`。
- 恢复助手只接受 `ping` / `status` / `restore`，校验共享令牌与暂存文件路径；网关容器不挂载 Docker socket。

## 环境要求

- Vaultwarden `1.38+`（已在 `1.38.0` 验证），使用 **SQLite** 后端；不依赖 Redis。
- Docker 与 Docker Compose 插件。
- Nginx（或其他反向代理）。
- 一键恢复功能需要 Linux 宿主机、`systemd`、`python3`、`curl`，且 `vw-restore` 以 root 运行；不使用后台恢复时可不安装恢复助手。
- 网关容器默认以 `1000:1000` 运行。请确保挂载的 Vaultwarden 数据目录、网关数据目录和本地备份目录对 UID/GID `1000` 可读写（官方 Vaultwarden 镜像的数据属主通常是 `www`，即 `1000:1000`）。

## 快速开始

以下示例假定：

- Vaultwarden 部署在 `/opt/vaultwarden`，数据目录为 `/opt/vaultwarden/data`，监听 `127.0.0.1:8080`。
- 网关部署在 `/opt/vw-admin-gateway`，监听 `127.0.0.1:8090`。
- 本地备份目录为 `/opt/backups/vaultwarden`。

路径不同时同步修改 `docker-compose.yml`、网关 `.env`、恢复助手配置及 `deploy/vw-restore`。

### 1. 准备 Vaultwarden 与管理令牌

1. 先完成 Vaultwarden 初始化并注册管理员账号，然后关闭公开注册（`SIGNUPS_ALLOWED=false`）。
2. 为官方后台设置 `ADMIN_TOKEN`。推荐使用 Argon2id PHC 哈希：

```bash
docker run --rm -it vaultwarden/server:1.38.0-alpine /vaultwarden hash
```

保存两样东西：

- **原始明文令牌**：只写入网关 `.env` 的 `ADMIN_TOKEN`，网关用它登录 Vaultwarden 官方 `/admin`。
- **PHC 哈希**：写入 Vaultwarden `.env`，必须用**单引号**包住，避免 Docker Compose 把 `$` 当变量插值：

```dotenv
ADMIN_TOKEN='$argon2id$v=19$m=65536,t=3,p=4$...'
ADMIN_RATELIMIT_MAX_BURST=20
ADMIN_RATELIMIT_SECONDS=300
ADMIN_SESSION_LIFETIME=120
```

> Vaultwarden 的 `ADMIN_TOKEN` 为明文时也能工作，但官方后台会提示不安全。修改令牌时需同时更新 Vaultwarden 的哈希和网关的原始令牌，并重启两个容器。

可参考 [`deploy/vaultwarden-compose.yml`](deploy/vaultwarden-compose.yml) 启动 Vaultwarden：

```bash
cd /opt/vaultwarden
docker compose up -d
```

### 2. 配置网关

获取代码并创建环境文件：

```bash
git clone https://github.com/Fish-Ring/vaultwarden-admin.git /opt/vw-admin-gateway
cd /opt/vw-admin-gateway
cp .env.example .env
chmod 600 .env
```

编辑 `.env`：

```dotenv
SECRET_KEY=<openssl rand -hex 32>
ADMIN_TOKEN=<与 Vaultwarden ADMIN_TOKEN 对应的原始明文令牌>
ADMIN_EMAIL=admin@example.com
VW_INTERNAL_URL=http://127.0.0.1:8080
BASE_PATH=/vw-admin
COOKIE_SECURE=1
SESSION_MAX_AGE=28800
BRAND_NAME=Vaultwarden Admin
BRAND_SHORT=V
RESTORE_HELPER_SOCKET=/app/data/restore-helper/helper.sock
RESTORE_HELPER_TOKEN=<openssl rand -hex 32>
```

说明：

- `ADMIN_EMAIL` 是可登录管理后台的邮箱白名单；**留空会关闭校验，任何能通过 Vaultwarden 登录的账号都可进入后台，不建议这样配置**。
- `ADMIN_EMAIL` 需与 Vaultwarden 中管理员账号邮箱一致；修改后重启网关容器生效。
- `SECRET_KEY` 与 `RESTORE_HELPER_TOKEN` 建议使用随机值（如 `openssl rand -hex 32`），不要复用。

### 3. 准备目录与权限

```bash
mkdir -p /opt/vw-admin-gateway/data /opt/backups/vaultwarden
chown -R 1000:1000 /opt/vw-admin-gateway/data /opt/backups/vaultwarden
chmod 700 /opt/vw-admin-gateway/data /opt/backups/vaultwarden
```

确认 `/opt/vaultwarden/data` 及其中 `db.sqlite3`、`db.sqlite3-wal`、`db.sqlite3-shm` 对 UID `1000` 可读写（官方镜像通常已是 `www:www`）。如果宿主机没有 `www` 用户，使用数字 `1000:1000`：

```bash
chown -R 1000:1000 /opt/vaultwarden/data
chmod 700 /opt/vaultwarden/data
```

### 4. 启动网关

```bash
cd /opt/vw-admin-gateway
docker compose up -d --build
docker compose ps
curl -fsS http://127.0.0.1:8090/healthz
```

### 5. 配置 Nginx

把 [`nginx.conf`](nginx.conf) 的内容加入主站 HTTPS `server { ... }` 块（或 `include` 该文件）：

- `/vw-admin` 301 到 `/vw-admin/`，`/vw-admin/*` 代理到 `127.0.0.1:8090`。
- `/admin` 与 `/admin/*` 代理到网关，由网关鉴权后跳转自建后台或回退到官方后台。
- `client_max_body_size 2048m`、`proxy_request_buffering off` 与 600 秒超时用于大文件上传 / 恢复。

```bash
nginx -t && nginx -s reload
```

> 若前面还有 CDN / 云代理（例如 Cloudflare 免费套餐单次请求上限约 100 MB），通过浏览器上传超大备份可能被拦截；大归档建议配置本地 / WebDAV / S3 目标后从服务端拉取恢复，或直连源站。

### 6. 登录

打开 `https://<你的域名>/vw-admin/`，使用 `ADMIN_EMAIL` 对应的 Vaultwarden 账号、主密码和身份验证器验证码登录。

- 未开启 2FA 的账号可直接登录；开启 TOTP 的账号进入第二步验证码校验。
- 当前只支持 **Authenticator（TOTP）**；仅启用 Passkey / WebAuthn 的账号需先在 Vaultwarden 中启用身份验证器。

### 7. 可选：安装一键恢复助手

只有需要从后台“一键恢复”时才需要安装。恢复助手以 root 运行，但只暴露受限 Unix Socket，不向容器暴露 Docker socket。

```bash
install -m 755 deploy/vw-restore /usr/local/sbin/vw-restore
install -m 755 deploy/vw-restore-helper.py /usr/local/sbin/vw-restore-helper

cp deploy/restore-helper.env.example /opt/vw-admin-gateway/restore-helper.env
chmod 600 /opt/vw-admin-gateway/restore-helper.env
# 编辑 /opt/vw-admin-gateway/restore-helper.env，使 RESTORE_HELPER_TOKEN 与网关 .env 一致

install -m 644 deploy/vw-restore-helper.service /etc/systemd/system/vw-restore-helper.service
systemctl daemon-reload
systemctl enable --now vw-restore-helper
systemctl status vw-restore-helper --no-pager
```

注意：

- 网关容器内 socket 路径为 `/app/data/restore-helper/helper.sock`，宿主机路径为 `/opt/vw-admin-gateway/data/restore-helper/helper.sock`，两者通过 `/opt/vw-admin-gateway/data:/app/data` 挂载对应。
- 助手默认把 socket / 状态文件设为 `root:1000`，socket 权限 `660`、目录 `750`、状态文件 `640`；`RESTORE_HELPER_GID=1000` 需与网关容器运行 UID/GID 一致。
- `deploy/vw-restore` 和 `deploy/vw-restore-helper.py` 中写死了 `/opt/vaultwarden`、`/opt/vw-admin-gateway/data/restore`、`/root/backups/vw-restores` 等路径；安装位置不同时请一并修改。
- `deploy/vw-restore` 依赖 `/opt/vaultwarden` 下的 Compose 服务名为 `vaultwarden`，并做 `docker compose stop/up vaultwarden` 与 `http://127.0.0.1:8080/alive` 健康检查。

## 配置项

### 网关 `.env`

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `SECRET_KEY` | 无（必填） | 会话 / 签名密钥，使用高强度随机值 |
| `ADMIN_TOKEN` | 无（必填） | Vaultwarden 官方后台的原始明文令牌，仅服务端使用 |
| `ADMIN_EMAIL` | 空 | 允许登录后台的邮箱白名单；为空不校验，不建议 |
| `VW_INTERNAL_URL` | `http://127.0.0.1:8080` | 网关访问 Vaultwarden 的内部地址 |
| `BASE_PATH` | `/vw-admin` | 后台挂载路径 |
| `COOKIE_SECURE` | `1` | 会话 Cookie 是否仅 HTTPS 发送；本地 HTTP 调试可设 `0` |
| `SESSION_MAX_AGE` | `28800` | 会话有效期（秒），默认 8 小时 |
| `BRAND_NAME` | `Vaultwarden Admin` | 界面品牌名称 |
| `BRAND_SHORT` | 品牌首字母 | 界面徽标短名称 |
| `VW_CLIENT_VERSION` | `2026.12.0` | 请求 Vaultwarden 时发送的 `Bitwarden-Client-Version` |
| `ADMIN_DB` | `/app/data/admin.sqlite3` | 会话、限流、challenge 与审计数据库 |
| `APP_TZ` | `Asia/Shanghai` | 审计与调度使用的时间区 |
| `ENABLE_BACKUP_SCHEDULER` | `1` | 是否启用内置备份调度线程 |
| `ASSET_VERSION` | 代码内默认值 | 静态资源缓存版本参数，可用于刷新浏览器缓存 |
| `RESTORE_HELPER_SOCKET` | `/app/data/restore-helper/helper.sock` | 容器内恢复助手 socket |
| `RESTORE_HELPER_TOKEN` | 空 | 与宿主机恢复助手共享的令牌 |
| `RESTORE_HELPER_TIMEOUT` | `600` | 等待恢复结果的超时（秒） |
| `RESTORE_HELPER_STATE` | `/app/data/restore-helper/last-result.json` | 恢复状态文件（容器内路径） |

### 备份相关

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `VW_DATA_DIR` | `/vw-data` | Vaultwarden 数据目录（容器内） |
| `BACKUP_DATA_DIR` | `/app/data` | 网关数据目录（容器内） |
| `BACKUPS_LOCAL_ROOT` | `/backups` | 本地备份根目录（容器内）；本地目标受限于此目录 |
| `HOST_DATA_DIR` | `/opt/vw-admin-gateway/data` | 宿主机网关数据目录（用于恢复暂存路径映射） |
| `BACKUP_KEY_FILE` | `/app/data/backup.key` | 备份恢复密钥文件 |
| `BACKUP_CONFIG_KEY_FILE` | `/app/data/backup-config.key` | 存储目标 / 通知凭据加密密钥文件 |
| `BACKUP_CONFIG_KEY` | 空 | 可直接提供配置加密主密钥，优先于密钥文件 |
| `BACKUP_UPLOAD_MAX_MB` | `2048` | 浏览器上传恢复文件大小上限（MB） |
| `BACKUP_IMPORT_CHUNK_MB` | `8` | 分块上传大小（MB） |
| `BACKUP_UPLOAD_RETRIES` | `3` | 上传到远端目标失败重试次数 |
| `BACKUP_UPLOAD_RETRY_DELAY` | `1.0` | 上传重试基础延迟（秒） |
| `BACKUP_SCHEDULER_POLL` | `20` | 调度器轮询间隔（秒） |
| `BACKUP_SCHEDULER_LEASE_TTL` | `90` | 调度租约 TTL（秒） |

### 恢复助手环境文件

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `RESTORE_HELPER_TOKEN` | 无（必填） | 与网关 `.env` 相同 |
| `RESTORE_HELPER_GID` | `1000` | socket / 状态文件所属组 GID |
| `RESTORE_HELPER_SOCKET` | `/opt/vw-admin-gateway/data/restore-helper/helper.sock` | 宿主机 socket 路径 |
| `RESTORE_HELPER_STATE` | `/opt/vw-admin-gateway/data/restore-helper/last-result.json` | 状态文件路径 |
| `VW_RESTORE_SCRIPT` | `/usr/local/sbin/vw-restore` | 恢复脚本路径 |
| `VW_RESTORE_TIMEOUT` | `600` | 恢复执行超时（秒） |

## 备份、加密与离线恢复

### 备份内容

- `db`：通过 SQLite 在线 backup API 生成一致的 `db.sqlite3` 单文件快照（`DELETE` 日志模式），不直接复制 WAL 文件。
- `full`：`vaultwarden-full-<时间>.tar.gz`，包含 `db.sqlite3`、`attachments/`、`sends/`、`rsa_key.pem`、`config.json` 及其他数据文件，根目录附带 `manifest.json`（数据库 SHA-256、文件数、附件 / Send 数量）。排除 `db.sqlite3-wal/-shm/-journal`、`icon_cache`、`tmp`、`backups` 等可重建 / 临时文件。打包时会校验数据库引用的附件均已归档。

### 加密与密钥文件

- 备份加密使用 **AES-256-GCM**，由恢复口令通过 `scrypt (N=16384, r=8, p=1)` 派生 256 位密钥；新备份使用 `VWBK2` 1 MiB 分块流式格式，兼容旧 `VWBK1`。
- `data/backup.key` 保存后台配置的恢复密钥 / 口令；`data/backup-config.key` 独立加密 WebDAV 密码、S3 Secret Key、通知 SMTP 密码（`enc:v2:`）。
- **迁移服务器或重装时请同时备份 `backup.key` 与 `backup-config.key`**。丢失 `backup.key` 将无法解密已加密备份；丢失 `backup-config.key` 将无法还原已保存的 WebDAV / S3 / SMTP 凭据。
- 后台可以导出 `vw-backup-recovery-key.txt`（包含恢复口令与离线解密说明）。请离线保存，不要和加密备份放在同一台服务器。

### 离线解密 / 解包

不依赖管理后台运行，可以直接用 `vw-decrypt.py` 或 `deploy/vw-decrypt` 包装脚本：

```bash
# 查看备份信息
./deploy/vw-decrypt info vaultwarden-full-20261226-121024.tar.gz.enc

# 解密为原始 .tar.gz / .sqlite3
./deploy/vw-decrypt decrypt vaultwarden-full-20261226-121024.tar.gz.enc \
  -o backup.tar.gz --key-file vw-backup-recovery-key.txt

# 解密、校验并解包为数据目录
./deploy/vw-decrypt extract vaultwarden-full-20261226-121024.tar.gz.enc \
  -o ./restored-data --key-file vw-backup-recovery-key.txt
```

没有 Docker 时：

```bash
pip install cryptography
python3 vw-decrypt.py extract backup.tar.gz.enc -o ./restored-data --key-file vw-backup-recovery-key.txt
```

`extract` 会校验 manifest、数据库 SHA-256、SQLite 完整性和归档路径安全。明文 `.sqlite3` / `.tar.gz` 也可直接传给 `info` / `extract`。

### 后台恢复

1. 在“备份中心 → 恢复与导入”选择历史备份，或上传 `.sqlite3` / `.tar.gz` / `.enc` 文件（大文件分块上传）。
2. 网关从存储目标拉取、按需解密、校验哈希 / SQLite 完整性 / 关键表，并生成恢复前快照。
3. 点击“立即执行恢复”，网关通过受限 Unix Socket 调用宿主机 `vw-restore-helper`，后者以 root 执行 `vw-restore`：
   - `db`：再次校验 → 在线快照当前数据库到 `/root/backups/vw-restores/` → 停 `vaultwarden` → 替换 `db.sqlite3` 并清理 WAL/SHM → 启动并检查 `/alive`，失败自动回滚。
   - `full`：安全解压到临时目录 → 校验 manifest 与数据库哈希 → 停 `vaultwarden` → 备份原数据目录为 `data.before-restore-<时间>` → 替换整个数据目录 → 启动并健康检查，失败自动恢复旧目录。
4. 前端轮询恢复任务状态；网关重启后会根据恢复助手写的 `last-result.json` 协调遗留任务，避免永久卡在 `running`。

> 恢复会短暂停止 Vaultwarden 并替换数据，请确认已保留可用备份。首次部署建议先用测试数据验证恢复流程。

## 安全设计

- **管理员身份**：不依赖“第一个用户”。通过 `ADMIN_EMAIL` 白名单 + Vaultwarden 登录校验 + 服务端桥接官方 `ADMIN_TOKEN` 共同决定后台权限。
- **登录流程**：网关向 Vaultwarden 的 `prelogin` / `token` 接口校验主密码哈希；TOTP 使用 5 分钟服务端 challenge，只保存主密码哈希，最多允许 5 次失败。
- **会话**：服务端 SQLite 会话表，Cookie 只保存随机会话 ID；支持单设备退出与退出所有设备，吊销立即生效，默认 8 小时过期。
- **限流**：同 IP 5 分钟内 20 次失败返回 429；同账号失败 3 次后增加 0.5–3 秒渐进延迟，不永久锁死账号。
- **配置凭据**：WebDAV 密码、S3 Secret Key、通知 SMTP 密码使用独立配置密钥以 AES-256-GCM 加密；接口只返回空值 + `has_password` / `has_secret_key`，页面保存时留空表示保持原值。
- **响应头**：`/vw-admin/*` 统一输出 CSP（`script-src 'self'`）、`X-Frame-Options: DENY`、`X-Content-Type-Options: nosniff`、`Referrer-Policy`、`Permissions-Policy`、`Cache-Control: no-store`。
- **请求校验**：写 API 需要 `X-VW-Admin: 1` 头；`/admin` 子路径的非只读请求校验 `Origin` / `Referer` 同源。
- **容器加固**：非 root `1000:1000`、根文件系统只读、`/tmp` tmpfs（`noexec,nosuid`）、`cap_drop: ALL`、`no-new-privileges`、固定基础镜像与依赖版本、`json-file` 日志轮转。
- **恢复助手**：仅监听本机 Unix Socket，校验共享令牌与暂存路径，只支持 `ping` / `status` / `restore`；不向网关容器暴露 Docker socket。

## 测试

测试共 34 项 `unittest`，覆盖加密解密、归档安全、离线解密、会话与限流、恢复状态协调、2FA challenge、审计日志、分块上传、通知、调度租约、配置密钥迁移、上传校验重试与 WebDAV HEAD 回退等。

使用已构建的镜像运行：

```bash
docker run --rm \
  -e ENABLE_BACKUP_SCHEDULER=0 \
  -e PYTHONDONTWRITEBYTECODE=1 \
  -v "$PWD:/src" -w /src --entrypoint python \
  vaultwarden-admin:latest -m unittest discover -s tests -v
```

或本地 Python 3.12 环境：

```bash
pip install -r requirements.txt
ENABLE_BACKUP_SCHEDULER=0 python3 -m unittest discover -s tests -v
```

## API 概览

所有接口位于 `BASE_PATH + "/api/"` 下，除登录接口外需要会话 Cookie；非 GET 请求需要 `X-VW-Admin: 1` 头。

- 认证：`POST login`、`POST login/2fa`、`POST logout`、`POST logout-all`、`GET me`
- 审计：`GET audit?q=&limit=&offset=`
- 设置：`GET/POST settings`、`POST settings/reset`、`POST settings/backup`、`POST settings/test-smtp`
- 用户 / 组织：`GET users`、`POST users/invite`、`POST users/update-revision`、`POST users/org-type`、`POST users/<uuid>/<action>`、`GET orgs`、`POST orgs/<uuid>/delete`
- 诊断：`GET diagnostics`、`GET diagnostics/support`、`GET diagnostics/http`
- 备份：`GET/POST backups/destinations`、`GET/POST backups/plans`、`POST backups/run`、`GET backups/runs`、`GET backups/runs/<id>/download`、`POST backups/runs/<id>/restore`、分块上传 `backups/import/chunk/*`、通知 `GET/POST backups/notify`、密钥 `GET/POST backups/encryption` 等；完整路由见 `app.py` 与 `backup_core/restore.py`。

## 已知限制

- 网关登录仅支持 **TOTP（Vaultwarden `twoFactorProvider=0`）**；仅启用 Passkey / WebAuthn 的账号无法通过网关登录，需要先在 Vaultwarden 启用身份验证器。
- 备份与恢复面向 **SQLite** 数据目录；使用外部 MySQL / PostgreSQL 时 `db` / `full` 备份不适用。
- 调度器设计为单 worker 运行，多 worker 通过租约避免重复；建议保持 `gunicorn -w 1`。
- 系统设置的中文标签来自内置映射表；Vaultwarden 新增字段若未收录会回退显示官方英文字段。
- WebDAV 已对多个真实服务验证，包括对 `HEAD` 返回 `Content-Length: 0` 的兼容处理；S3 代码路径已通过本地 S3 兼容服务验证，尚未连接真实公有云 S3 做集成测试。
- 后台“上传恢复”受反向代理 / CDN 请求体上限影响；例如 Cloudflare 免费套餐约 100 MB，大归档建议走本地 / WebDAV / S3 目标恢复。
- 一键恢复助手需要宿主机 root 权限和 systemd，并写死了默认路径；路径不同需同时修改脚本与环境配置。
- 仅适合单管理员邮箱白名单模式；多管理员 / 细粒度权限不在当前范围内。

## 许可证

本项目基于 [GNU Affero General Public License v3.0](LICENSE)（`AGPL-3.0-only`）开源。

使用前请自行评估部署环境、备份密钥保管和恢复演练。Vaultwarden 本身采用 GPL-3.0，本项目为独立的管理界面与备份工具，与 Vaultwarden 官方无关。