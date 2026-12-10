#!/bin/sh
# 印出交接用的資料，只能印一次：印完就刪掉 secrets/handoff.env。
# 用 root 在互動式 SSH 視窗裡執行：/opt/stacks/mediamtx/handoff-once.sh
set -eu
cd "$(dirname "$0")"
F=secrets/handoff.env

fail() { printf '%s\n' "$1" >&2; exit 1; }
# 網域和 IP 從同一個資料夾的 .env 讀（見 vps/.env.example）
conf() { sed -n "s/^$1=//p" .env 2>/dev/null | tail -n 1 | tr -d "\"' "; }
DOMAIN=$(conf DOMAIN)
VPS_PUBLIC_IP=$(conf VPS_PUBLIC_IP)
PI_IP=$(conf PI_IP)

[ "$(id -u)" = 0 ] || fail "要用 root 執行。"
[ -t 1 ] || fail "只能在互動式終端機裡執行，輸出不能導到檔案或其他程式。"
[ -n "$DOMAIN" ] && [ -n "$VPS_PUBLIC_IP" ] && [ -n "$PI_IP" ] || fail ".env 裡缺 DOMAIN、VPS_PUBLIC_IP 或 PI_IP"
[ -f "$F" ] || fail "交接檔已經不在了：可能已經印過，或還沒執行 setup.sh。要重新產生：sudo sh setup.sh --new"

MOBLIN_PASS='' OBS_PASS='' PUBLISH_PASSPHRASE='' READ_PASSPHRASE=''
# shellcheck source=/dev/null
. "./$F"
[ -n "$MOBLIN_PASS" ] && [ -n "$OBS_PASS" ] && [ -n "$PUBLISH_PASSPHRASE" ] && [ -n "$READ_PASSPHRASE" ] || fail "交接檔內容不完整"

cat <<EOF

==== 1. Moblin 推流網址（存進密碼管理器）====
srt://srt.$DOMAIN:8890?streamid=publish:irl:moblin:${MOBLIN_PASS}&passphrase=${PUBLISH_PASSPHRASE}

==== 2. OBS 讀取網址（存進密碼管理器）====
srt://$VPS_PUBLIC_IP:8890?streamid=read:irl:obs:${OBS_PASS}&passphrase=${READ_PASSPHRASE}&latency=500000
（ffmpeg 的 latency 單位是微秒，500000 就是 500 ms）

==== 3. NOALBS 要加的伺服器（沒有秘密）====
名稱 vps-srt，類型 Mediamtx，statsUrl 填 http://$PI_IP:8096/v3/paths/get/irl

EOF

if command -v shred >/dev/null 2>&1; then shred -u "$F"; else rm -f "$F"; fi
[ ! -e "$F" ] || fail "交接檔刪除失敗，請手動刪除：$PWD/$F"
echo "交接檔已刪除，這些資料不會再印第二次。"
echo "存進密碼管理器之後：輸入 exit → cls → 關掉這個視窗。"
