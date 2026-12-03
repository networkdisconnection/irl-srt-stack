#!/usr/bin/python3 -I
"""設定（或更換）SRT 自動切換控制程式用的 Cloudflare API token。

用法：在 Pi 上執行（還沒登入的話，先 ssh 到 Pi）
    sudo /opt/stacks/srt-failover/set-token.py

- token 用隱藏輸入讀取：貼上時畫面不會有任何反應，這是正常的。
  token 不會出現在畫面、指令歷史或系統日誌裡。
- 寫入前會先向 Cloudflare 確認兩件事：token 有效，而且讀得到 srt.<DOMAIN>（.env 的 DOMAIN）這筆 A 紀錄。
  兩項都通過，才寫進 cf-token（權限 600，擁有者 10103，也就是控制程式容器的 uid）。沒通過的話，檔案不會改動。
- 只印驗證結果（狀態、到期日、那筆紀錄目前指向哪裡），不印 token。
- 只有 DNS 權限的 token 查不到網域的 Zone ID，所以第一次會請你貼上 Zone ID（不是秘密），存在 zone-id。
- token 到期前（如果有設到期日），在 Cloudflare 把這把 token「Roll」或建一把新的，再執行一次這支就好。
"""
import getpass
import json
import os
import re
import sys
import urllib.error
import urllib.request

DIR = "/opt/stacks/srt-failover"
TOKEN_FILE = DIR + "/cf-token"
ZONE_FILE = DIR + "/zone-id"
CTL_UID = 10103
API = "https://api.cloudflare.com/client/v4"
ENV_FILE = DIR + "/.env"


def env_file(path):
    """讀 compose 用的 .env（KEY=VALUE；# 開頭是註解）。讀不到就回空的。"""
    out = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    out[k.strip()] = v.strip().strip("\"'")
    except OSError:
        pass
    return out


_CONF = env_file(ENV_FILE)
# Cloudflare 上的 zone（通常就是 DOMAIN）和要切換的那筆 A 紀錄（srt.<DOMAIN>）
ZONE = os.environ.get("CF_ZONE") or _CONF.get("CF_ZONE") or _CONF.get("DOMAIN", "")
RECORD = os.environ.get("RECORD") or ("srt." + _CONF["DOMAIN"] if _CONF.get("DOMAIN") else "")


class Stop(Exception):
    pass


def cf(token, path):
    req = urllib.request.Request(API + path, headers={"Authorization": "Bearer " + token,
                                                      "User-Agent": "srt-failover-setup/1"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return json.load(e)
        except ValueError:
            return {"success": False, "errors": [{"code": e.code, "message": "HTTP %d" % e.code}]}
    except (urllib.error.URLError, OSError) as e:
        raise Stop("連不到 Cloudflare API（%s）。請確認 Pi 的網路正常，再執行一次。" % e.__class__.__name__)


def errors(d):
    return "；".join("%s %s" % (x.get("code"), x.get("message")) for x in d.get("errors") or []) or "沒有錯誤訊息"


def main():
    if os.geteuid() != 0:
        raise Stop("請用 sudo 執行：sudo " + DIR + "/set-token.py")
    if not ZONE or not RECORD:
        raise Stop("找不到網域設定：請在 " + ENV_FILE + " 設定 DOMAIN（例如 DOMAIN=example.com）。")
    if not os.path.isfile(TOKEN_FILE):
        raise Stop("找不到 " + TOKEN_FILE + "，這台不是 Pi。請先 ssh 到 Pi，再執行一次。")
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise Stop("請直接在終端機裡執行（需要你貼上 token）。")

    print("貼上 token 時畫面不會有任何反應，這是正常的；貼上後按 Enter。")
    token = re.sub(r"\s+", "", getpass.getpass("Cloudflare token："))
    if not token:
        raise Stop("沒有讀到內容。請再執行一次：在視窗裡按滑鼠右鍵（或 Ctrl+V）貼上，再按 Enter。")
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,200}", token):
        raise Stop("貼上的內容看起來不是 token（token 只有英文字母、數字、- 和 _）。請只複製 token 本身。")

    v = cf(token, "/user/tokens/verify")
    r = v.get("result") or {}
    if not v.get("success") or r.get("status") != "active":
        raise Stop("Cloudflare 不接受這把 token（%s）。請確認複製的是完整、最新的 token。" % errors(v))
    print("✓ token 有效，到期時間：%s" % (r.get("expires_on") or "沒有設定"))

    zone_id = ""
    z = cf(token, "/zones?name=" + ZONE)
    if z.get("success") and len(z.get("result") or []) == 1:
        zone_id = z["result"][0].get("id", "")
    if not zone_id and os.path.isfile(ZONE_FILE):
        zone_id = open(ZONE_FILE).read().strip()
    if not zone_id:
        print("這把 token 只有 DNS 權限，查不到網域的 Zone ID（這是正常的）。")
        print("請在 Cloudflare 點進 " + ZONE + "，到「概觀」(Overview) 頁面右下角的「API」區塊複製 Zone ID。")
        zone_id = input("貼上 Zone ID 後按 Enter（不是秘密，會顯示出來）：").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{32}", zone_id):
        raise Stop("Zone ID 應該是 32 個字元，只有 0-9 和 a-f。")

    d = cf(token, "/zones/%s/dns_records?type=A&name=%s" % (zone_id, RECORD))
    if not d.get("success"):
        raise Stop("這把 token 讀不到 %s 的 DNS 紀錄（%s）。請確認權限是 Zone → DNS → Edit、"
                   "Zone Resources 選的是 %s，而且 Zone ID 是這個網域的。" % (ZONE, errors(d), ZONE))
    recs = d.get("result") or []
    if len(recs) != 1:
        raise Stop("%s 的 A 紀錄有 %d 筆，應該剛好 1 筆。" % (RECORD, len(recs)))
    rec = recs[0]
    print("✓ 讀得到 DNS 紀錄：%s → %s，TTL %s，%s" % (
        RECORD, rec.get("content"), "自動" if rec.get("ttl") == 1 else rec.get("ttl"),
        "經過 Cloudflare 代理（應該要是 DNS only）" if rec.get("proxied") else "DNS only"))

    fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_TRUNC)
    with os.fdopen(fd, "w") as fh:
        fh.write(token)
    os.chown(TOKEN_FILE, CTL_UID, CTL_UID)
    os.chmod(TOKEN_FILE, 0o600)
    if open(TOKEN_FILE).read() != token:
        print("✗ 寫入後讀回不一致。請檢查磁碟空間和 cf-token 的權限，再執行一次。")
        sys.exit(1)
    if not os.path.isfile(ZONE_FILE) or open(ZONE_FILE).read() != zone_id + "\n":
        with open(ZONE_FILE, "w") as fh:
            fh.write(zone_id + "\n")
        os.chmod(ZONE_FILE, 0o644)
    print("✓ 已寫入 %s（%d 個字元，權限 600，擁有者 %d）" % (TOKEN_FILE, len(token), CTL_UID))
    print("✓ Zone ID 存在 " + ZONE_FILE)
    print("完成。")


if __name__ == "__main__":
    try:
        main()
    except Stop as e:
        print("✗ %s\n  檔案沒有改動。" % e)
        sys.exit(1)
    except (KeyboardInterrupt, EOFError):
        print("\n已取消，檔案沒有改動。")
        sys.exit(1)
