#!/usr/bin/env bash
# Interactive initializer for the bundled Vaultwarden + vw-admin-gateway stack.
# Run from the repository root: sudo bash deploy/install.sh
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STACK_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
VW_IMAGE="vaultwarden/server:1.38.0-alpine@sha256:2a74f1a9c84a5c51a516e506628b0ceadc4b86d59612857a724f4a0f91aa9707"

die() { echo "错误：$*" >&2; exit 1; }
warn() { echo "提示：$*" >&2; }
info() { echo "==> $*"; }

usage() {
  cat <<'EOF'
用法：sudo bash deploy/install.sh

交互式部署内置的 Vaultwarden + 管理后台栈：
  - 生成随机 SECRET_KEY、ADMIN_TOKEN、RESTORE_HELPER_TOKEN
  - 生成 Argon2id ADMIN_TOKEN PHC 哈希写入 vaultwarden.env
  - 创建数据目录、备份目录并设置权限
  - 启动 Vaultwarden 与管理后台容器
  - 可选安装宿主机一键恢复助手（systemd）

非交互环境变量：
  VW_DOMAIN                  访问域名，例如 vault.example.com
  VW_ADMIN_EMAIL             管理员邮箱（需与 Vaultwarden 首个账号一致）
  VW_INSTALL_RESTORE_HELPER  1 或 0，是否安装恢复助手（默认交互询问）
  VW_OVERWRITE_CONFIG        1 时允许备份并覆盖已有配置文件

部署后还需要：
  1. 把 nginx.conf 内容加入域名的 HTTPS server 块并 reload Nginx
  2. 打开主站注册第一个账号（使用上面的管理员邮箱）
  3. 关闭 SIGNUPS_ALLOWED 并重启 vaultwarden
  4. 打开 /vw-admin/ 登录管理后台
EOF
}

case "${1:-}" in
  -h|--help) usage; exit 0 ;;
  "") ;;
  *) echo "未知参数：$1" >&2; usage >&2; exit 2 ;;
esac

if [[ "${EUID:-$(id -u)}" -ne 0 ]]; then
  die "需要 root 权限，请使用：sudo bash deploy/install.sh"
fi

[[ -f "$STACK_DIR/docker-compose.yml" && -f "$STACK_DIR/Dockerfile" ]] || die "请在仓库根目录运行本脚本（未找到 docker-compose.yml / Dockerfile）"
[[ "$STACK_DIR" != *" "* ]] || die "安装路径不能包含空格（systemd EnvironmentFile 不支持），请移动到如 /opt/vaultwarden-admin"

command -v docker >/dev/null 2>&1 || die "未找到 docker，请先安装 Docker"
docker compose version >/dev/null 2>&1 || die "未找到 docker compose 插件"
command -v openssl >/dev/null 2>&1 || die "未找到 openssl"
command -v curl >/dev/null 2>&1 || die "未找到 curl"

confirm() {
  local preset="$1" prompt="$2" default="${3:-N}" answer
  if [[ -n "$preset" ]]; then
    [[ "$preset" =~ ^(1|y|Y|yes|YES|true)$ ]]
    return
  fi
  if ! read -r -p "$prompt" answer; then
    echo
    answer="$default"
  fi
  answer="${answer:-$default}"
  [[ "$answer" =~ ^[Yy] ]]
}

# ---------- 1. Domain & admin email ----------
raw_domain="${VW_DOMAIN:-}"
while true; do
  if [[ -z "$raw_domain" ]]; then
    read -r -p "Vaultwarden 访问域名（例如 vault.example.com）: " raw_domain || die "未输入域名"
  fi
  raw_domain="${raw_domain%/}"
  if [[ "$raw_domain" =~ ^https?:// ]]; then
    DOMAIN_URL="$raw_domain"
  else
    DOMAIN_URL="https://$raw_domain"
  fi
  if [[ "$DOMAIN_URL" =~ ^https?://[^/[:space:]]+$ ]]; then
    break
  fi
  [[ -n "${VW_DOMAIN:-}" ]] && die "VW_DOMAIN 格式不正确"
  echo "域名格式不正确，请重试" >&2
  raw_domain=""
done
if [[ "$DOMAIN_URL" == http://* ]]; then
  COOKIE_SECURE=0
  warn "使用 HTTP 域名，已设置 COOKIE_SECURE=0；生产环境请使用 HTTPS"
else
  COOKIE_SECURE=1
fi

raw_email="${VW_ADMIN_EMAIL:-}"
while true; do
  if [[ -z "$raw_email" ]]; then
    read -r -p "管理后台登录邮箱（需与 Vaultwarden 管理员账号一致）: " raw_email || die "未输入邮箱"
  fi
  raw_email="$(echo "$raw_email" | tr -d '[:space:]')"
  if [[ "$raw_email" =~ ^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$ ]]; then
    ADMIN_EMAIL="$raw_email"
    break
  fi
  [[ -n "${VW_ADMIN_EMAIL:-}" ]] && die "VW_ADMIN_EMAIL 格式不正确"
  echo "邮箱格式不正确，请重试" >&2
  raw_email=""
done

# ---------- 2. Existing configuration backup ----------
existing=()
for f in .env vaultwarden.env restore-helper.env; do
  [[ -e "$STACK_DIR/$f" ]] && existing+=("$f")
done
if (( ${#existing[@]} > 0 )); then
  echo "检测到已有配置：${existing[*]}"
  if ! confirm "${VW_OVERWRITE_CONFIG:-}" "继续会先备份旧配置再重新生成，是否继续？[y/N] " "N"; then
    echo "已取消"
    exit 0
  fi
  backup_dir="$STACK_DIR/config-backups/$(date +%Y%m%d-%H%M%S)"
  mkdir -p "$backup_dir"
  chmod 700 "$STACK_DIR/config-backups" "$backup_dir"
  for f in "${existing[@]}"; do
    cp -a "$STACK_DIR/$f" "$backup_dir/$f"
  done
  echo "旧配置已备份到：$backup_dir"
fi

# ---------- 3. Directories ----------
info "准备数据目录..."
mkdir -p "$STACK_DIR/data/vaultwarden" "$STACK_DIR/data/gateway" "$STACK_DIR/backups"
chown -R 1000:1000 "$STACK_DIR/data/vaultwarden" "$STACK_DIR/data/gateway" "$STACK_DIR/backups"
chmod 700 "$STACK_DIR/data/vaultwarden" "$STACK_DIR/data/gateway" "$STACK_DIR/backups"

# ---------- 4. Secrets and Argon2 ADMIN_TOKEN ----------
info "生成随机密钥..."
SECRET_KEY="$(openssl rand -hex 32)"
ADMIN_TOKEN="$(openssl rand -hex 24)"
RESTORE_HELPER_TOKEN="$(openssl rand -hex 32)"

info "拉取 Vaultwarden 镜像（用于生成 Argon2id 哈希）..."
docker pull "$VW_IMAGE" >/dev/null || die "拉取 Vaultwarden 镜像失败，请检查网络/Docker"

hash_admin_token() {
  local token="$1" cmd out hash=""
  command -v script >/dev/null 2>&1 || return 1
  printf -v cmd 'docker run --rm -it %q /vaultwarden hash' "$VW_IMAGE"
  if command -v timeout >/dev/null 2>&1; then
    out="$(printf '%s\n%s\n' "$token" "$token" | timeout 90 script -qec "$cmd" /dev/null 2>/dev/null | tr -d '\r' || true)"
  else
    out="$(printf '%s\n%s\n' "$token" "$token" | script -qec "$cmd" /dev/null 2>/dev/null | tr -d '\r' || true)"
  fi
  hash="$(printf '%s\n' "$out" | sed -n "s/^ADMIN_TOKEN='\(.*\)'$/\1/p" | tail -n 1)"
  if [[ "$hash" == \$argon2id\$* ]]; then
    printf '%s' "$hash"
    return 0
  fi
  return 1
}

if VW_ADMIN_TOKEN_HASH="$(hash_admin_token "$ADMIN_TOKEN")"; then
  VW_ADMIN_TOKEN_LINE="ADMIN_TOKEN='${VW_ADMIN_TOKEN_HASH}'"
  ADMIN_TOKEN_MODE="Argon2id PHC"
else
  VW_ADMIN_TOKEN_LINE="ADMIN_TOKEN=${ADMIN_TOKEN}"
  ADMIN_TOKEN_MODE="plaintext（未检测到 script/伪终端，官方后台会提示不安全）"
  warn "未能自动生成 Argon2id 哈希，vaultwarden.env 将使用明文 ADMIN_TOKEN"
fi

# ---------- 5. Write configuration ----------
umask 077
cat > "$STACK_DIR/vaultwarden.env" <<EOF
# Generated by deploy/install.sh
DOMAIN=$DOMAIN_URL
SIGNUPS_ALLOWED=true
TZ=Asia/Shanghai
$VW_ADMIN_TOKEN_LINE
ADMIN_RATELIMIT_MAX_BURST=20
ADMIN_RATELIMIT_SECONDS=300
ADMIN_SESSION_LIFETIME=120

# Optional SMTP (for Vaultwarden verification / invitation emails):
# SMTP_HOST=smtp.example.com
# SMTP_FROM=no-reply@example.com
# SMTP_FROM_NAME=Vaultwarden
# SMTP_PORT=587
# SMTP_SECURITY=starttls
# SMTP_USERNAME=
# SMTP_PASSWORD=
# SMTP_TIMEOUT=15
EOF
chmod 600 "$STACK_DIR/vaultwarden.env"

cat > "$STACK_DIR/.env" <<EOF
# Generated by deploy/install.sh — gateway configuration
SECRET_KEY=$SECRET_KEY
ADMIN_TOKEN=$ADMIN_TOKEN
ADMIN_EMAIL=$ADMIN_EMAIL
VW_INTERNAL_URL=http://127.0.0.1:8080
BASE_PATH=/vw-admin
COOKIE_SECURE=$COOKIE_SECURE
SESSION_MAX_AGE=28800
BRAND_NAME=Vaultwarden Admin
BRAND_SHORT=V
RESTORE_HELPER_SOCKET=/app/data/restore-helper/helper.sock
RESTORE_HELPER_TOKEN=$RESTORE_HELPER_TOKEN
RESTORE_HELPER_TIMEOUT=600
HOST_DATA_DIR=$STACK_DIR/data/gateway
BACKUP_DATA_DIR=/app/data
VW_DATA_DIR=/vw-data
BACKUPS_LOCAL_ROOT=/backups
APP_TZ=Asia/Shanghai
EOF
chmod 600 "$STACK_DIR/.env"

# ---------- 6. Start stack ----------
info "启动容器..."
cd "$STACK_DIR"
if docker compose pull vw-admin-gateway >/dev/null 2>&1; then
  docker compose up -d --no-build
else
  echo "GHCR 镜像不可用，改为本地构建..."
  docker compose up -d --build
fi

info "等待服务健康检查..."
healthy=0
for _ in $(seq 1 60); do
  if curl -fsS http://127.0.0.1:8090/healthz >/dev/null 2>&1; then
    healthy=1
    break
  fi
  sleep 2
done
if (( healthy == 0 )); then
  echo "管理后台健康检查失败，最近日志：" >&2
  docker compose ps >&2 || true
  docker compose logs --tail=40 vw-admin-gateway >&2 || true
  die "启动失败，请检查上面的日志"
fi
if ! curl -fsS http://127.0.0.1:8080/alive >/dev/null 2>&1; then
  warn "Vaultwarden /alive 暂未返回成功，请检查 docker compose ps / logs vaultwarden"
fi

# ---------- 7. Optional restore helper ----------
install_helper=""
if confirm "${VW_INSTALL_RESTORE_HELPER:-}" "安装一键恢复助手（systemd，可选）？[Y/n] " "Y"; then
  install_helper=1
  command -v python3 >/dev/null 2>&1 || die "安装恢复助手需要 python3，请先安装或重跑时选择不安装"
  info "安装恢复助手..."
  install -d -m 755 /usr/local/sbin
  install -m 755 "$STACK_DIR/deploy/vw-restore" /usr/local/sbin/vw-restore
  install -m 755 "$STACK_DIR/deploy/vw-restore-helper.py" /usr/local/sbin/vw-restore-helper

  cat > "$STACK_DIR/restore-helper.env" <<EOF
# Generated by deploy/install.sh — vw-restore-helper.service
RESTORE_HELPER_TOKEN=$RESTORE_HELPER_TOKEN
RESTORE_HELPER_GID=1000
RESTORE_HELPER_SOCKET=$STACK_DIR/data/gateway/restore-helper/helper.sock
RESTORE_HELPER_STATE=$STACK_DIR/data/gateway/restore-helper/last-result.json
VW_RESTORE_SCRIPT=/usr/local/sbin/vw-restore
VW_STAGE_ROOT=$STACK_DIR/data/gateway/restore
VW_DATA_DIR_HOST=$STACK_DIR/data/vaultwarden
VW_COMPOSE_DIR=$STACK_DIR
VW_SAFETY_DIR=/root/backups/vw-restores
VW_RESTORE_TIMEOUT=600
EOF
  chmod 600 "$STACK_DIR/restore-helper.env"

  if command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; then
    sed "s|/opt/vaultwarden-admin|${STACK_DIR}|g" \
      "$STACK_DIR/deploy/vw-restore-helper.service" > /etc/systemd/system/vw-restore-helper.service
    systemctl daemon-reload
    if systemctl enable --now vw-restore-helper; then
      echo "恢复助手已启动：vw-restore-helper.service"
    else
      warn "恢复助手启动失败，请检查：systemctl status vw-restore-helper"
      install_helper=0
    fi
  else
    warn "当前环境没有可用的 systemd，已跳过恢复助手服务安装"
    install_helper=0
  fi
else
  install_helper=0
fi

# ---------- 8. Summary ----------
helper_env_note=""
if [[ "$install_helper" == "1" ]]; then
  helper_env_note="
          ${STACK_DIR}/restore-helper.env（恢复助手，600）"
fi

cat <<EOF

============================================================
部署完成
============================================================
管理后台：${DOMAIN_URL}/vw-admin/
主站：    ${DOMAIN_URL}
配置文件：${STACK_DIR}/.env（网关，600）
          ${STACK_DIR}/vaultwarden.env（Vaultwarden，600）${helper_env_note}
ADMIN_TOKEN 模式：${ADMIN_TOKEN_MODE}
恢复助手：$([[ "$install_helper" == "1" ]] && echo "已安装" || echo "未安装（后台一键恢复不可用，备份/下载/离线解密仍可用）")

接下来：
1. 参考 ${STACK_DIR}/deploy/nginx-site.conf.example 配置 Nginx HTTPS 站点，或把 ${STACK_DIR}/nginx.conf 加入已有 HTTPS server { }，然后执行 nginx -t && nginx -s reload
2. 打开 ${DOMAIN_URL} 注册第一个账号，邮箱使用 ${ADMIN_EMAIL}
3. 注册完成后关闭公开注册：
   sed -i 's/^SIGNUPS_ALLOWED=.*/SIGNUPS_ALLOWED=false/' ${STACK_DIR}/vaultwarden.env
   cd ${STACK_DIR} && docker compose up -d vaultwarden
4. 打开 ${DOMAIN_URL}/vw-admin/ 用该账号、主密码和验证码登录
EOF