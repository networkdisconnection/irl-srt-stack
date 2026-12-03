#!/bin/sh
# IRL 方案 B 第 1 階段：產生 VPS 上 MediaMTX 的帳密和 SRT passphrase。這個腳本不會印出任何秘密。
#   sudo sh setup.sh         第一次產生
#   sudo sh setup.sh --new   全部換一組新的（之後要 docker compose restart，並重新交接）
# 產生的檔案：
#   mediamtx.yml             帳密的 SHA-256 雜湊、passphrase 明文（600，擁有者 65534 = 容器的使用者）
#   secrets/handoff.env      交接用的明文（600，root）。用 handoff-once.sh 印一次，印完就刪掉
#   secrets/mtx-api-basic    Caddy 呼叫 API 時帶的 Basic auth（600，root）
set -eu
cd "$(dirname "$0")"
umask 077

T=mediamtx.yml.template
F=mediamtx.yml
D=secrets

fail() { printf '%s\n' "$1" >&2; exit 1; }

[ "$(id -u)" = 0 ] || fail "要用 root 執行：sudo sh setup.sh ${1:-}"
case "${1:-}" in
  ""|--new) ;;
  *) fail "不認得的參數：$1（只有 --new，是兩個半形的減號）" ;;
esac
[ -f "$T" ] || fail "這個資料夾裡沒有 $T"
if [ -e "$F" ] && [ "${1:-}" != "--new" ]; then
  fail "$F 已經存在，不重新產生。要換一組新的：sudo sh setup.sh --new"
fi

# 密碼 32 個字元、passphrase 40 個字元。去掉 0/O/1/l/I 這些容易看錯的字，剩 57 種字元。
rnd() { LC_ALL=C tr -dc 'A-HJ-NP-Za-km-z2-9' </dev/urandom | head -c "$1"; }
# MediaMTX 的雜湊格式：sha256: + base64(SHA-256(明文))
h() { printf '%s' "$1" | openssl dgst -binary -sha256 | openssl base64 -A; }

MOBLIN_PASS=$(rnd 32)
OBS_PASS=$(rnd 32)
API_PASS=$(rnd 32)
PUBLISH_PASSPHRASE=$(rnd 40)
READ_PASSPHRASE=$(rnd 40)
for v in "$MOBLIN_PASS" "$OBS_PASS" "$API_PASS"; do [ ${#v} -eq 32 ] || fail "亂數長度不對，沒有寫入任何檔案"; done
for v in "$PUBLISH_PASSPHRASE" "$READ_PASSPHRASE"; do [ ${#v} -eq 40 ] || fail "亂數長度不對，沒有寫入任何檔案"; done
[ "$PUBLISH_PASSPHRASE" != "$READ_PASSPHRASE" ] || fail "兩把 passphrase 剛好相同，請再執行一次"

mkdir -p "$D"
chmod 700 "$D"

# 替換規則寫在 600 的暫存檔裡，秘密不會出現在任何程式的命令列參數上。
SED="$D/.render.$$.sed"
NEW="$F.new.$$"
trap 'rm -f "$SED" "$NEW"' EXIT
{
  printf 's|__MOBLIN_USER_HASH__|%s|\n' "$(h moblin)"
  printf 's|__MOBLIN_PASS_HASH__|%s|\n' "$(h "$MOBLIN_PASS")"
  printf 's|__OBS_USER_HASH__|%s|\n' "$(h obs)"
  printf 's|__OBS_PASS_HASH__|%s|\n' "$(h "$OBS_PASS")"
  printf 's|__API_USER_HASH__|%s|\n' "$(h api)"
  printf 's|__API_PASS_HASH__|%s|\n' "$(h "$API_PASS")"
  printf 's|__PUBLISH_PASSPHRASE__|%s|\n' "$PUBLISH_PASSPHRASE"
  printf 's|__READ_PASSPHRASE__|%s|\n' "$READ_PASSPHRASE"
} > "$SED"
sed -f "$SED" "$T" > "$NEW"
if grep -q '__[A-Z_]*__' "$NEW"; then fail "還有沒替換到的佔位字串，沒有寫入 $F"; fi
chown 65534:65534 "$NEW"
chmod 600 "$NEW"
mv -f "$NEW" "$F"

printf 'MOBLIN_PASS=%s\nOBS_PASS=%s\nPUBLISH_PASSPHRASE=%s\nREAD_PASSPHRASE=%s\n' \
  "$MOBLIN_PASS" "$OBS_PASS" "$PUBLISH_PASSPHRASE" "$READ_PASSPHRASE" > "$D/handoff.env"
printf 'api:%s' "$API_PASS" | openssl base64 -A > "$D/mtx-api-basic"
chmod 600 "$D/handoff.env" "$D/mtx-api-basic"

echo "已產生新的帳密和 passphrase（沒有印出任何秘密）："
echo "  $F：帳密雜湊與 passphrase（600，擁有者 65534）"
echo "  $D/handoff.env：交接用的資料，用 handoff-once.sh 印一次"
echo "  $D/mtx-api-basic：給 Caddy 用"
if [ "${1:-}" = "--new" ]; then
  echo "要讓新設定生效：docker compose restart；Caddy 也要重啟；然後重新交接。"
fi
