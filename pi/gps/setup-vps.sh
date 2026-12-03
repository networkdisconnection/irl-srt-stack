#!/bin/sh
# IRL 方案 B 第 2 階段：產生 OwnTracks 送到 VPS（gps.<DOMAIN>）用的帳號密碼。不印任何秘密。
#   sudo sh setup-vps.sh         第一次產生
#   sudo sh setup-vps.sh --new   換一組（之後要把 secrets/gps-pub-auth.caddy 複製到 VPS 的
#                                /opt/stacks/caddy/gps-pub-auth.caddy、重啟 Caddy，再重新交接）
# 產生的檔案：
#   secrets/vps-owntracks.env    明文帳密（600，root）。只給 handoff-once.sh 印一次，印完就刪掉
#   secrets/gps-pub-auth.caddy   VPS 上 Caddy 的 basic_auth 區塊，只有 bcrypt 雜湊（600，root）
# 明文密碼只在這台 Pi 上產生；VPS 只拿到 bcrypt 雜湊。
set -eu
cd "$(dirname "$0")"
umask 077

D=secrets
CADDY_IMG=caddy:2.11.9@sha256:4851e54a46b206517c574821bb5cc67f170d2156041e9fbc4c9193b45e84a75b

fail() { printf '%s\n' "$1" >&2; exit 1; }

# 網域從同一個資料夾的 .env 讀（DOMAIN=example.com）
DOMAIN=$(sed -n 's/^DOMAIN=//p' .env 2>/dev/null | tail -n 1 | tr -d "\"' ")
[ -n "$DOMAIN" ] || fail "找不到 .env 裡的 DOMAIN（例如 DOMAIN=example.com）"

[ "$(id -u)" = 0 ] || fail "要用 root 執行：sudo sh setup-vps.sh ${1:-}"
case "${1:-}" in
  ""|--new) ;;
  *) fail "不認得的參數：$1（只有 --new）" ;;
esac
if [ -e "$D/gps-pub-auth.caddy" ] && [ "${1:-}" != "--new" ]; then
  fail "已經產生過了，不重新產生。要換一組：sudo sh setup-vps.sh --new"
fi

# 帳號 12 個字元（ot 開頭）、密碼 32 個字元；都去掉 0/O/1/l/I 這些容易看錯的字。
rnd() { LC_ALL=C tr -dc "$1" </dev/urandom | head -c "$2"; }
U="ot$(rnd 'a-km-z2-9' 10)"
P=$(rnd 'A-HJ-NP-Za-km-z2-9' 32)
[ ${#U} -eq 12 ] && [ ${#P} -eq 32 ] || fail "亂數長度不對，沒有寫入任何檔案"

# bcrypt 用 Caddy 自己的工具算；密碼從 stdin 給，不會出現在命令列參數上。
H=$(printf '%s' "$P" | docker run --rm -i --network none "$CADDY_IMG" caddy hash-password --algorithm bcrypt) \
  || fail "bcrypt 失敗，沒有寫入任何檔案"
case "$H" in
  '$2a$'*|'$2b$'*|'$2y$'*) ;;
  *) fail "bcrypt 的輸出格式不對，沒有寫入任何檔案" ;;
esac

mkdir -p "$D"
chmod 700 "$D"
printf 'VPS_URL=https://gps.%s/pub\nVPS_USER=%s\nVPS_PASS=%s\n' "$DOMAIN" "$U" "$P" > "$D/vps-owntracks.env"
printf '# OwnTracks → gps.%s 的 Basic auth（bcrypt）。由 Pi 的 /opt/stacks/gps/setup-vps.sh 產生。\nbasic_auth {\n\t%s %s\n}\n' "$DOMAIN" "$U" "$H" > "$D/gps-pub-auth.caddy"
chmod 600 "$D/vps-owntracks.env" "$D/gps-pub-auth.caddy"

echo "已產生新的帳號密碼（沒有印出任何秘密）："
echo "  $D/vps-owntracks.env：交接用的帳密，用 handoff-once.sh 印一次"
echo "  $D/gps-pub-auth.caddy：複製到 VPS 的 /opt/stacks/caddy/gps-pub-auth.caddy，再重啟 Caddy"
