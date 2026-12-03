#!/bin/sh
# IRL 方案 B 第 2 階段：印出要設定到手機上的 OwnTracks 設定，只能印一次（印完就刪掉 secrets/vps-owntracks.env）。
# 用 root 在互動式終端機裡執行：sudo /opt/stacks/gps/handoff-once.sh
set -eu
cd "$(dirname "$0")"
F=secrets/vps-owntracks.env

fail() { printf '%s\n' "$1" >&2; exit 1; }

[ "$(id -u)" = 0 ] || fail "要用 root 執行：sudo $0"
[ -t 1 ] || fail "只能在互動式終端機裡執行，輸出不能導到檔案或其他程式。"
[ -f "$F" ] || fail "交接檔已經不在了：可能已經印過，或還沒執行 setup-vps.sh。要重新產生：sudo sh setup-vps.sh --new（之後要更新 VPS 的 Caddy）"
[ -f .env ] || fail "找不到 .env（「Home」連結要用它的 PUB_USER、PUB_PASS）"

python3 -I - "$F" .env <<'EOF'
import base64, json, sys, urllib.parse

def env(path):
    out = {}
    for line in open(path, encoding="utf-8"):
        line = line.rstrip("\n")
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            out[k.strip()] = v
    return out

vps, home = env(sys.argv[1]), env(sys.argv[2])
if not all(vps.get(k) for k in ("VPS_URL", "VPS_USER", "VPS_PASS")):
    sys.exit("交接檔內容不完整，沒有印出任何東西")
if not all(home.get(k) for k in ("PUB_USER", "PUB_PASS", "PI_IP")):
    sys.exit(".env 裡缺 PUB_USER、PUB_PASS 或 PI_IP，沒有印出任何東西")

# 兩個連結只差 url 和帳密；不帶 tid、deviceId，匯入時 OwnTracks 會沿用手機上現在的值。
COMMON = {"_type": "configuration", "mode": 3, "auth": True,
          "monitoring": 2, "locatorInterval": 15, "locatorDisplacement": 0}

def link(url, user, pw):
    cfg = dict(COMMON, url=url, username=user, password=pw)
    raw = json.dumps(cfg, separators=(",", ":"), ensure_ascii=False).encode()
    return "owntracks:///config?inline=" + urllib.parse.quote(base64.b64encode(raw).decode(), safe="")

print()
print("==== 1. OwnTracks 送到 VPS（存進密碼管理器）====")
print("URL   ", vps["VPS_URL"])
print("帳號  ", vps["VPS_USER"])
print("密碼  ", vps["VPS_PASS"])
print()
print("==== 2. 設定連結「VPS」（在 iPhone 上點一下就切換）====")
print(link(vps["VPS_URL"], vps["VPS_USER"], vps["VPS_PASS"]))
print()
print("==== 3. 設定連結「Home」（WireGuard 備援，送到 Pi）====")
print(link("http://%s:8098/pub" % home["PI_IP"], home["PUB_USER"], home["PUB_PASS"]))
print()
print("兩個連結的其他設定都相同：mode HTTP、monitoring 2、locatorInterval 15、locatorDisplacement 0；")
print("沒有帶 tid 和 deviceId，匯入時 OwnTracks 會沿用手機上現在的值。")
EOF

if command -v shred >/dev/null 2>&1; then shred -u "$F"; else rm -f "$F"; fi
[ ! -e "$F" ] || fail "交接檔刪除失敗，請手動刪除：$PWD/$F"
echo
echo "交接檔已刪除，VPS 的帳密不會再印第二次。"
echo "存進密碼管理器之後：輸入 exit → cls → 關掉這個視窗（Windows Terminal 開了還原工作階段的話，一定要先 cls）。"
