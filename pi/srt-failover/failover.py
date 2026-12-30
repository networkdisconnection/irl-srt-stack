#!/usr/bin/env python3
"""IRL 方案 B 第 4 階段：SRT 自動切換控制程式（srt-failover）。

VPS 掛掉、或從家裡連不到 VPS 時，把 srt.<DOMAIN> 的 A 記錄改指到家裡的 WAN2；
VPS 恢復、而且連續正常 10 分鐘後，再改回 VPS。只用 Python 標準函式庫。

指令（主機上用 /opt/stacks/srt-failover/srtctl <指令>，它會用 docker exec 執行這裡）：
  run          常駐（容器的主程式）
  status       顯示目前狀態
  force-home   強制指向家裡（家裡的 MediaMTX 不正常時，仍然不會切過去）
  force-vps    強制指向 VPS
  auto         回到自動模式
強制模式寫在 /state/mode.json，重啟後仍然有效。

規則：
  - 每 10 秒檢查兩件事：
      VPS：經 Pi nginx :8096 讀 hub 的 /health（只有 VPS 的 MediaMTX API 有回應時才回 200）。
      家裡：Pi 本機的 MediaMTX API。
  - 指向 VPS 時：VPS 連續 3 次失敗、而且家裡正常，才切到家裡（TTL 60，DNS only）。
  - VPS 沒有回應時，先分清楚是 VPS 壞了，還是只有家裡到 VPS 的線路不通。後面這種先不切，連續失敗
    18 次（3 分鐘）才切。符合下面任何一項就算 VPS 還活著：
      · VPS 的 SRT 埠有回應，代表影像的路是通的。
      · 從 Cloudflare 連得到 VPS，從家裡卻連不到它的 443。
    （線路常常斷一分鐘就好，每次都切的話是白切。）
  - 指向家裡時：VPS 連續正常 10 分鐘，就切回 VPS。
    另外加了一條：家裡的 MediaMTX 壞掉、而 VPS 已經恢復（連續 3 次正常）時，不等 10 分鐘就切回。
  - 兩次自動切換至少隔 5 分鐘（管理指令強制切換不受這個限制）。
  - 家裡的 MediaMTX 不正常時，絕對不切到家裡，強制模式也一樣。
  - 每次改完都用 API 讀回確認；失敗就重試，最多 3 次，之後記一筆錯誤，60 秒後再試（成功前不重複記錄）。
  - 啟動時先讀 DNS 目前指向哪裡，從那個狀態接著運作，啟動時不改 DNS。
  - 每 60 秒重讀一次 DNS 記錄；被手動改掉時，從新的狀態接著運作。
  - 家裡連不到 Cloudflare API（連線錯誤，不是 Cloudflare 回錯誤）時，代表可能是家裡或 Pi 自己斷網：
    這段期間 VPS 的檢查失敗不算數；要切到家裡時遇到連線錯誤，這次就不切、不重試，並把失敗次數歸零。
    網路恢復、讀到 DNS 記錄之後，VPS 要再連續失敗 3 次才會切。（不然 Pi 斷網再接回的那一刻，
    Cloudflare 已經連得上、VPS 檢查還沒恢復，就會誤切到家裡。）
  - log 只在狀態改變時寫一行（時間、方向、原因）；token 不會出現在 log 裡。
"""
import json
import os
import signal
import socket
import struct
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

E = os.environ.get
VPS_HEALTH_URL = E("VPS_HEALTH_URL", "http://PI_IP:8096/health")
HOME_HEALTH_URL = E("HOME_HEALTH_URL", "http://127.0.0.1:9997/v3/paths/get/irl")
CF_API = E("CF_API", "https://api.cloudflare.com/client/v4")
RECORD = E("RECORD", "srt.example.com")
VPS_IP = E("VPS_IP", "<VPS_PUBLIC_IP>")
HOME_IP = E("HOME_IP", "<HOME_WAN2_IP>")
TTL = int(E("TTL", "60"))
INTERVAL = float(E("INTERVAL", "10"))        # 檢查間隔（秒）
FAILS = int(E("FAILS", "3"))                 # VPS 連續失敗幾次才切到家裡
RECOVER = float(E("RECOVER", "600"))         # VPS 連續正常多久才切回（秒）
MIN_GAP = float(E("MIN_GAP", "300"))         # 兩次自動切換的最短間隔（秒）
BACK_OK = int(E("BACK_OK", "3"))             # 家裡壞掉時，VPS 連續正常幾次就提早切回
DNS_REFRESH = float(E("DNS_REFRESH", "60"))  # 多久重讀一次 DNS 記錄（秒）
HOLDOFF = float(E("HOLDOFF", "60"))          # 切換連續失敗 3 次後，等多久再試（秒）
RETRY_WAIT = [float(x) for x in E("RETRY_WAIT", "2,5").split(",")]
VPS_TIMEOUT = float(E("VPS_TIMEOUT", "4"))
HOME_TIMEOUT = float(E("HOME_TIMEOUT", "3"))
VPS_SRT_PORT = int(E("VPS_SRT_PORT", "8890"))
VPS_WEB_PORT = int(E("VPS_WEB_PORT", "443"))
# 從別的路看 VPS 還在不在：一個放在 VPS 上、經過 Cloudflare Tunnel 的網址，正常時回 200。沒有的話留空
VPS_ELSEWHERE_URL = E("VPS_ELSEWHERE_URL", "")
ALIVE_TIMEOUT = float(E("ALIVE_TIMEOUT", "3"))
SOFT_FAILS = int(E("SOFT_FAILS", "18"))      # 只有線路不通時，連續失敗幾次才切
CTL_WAIT = float(E("CTL_WAIT", "20"))        # force-* 指令等切換完成最多幾秒
TOKEN_FILE = E("TOKEN_FILE", "/run/secrets/cf-token")
ZONE_FILE = E("ZONE_FILE", "/run/secrets/zone-id")
STATE_DIR = E("STATE_DIR", "/state")
STATUS_FILE = E("STATUS_FILE", "/tmp/status.json")
MODE_FILE = os.path.join(STATE_DIR, "mode.json")
STATE_FILE = os.path.join(STATE_DIR, "state.json")

TW = timezone(timedelta(hours=8))
MODES = {"auto": "自動", "force-home": "強制指向家裡", "force-vps": "強制指向 VPS"}
WHERE = {"vps": "VPS（%s）" % VPS_IP, "home": "家裡 WAN2（%s）" % HOME_IP}


def ts(t=None):
    return datetime.fromtimestamp(time.time() if t is None else t, TW).strftime("%Y-%m-%d %H:%M:%S")


def hms(t):
    return datetime.fromtimestamp(t, TW).strftime("%H:%M:%S")


def dur(sec):
    sec = float(sec)
    return "%d 分鐘" % (sec // 60) if sec >= 60 and sec % 60 == 0 else "%g 秒" % sec


def log(msg):
    print("%s %s" % (ts(), msg), flush=True)


def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else default
    except (OSError, ValueError):
        return default


def write_json(path, obj):
    tmp = "%s.tmp%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False)
    os.replace(tmp, path)


def why(e):
    r = getattr(e, "reason", e)
    if isinstance(r, (socket.timeout, TimeoutError)):
        return "逾時"
    if isinstance(r, ConnectionRefusedError):
        return "連線被拒"
    if isinstance(r, socket.gaierror):
        return "DNS 解析失敗"
    return r.__class__.__name__


# ── Cloudflare API ──────────────────────────────────────────────────────────
class CFError(Exception):
    pass


class CFNetError(CFError):
    """連不到 Cloudflare API（DNS、逾時、連線錯誤），不是 Cloudflare 回了錯誤。"""


def cf(method, path, body=None):
    try:
        with open(TOKEN_FILE, encoding="utf-8") as fh:
            token = fh.read().strip()
    except OSError as e:
        raise CFError("讀不到 token 檔（%s）" % e.__class__.__name__)
    if not token:
        raise CFError("token 檔是空的")
    req = urllib.request.Request(CF_API + path, method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": "Bearer " + token, "Content-Type": "application/json",
                                          "User-Agent": "srt-failover/1"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            d = json.load(r)
    except urllib.error.HTTPError as e:
        try:
            d = json.load(e)
        except ValueError:
            raise CFError("Cloudflare 回 HTTP %d" % e.code)
    except (urllib.error.URLError, OSError) as e:
        raise CFNetError("連不到 Cloudflare API（%s）" % why(e))
    except ValueError as e:
        raise CFError("Cloudflare 的回應看不懂（%s）" % e.__class__.__name__)
    if not isinstance(d, dict) or not d.get("success"):
        errs = d.get("errors") if isinstance(d, dict) else None
        raise CFError("Cloudflare 回錯誤：%s" % ("；".join("%s %s" % (x.get("code"), x.get("message"))
                                                          for x in errs or []) or "沒有錯誤訊息"))
    return d.get("result")


def zone():
    try:
        with open(ZONE_FILE, encoding="utf-8") as fh:
            z = fh.read().strip()
    except OSError:
        z = ""
    if len(z) != 32:
        raise CFError("zone-id 檔不對，請用 set-token.py 重新設定")
    return z


def slim(r):
    r = r if isinstance(r, dict) else {}
    return {"id": r.get("id"), "content": r.get("content"), "ttl": r.get("ttl"), "proxied": r.get("proxied")}


def get_record():
    recs = cf("GET", "/zones/%s/dns_records?type=A&name=%s" % (zone(), RECORD))
    if not isinstance(recs, list) or len(recs) != 1:
        raise CFError("%s 的 A 記錄有 %s 筆，應該剛好 1 筆" % (RECORD, len(recs) if isinstance(recs, list) else "?"))
    return slim(recs[0])


def set_record(rid, ip):
    cf("PATCH", "/zones/%s/dns_records/%s" % (zone(), rid), {"content": ip, "ttl": TTL, "proxied": False})
    back = slim(cf("GET", "/zones/%s/dns_records/%s" % (zone(), rid)))
    if back["content"] != ip or back["ttl"] != TTL or back["proxied"] is not False:
        raise CFError("讀回不一致（%s、TTL %s、proxied %s）" % (back["content"], back["ttl"], back["proxied"]))
    return back


# ── 健康檢查 ────────────────────────────────────────────────────────────────
def http_get(url, timeout):
    req = urllib.request.Request(url, headers={"User-Agent": "srt-failover/1"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(65536), ""
    except urllib.error.HTTPError as e:
        return e.code, b"", "HTTP %d" % e.code
    except Exception as e:  # 逾時、連線被拒、DNS……
        return None, b"", why(e)


def check_vps():
    code, _, err = http_get(VPS_HEALTH_URL, VPS_TIMEOUT)
    return (True, "") if code == 200 else (False, err or "HTTP %s" % code)


def srt_answers():
    """VPS 的 SRT 埠有沒有回應。只做交握的第一步，對方不會留下任何東西。最多送三次，有一次回就算。"""
    hello = struct.pack(">IIIIIHHIIIIII16x", 0x80000000, 0, 0, 0, 4, 0, 2, 1, 1500, 8192, 1, 1, 0)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(ALIVE_TIMEOUT / 3)
            s.connect((VPS_IP, VPS_SRT_PORT))
            for _ in range(3):
                try:
                    s.send(hello)
                    if s.recv(2048)[:4] == hello[:4]:
                        return True
                except TimeoutError:
                    pass
    except OSError:     # 埠沒有開，或沒有網路
        pass
    return False


def vps_connects():
    """從家裡直接連不連得到 VPS 的網頁埠。"""
    try:
        socket.create_connection((VPS_IP, VPS_WEB_PORT), ALIVE_TIMEOUT).close()
        return True
    except OSError:
        return False


def seen_elsewhere():
    """不走家裡到 VPS 這一段，看不看得到 VPS。"""
    return bool(VPS_ELSEWHERE_URL) and http_get(VPS_ELSEWHERE_URL, ALIVE_TIMEOUT)[0] == 200


def vps_alive():
    """檢查網址失敗時才問。VPS 還活著的話，回傳怎麼知道的；看不出來就是空字串。"""
    with ThreadPoolExecutor(3) as pool:
        srt, direct, elsewhere = [pool.submit(f) for f in (srt_answers, vps_connects, seen_elsewhere)]
        if srt.result():
            return "它的 SRT 埠有回應，影像的路是通的"
        if elsewhere.result() and not direct.result():
            return "從 Cloudflare 連得到它，只有家裡到 VPS 的線路不通"
    return ""


def check_home():
    code, body, err = http_get(HOME_HEALTH_URL, HOME_TIMEOUT)
    if code != 200:
        return False, "MediaMTX API " + (err or "HTTP %s" % code)
    try:
        ok = json.loads(body).get("name") == "irl"
    except (ValueError, AttributeError):
        ok = False
    return (True, "") if ok else (False, "MediaMTX API 回應內容不對")


def read_mode():
    try:
        mt = os.stat(MODE_FILE).st_mtime_ns
    except OSError:
        return "auto", None
    m = read_json(MODE_FILE, {}).get("mode")
    return (m if m in MODES else "auto"), mt


# ── 控制邏輯 ────────────────────────────────────────────────────────────────
class Controller:
    def __init__(self):
        self.mode, self.mode_mtime = read_mode()
        st = read_json(STATE_FILE, {})
        self.last_switch = st.get("last_switch")   # 上次切換的時間（epoch），存在狀態檔，重啟後仍然算數
        self.last_dir = st.get("last_dir")
        self.target = None          # "vps" / "home" / "other"；None = 還沒讀到 DNS
        self.rec = None
        self.dns_at = None          # 上次讀 DNS 的時間（monotonic）
        self.dns_err = None
        self.vps_ok = None
        self.vps_fail = 0           # VPS 連續失敗次數
        self.vps_dead = 0           # 其中看不出 VPS 還活著的，連續幾次
        self.vps_sign = ""          # VPS 還活著的話，怎麼知道的
        self.vps_good = 0           # VPS 連續正常次數
        self.vps_good_since = None  # 這一段連續正常從什麼時候開始（monotonic）
        self.vps_err = ""
        self.home_ok = None
        self.home_err = ""
        self.notes = {}             # 目前成立的狀況（只在剛成立時記一行 log）
        self.failing = None         # 切換一直失敗中時，記著要切去哪裡
        self.retry_at = 0.0
        self.net_down = False       # 最近一次呼叫 Cloudflare API 是連線錯誤：家裡或 Pi 可能斷網

    def where(self):
        if self.target in WHERE:
            s = WHERE[self.target]
        else:
            s = "其他位址（%s）" % (self.rec or {}).get("content")
        extra = []
        if self.rec and self.rec.get("ttl") != TTL:
            extra.append("TTL %s" % ("自動" if self.rec.get("ttl") == 1 else self.rec.get("ttl")))
        if self.rec and self.rec.get("proxied"):
            extra.append("經過 Cloudflare 代理")
        return s + ("（%s）" % "、".join(extra) if extra else "")

    def refresh_dns(self):
        self.dns_at = time.monotonic()
        try:
            rec = get_record()
        except CFError as e:
            self.dns_err = str(e)
            if isinstance(e, CFNetError):
                self.net_down = True
            return
        self.dns_err = None
        self.net_down = False
        prev = self.target
        self.rec = rec
        self.target = "vps" if rec["content"] == VPS_IP else "home" if rec["content"] == HOME_IP else "other"
        if prev is None:
            log("啟動：模式「%s」；srt 目前指向 %s，從這個狀態接著運作（啟動時不改 DNS）" % (MODES[self.mode], self.where()))
        elif self.target != prev:
            log("偵測到 srt 被改成 %s（不是這支程式改的），從這個狀態接著運作" % self.where())

    def decide(self, active):
        """回傳 (要切去哪裡, 原因)；不用切時回傳 (None, "")。暫時不能切的原因放進 active。"""
        if self.target not in ("vps", "home"):
            if self.target == "other":
                active["other"] = "srt 指向 %s，不是 VPS 也不是家裡，自動切換暫停（改回其中一個位址就會恢復）" % self.where()
            return None, ""
        wall = time.time()
        gap_left = 0.0 if self.last_switch is None else max(0.0, MIN_GAP - (wall - self.last_switch))
        if self.mode == "force-vps":
            return "vps", "管理指令 force-vps"
        if self.mode == "force-home":
            if self.home_ok:
                return "home", "管理指令 force-home"
            if self.target != "home":
                active["force_home_blocked"] = "強制模式 force-home，但家裡的 MediaMTX 不正常（%s），不切到家裡" % self.home_err
            return None, ""
        if self.target == "vps":
            if self.vps_fail < FAILS:
                return None, ""
            if self.vps_dead < FAILS and self.vps_fail < SOFT_FAILS:
                if self.vps_sign:
                    active["line"] = "VPS 連續 %d 次檢查失敗（%s），但是%s。先不切換，連續失敗 %d 次才切" % (
                        self.vps_fail, self.vps_err, self.vps_sign, SOFT_FAILS)
                elif "line" in self.notes:
                    active["line"] = self.notes["line"]
                return None, ""
            if not self.home_ok:
                active["home_bad"] = ("VPS 連續 %d 次檢查失敗（%s），但家裡的 MediaMTX 也不正常（%s），不切到家裡"
                                      % (self.vps_fail, self.vps_err, self.home_err))
                return None, ""
            if gap_left > 0:
                active["gap_home"] = ("VPS 連續 %d 次檢查失敗，但距離上次切換不到 %s，%s 之後才會切到家裡"
                                      % (self.vps_fail, dur(MIN_GAP), hms(wall + gap_left)))
                return None, ""
            return "home", "VPS 連續 %d 次檢查失敗（最後一次：%s%s），家裡正常" % (
                self.vps_fail, self.vps_err, "；" + self.vps_sign if self.vps_sign else "")
        # 目前指向家裡
        if not self.home_ok and self.vps_good >= BACK_OK:
            if gap_left > 0:
                active["gap_back_bad"] = ("家裡的 MediaMTX 不正常、VPS 已經恢復，但距離上次切換不到 %s，%s 之後才會切回 VPS"
                                          % (dur(MIN_GAP), hms(wall + gap_left)))
                return None, ""
            return "vps", ("家裡的 MediaMTX 不正常（%s），而 VPS 已經恢復（連續 %d 次檢查正常），不等 %s"
                           % (self.home_err, self.vps_good, dur(RECOVER)))
        if self.vps_good_since is None:
            return None, ""
        good_for = time.monotonic() - self.vps_good_since
        if good_for < RECOVER:
            active["recovering"] = "VPS 恢復正常，持續正常到 %s 就會切回 VPS" % hms(wall + RECOVER - good_for)
            return None, ""
        if gap_left > 0:
            active["gap_back"] = ("VPS 已經連續正常 %s，但距離上次切換不到 %s，%s 之後才會切回 VPS"
                                  % (dur(RECOVER), dur(MIN_GAP), hms(wall + gap_left)))
            return None, ""
        return "vps", "VPS 已經連續正常 %s" % dur(RECOVER)

    def switch(self, want, reason):
        ip = VPS_IP if want == "vps" else HOME_IP
        arrow = "切到家裡 WAN2（%s）" % HOME_IP if want == "home" else "切回 VPS（%s）" % VPS_IP
        err = ""
        for i in range(1, 4):
            try:
                back = set_record(self.rec["id"], ip)
            except CFNetError as e:
                if want != "home":
                    err = str(e)
                    if i < 3:
                        time.sleep(RETRY_WAIT[min(i - 1, len(RETRY_WAIT) - 1)])
                    continue
                # 要切到家裡卻連不到 Cloudflare：多半是家裡或 Pi 自己斷網，VPS 的失敗不算數。
                self.net_down = True
                self.vps_fail = self.vps_dead = 0
                if self.failing != want:
                    log("不切到家裡：%s，可能是家裡或 Pi 自己斷網，VPS 的檢查失敗先不算數；"
                        "網路恢復後要再連續失敗 %d 次才會切" % (e, FAILS))
                self.failing = want
                self.retry_at = time.monotonic() + HOLDOFF
                self.dns_at = None
                return False
            except CFError as e:
                err = str(e)
                if i < 3:
                    time.sleep(RETRY_WAIT[min(i - 1, len(RETRY_WAIT) - 1)])
                continue
            self.rec, self.target = back, want
            self.last_switch, self.last_dir = time.time(), want
            try:
                write_json(STATE_FILE, {"last_switch": self.last_switch, "last_dir": want, "at": ts(self.last_switch)})
            except OSError as e:
                log("注意：寫不進狀態檔（%s），重啟後會忘記上次切換的時間" % e.__class__.__name__)
            log("%s：%s（%s已用 API 讀回確認：%s、TTL %d、DNS only）"
                % (arrow, reason, "第 %d 次嘗試才成功，" % i if i > 1 else "", ip, TTL))
            self.failing, self.retry_at = None, 0.0
            return True
        if self.failing != want:
            log("錯誤：要%s（%s），但試了 3 次都失敗：%s。%s後再試，成功前不再重複記錄" % (arrow, reason, err, dur(HOLDOFF)))
        self.failing = want
        self.retry_at = time.monotonic() + HOLDOFF
        self.dns_at = None  # 下一輪重讀 DNS 記錄（可能被改過或重建過）
        return False

    def cycle(self):
        if self.target is None or self.dns_at is None or time.monotonic() - self.dns_at >= DNS_REFRESH:
            self.refresh_dns()
        v_ok, v_err = check_vps()
        h_ok, h_err = check_home()
        if v_ok:
            self.vps_fail = self.vps_dead = 0
            self.vps_good += 1
            if self.vps_good_since is None:
                self.vps_good_since = time.monotonic()
        else:
            self.vps_sign = "" if self.net_down else vps_alive()     # 家裡自己斷網時不用問，問了只會一直等 DNS
            self.vps_fail += 1
            self.vps_dead = 0 if self.vps_sign else self.vps_dead + 1
            self.vps_good = 0
            self.vps_good_since = None
            self.vps_err = v_err
        held = False
        if not v_ok and self.net_down:
            self.vps_fail = self.vps_dead = 0   # 家裡連不到 Cloudflare：這次失敗不算數
            held = True
        self.vps_ok = v_ok
        self.home_ok, self.home_err = h_ok, h_err

        active = {}
        if held:
            active["net_down"] = ("家裡連不到 Cloudflare API（可能是家裡或 Pi 自己斷網），VPS 的檢查失敗先不算數，"
                                  "網路恢復後重新計算")
        if self.dns_err:
            active["dns_err"] = "%s讀不到 DNS 記錄：%s（讀到之前不會切換）" % (
                "啟動：模式「%s」；" % MODES[self.mode] if self.target is None else "", self.dns_err)
        want, reason = self.decide(active)
        if want is None or want == self.target:
            self.failing = None
        elif time.monotonic() >= self.retry_at:
            self.switch(want, reason)
        for k, msg in active.items():
            if k not in self.notes:
                log(msg)
        self.notes = active
        self.write_status()

    def write_status(self):
        wall = time.time()
        st = {
            "updated": wall, "updated_text": ts(wall), "mode": self.mode, "target": self.target,
            "record": None if not self.rec else {k: self.rec.get(k) for k in ("content", "ttl", "proxied")},
            "dns_error": self.dns_err,
            "vps_ok": self.vps_ok, "vps_fail_streak": self.vps_fail, "vps_good_streak": self.vps_good,
            "vps_good_for": None if self.vps_good_since is None else int(time.monotonic() - self.vps_good_since),
            "vps_error": "" if self.vps_ok else self.vps_err, "vps_sign": "" if self.vps_ok else self.vps_sign,
            "home_ok": self.home_ok, "home_error": "" if self.home_ok else self.home_err,
            "last_switch": self.last_switch, "last_dir": self.last_dir,
            "next_auto_switch": None if self.last_switch is None else self.last_switch + MIN_GAP,
            "switch_failing": self.failing, "notes": list(self.notes.values()),
        }
        try:
            write_json(STATUS_FILE, st)
        except OSError:
            pass


def run():
    c = Controller()
    errors_seen = set()
    next_tick = time.monotonic()
    while True:
        mode, mt = read_mode()
        if mt != c.mode_mtime:
            c.mode_mtime = mt
            if mode != c.mode:
                log("模式改成「%s」（原本是「%s」）" % (MODES[mode], MODES[c.mode]))
                c.mode, c.failing, c.retry_at = mode, None, 0.0
            next_tick = time.monotonic()  # 馬上跑一輪
        if time.monotonic() >= next_tick:
            try:
                c.cycle()
            except Exception as e:  # 程式本身的錯誤：同一種只記一次，繼續跑
                key = "%s: %s" % (e.__class__.__name__, e)
                if key not in errors_seen:
                    errors_seen.add(key)
                    log("內部錯誤（同一種只記一次）：%s" % key)
            next_tick += INTERVAL
            if next_tick <= time.monotonic():
                next_tick = time.monotonic() + INTERVAL
        time.sleep(max(0.05, min(1.0, next_tick - time.monotonic())))


def on_term(signum, frame):
    log("收到停止訊號，程式結束（DNS 維持現狀）")
    sys.exit(0)


# ── 管理指令 ────────────────────────────────────────────────────────────────
def cmd_status():
    st = read_json(STATUS_FILE, None)
    if not st:
        print("還沒有狀態：控制程式可能剛啟動（等 10 秒再試），或沒有在跑（docker ps 看看 srt-failover）。")
        return 1
    rec = st.get("record") or {}
    tgt = st.get("target")
    where = WHERE.get(tgt) or ("其他位址（%s）" % rec.get("content") if rec else "還不知道")
    line = "srt 目前指向：" + where
    if rec:
        line += "，TTL %s，%s" % ("自動" if rec.get("ttl") == 1 else rec.get("ttl"),
                                 "經過 Cloudflare 代理（應該要是 DNS only）" if rec.get("proxied") else "DNS only")
    out = ["模式：" + MODES.get(st.get("mode"), str(st.get("mode"))), line]
    if st.get("dns_error"):
        out.append("  讀 DNS 失敗：" + st["dns_error"])
    if st.get("vps_ok"):
        g = st.get("vps_good_for") or 0
        out.append("VPS：正常（已經連續正常 %d 分 %d 秒）" % (g // 60, g % 60))
    elif st.get("vps_ok") is False:
        out.append("VPS：不正常（連續 %d 次檢查失敗，最後一次：%s）" % (st.get("vps_fail_streak", 0), st.get("vps_error"))
                   + ("\n  但是" + st["vps_sign"] if st.get("vps_sign") else ""))
    else:
        out.append("VPS：還沒檢查")
    out.append("家裡的 MediaMTX：" + ("正常" if st.get("home_ok") else "不正常（%s）" % st.get("home_error")
                                       if st.get("home_ok") is False else "還沒檢查"))
    last = st.get("last_switch")
    out.append("上次切換：" + ("%s（%s）" % (ts(last), "切到家裡" if st.get("last_dir") == "home" else "切回 VPS")
                              if last else "沒有紀錄"))
    nxt = st.get("next_auto_switch")
    if nxt and nxt > time.time():
        out.append("下次最快可以自動切換：" + ts(nxt))
    if st.get("switch_failing"):
        out.append("注意：切換一直失敗中，詳見 docker logs srt-failover")
    for n in st.get("notes") or []:
        out.append("目前狀況：" + n)
    age = time.time() - (st.get("updated") or 0)
    out.append("狀態更新時間：%s%s" % (st.get("updated_text"), "（超過 30 秒沒更新，控制程式可能沒有在跑）" if age > 30 else ""))
    print("\n".join(out))
    return 0


def cmd_mode(mode):
    write_json(MODE_FILE, {"mode": mode, "at": ts()})
    print("已設定模式：%s。控制程式會在 1 秒內套用。" % MODES[mode])
    if mode == "auto":
        print("自動模式會依規則，從目前的 DNS 狀態接著運作。")
        return 0
    if mode == "force-home":
        print("提醒：家裡的 MediaMTX 不正常時，仍然不會切到家裡。")
    want = "home" if mode == "force-home" else "vps"
    deadline = time.time() + CTL_WAIT
    st = {}
    while time.time() < deadline:
        time.sleep(1)
        st = read_json(STATUS_FILE, {})
        if st.get("mode") == mode and st.get("target") == want:
            print("完成：srt 現在指向 %s。" % WHERE[want])
            return 0
    print("%s內還沒看到切換完成。" % dur(CTL_WAIT))
    for n in st.get("notes") or []:
        print("目前狀況：" + n)
    print("詳細請看 srtctl status 或 docker logs srt-failover。")
    return 1


def main(argv):
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "run":
        signal.signal(signal.SIGTERM, on_term)
        try:
            run()
        except KeyboardInterrupt:
            return 0
    if cmd == "status":
        return cmd_status()
    if cmd in MODES:
        return cmd_mode(cmd)
    print("用法：failover.py run | status | force-home | force-vps | auto")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
