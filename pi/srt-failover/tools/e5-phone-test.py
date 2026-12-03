#!/usr/bin/env python3
"""e5-phone-test — IRL 方案 B 第 4 階段 E5（手機實測自動切換）的記錄工具

在 Pi 上用 admin 執行（要能用 docker 和 ssh vps）。只用 Python 標準函式庫。
畫面和檔案裡不會出現手機的 IP、家裡兩條線的對外 IP，也沒有任何秘密：IP 一律換成標籤
（VPS、家WAN2、OBS電腦、外部……）。

測試順序：
  e5-phone-test.py check     第 1 步的事前檢查：自動模式、指向 VPS、Moblin 正推到 VPS、OBS 正從 VPS 讀、
                             推流端不是家裡的 IP（手機的 WireGuard 沒開全通道）、Pi 的 irl 沒有流、DoH 回 VPS
  e5-phone-test.py watch     開始記錄（放背景跑，最多 E5_MAX_MIN 分鐘，預設 90）：每秒看 Pi 的 irl，
                             每 2 秒看 VPS 的 irl 和切換器，每 5 秒看 DoH；Pi 有流時每 5 秒記一次 SRT 數據
  e5-phone-test.py t0        T0：停掉 VPS 的 MediaMTX（watch 沒在跑、或事前檢查沒過，就不做）
  e5-phone-test.py t3        T3：啟動 VPS 的 MediaMTX
  e5-phone-test.py status    目前狀態和最近的事件
  e5-phone-test.py summary   整理 T0–T5、各段耗時、SRT 數據、給 PC 端對照 OBS log 的時間點，寫成 summary.md
  e5-phone-test.py stop      結束 watch
  e5-phone-test.py restore   緊急復原：VPS 的 MediaMTX 沒在跑就啟動，切換器回自動模式

紀錄放在 E5_BASE（預設 /home/admin/irl-e5）/<開始時間>/，目錄 700：events.log、summary.md。
測試用：E5_DRY_RUN=1 時 t0、t3、restore 只印出要執行的指令，事前檢查沒過也繼續。
"""
import ipaddress
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

TW = timezone(timedelta(hours=8))
BASE = os.environ.get("E5_BASE", "/home/admin/irl-e5")
PI_API = "http://127.0.0.1:9997"


def _env_file(path):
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


# IP 和網段從 srt-failover 的 .env 讀（環境變數優先）：VPS_PUBLIC_IP、HOME_WAN2_IP、PI_IP、OBS_PC_IP、LAN_CIDR、WG_CIDR
_CONF = _env_file(os.environ.get("IRL_ENV_FILE", "/opt/stacks/srt-failover/.env"))


def cfg(name, default=""):
    return os.environ.get(name) or _CONF.get(name) or default


def _net(name):
    try:
        return ipaddress.ip_network(cfg(name), strict=False) if cfg(name) else None
    except ValueError:
        return None


def _in(ip, net):
    """ip 在 net 這個網段裡嗎；net 沒設定、或 ip 不是合法位址都回 False。"""
    try:
        return bool(net) and ipaddress.ip_address(ip) in net
    except ValueError:
        return False


HUB = "http://%s:8096" % cfg("PI_IP", "PI_IP")         # overlay → hub（mTLS）→ VPS 的 MediaMTX API；只放行 /v3/paths/get/irl 和 /health
DOH = "https://cloudflare-dns.com/dns-query?name=srt.%s&type=A" % cfg("DOMAIN", "example.com")
OBS_IP = cfg("OBS_PC_IP")
VPS_DIR = "/opt/stacks/mediamtx"
DRY = os.environ.get("E5_DRY_RUN") == "1"
MAX_MIN = float(os.environ.get("E5_MAX_MIN", "90"))
LOCK = threading.Lock()


VPS_IP = cfg("VPS_PUBLIC_IP")
HOME_IP = cfg("HOME_WAN2_IP")                  # 家裡 WAN2：只用來比對，不印出
V4 = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])")
WG_NET = _net("WG_CIDR")
V6_CONN = re.compile(r"\[conn \[[0-9A-Fa-f:.]+\](:\d+)\]")


def label(ip):
    if VPS_IP and ip == VPS_IP:
        return "VPS"
    if HOME_IP and ip == HOME_IP:
        return "家WAN2"
    if OBS_IP and ip == OBS_IP:
        return "OBS電腦"
    if _in(ip, WG_NET):
        return "WireGuard(%s)" % ip
    if ip.startswith(("192.168.", "127.", "10.")) or re.match(r"172\.(1[6-9]|2\d|3[01])\.", ip):
        return ip
    return "外部"


def mask(text):
    text = V6_CONN.sub(lambda m: "[conn 外部IPv6%s]" % m.group(1), text)
    return V4.sub(lambda m: label(m.group(1)), text)


def now():
    return datetime.now(TW)


def ts(dt=None):
    return (dt or now()).astimezone(TW).strftime("%Y-%m-%d %H:%M:%S")


def hms(dt):
    return dt.astimezone(TW).strftime("%H:%M:%S") if dt else "沒記錄到"


def put(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)


def die(msg):
    print(msg, file=sys.stderr)
    sys.exit(1)


def get_json(url, timeout, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception as e:                      # 逾時、連線被拒、DNS……
        return type(e).__name__, None


def pi_irl():
    code, d = get_json(PI_API + "/v3/paths/get/irl", 2)
    if code == 200 and isinstance(d, dict):
        return ("有流" if d.get("ready") else "沒有流"), len(d.get("readers") or [])
    if code == 404:
        return "沒有流", 0
    return "API 無回應(%s)" % code, None


def vps_irl():
    code, d = get_json(HUB + "/v3/paths/get/irl", 4)
    if code == 200 and isinstance(d, dict):
        return ("有流" if d.get("ready") else "沒有流"), len(d.get("readers") or [])
    return "MediaMTX 連不到(%s)" % code, None


def failover():
    try:
        r = subprocess.run(["docker", "exec", "srt-failover", "cat", "/tmp/status.json"],
                           capture_output=True, text=True, timeout=8)
        return json.loads(r.stdout)
    except Exception:
        return None


def doh():
    code, d = get_json(DOH, 5, {"accept": "application/dns-json"})
    if code != 200 or not isinstance(d, dict):
        return "查不到(%s)" % code
    ips = [a.get("data") for a in d.get("Answer") or [] if a.get("type") == 1]
    return "+".join(label(i) for i in ips) if ips else "沒有 A 紀錄"


STAT_KEYS = ("mbpsReceiveRate", "msRTT", "packetsReceivedLoss", "packetsReceivedDrop",
             "packetsReceivedRetrans", "packetsReceived", "mbpsLinkCapacity")


def srt_publisher():
    code, d = get_json(PI_API + "/v3/srtconns/list", 3)
    if code != 200 or not isinstance(d, dict):
        return None
    for it in d.get("items") or []:
        if it.get("state") == "publish" and it.get("path") == "irl":
            return it
    return None


def ssh(cmd, timeout=120):
    try:
        r = subprocess.run(["ssh", "vps", cmd], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, "ssh 逾時"
    out = "\n".join(l for l in (r.stdout + r.stderr).splitlines() if "setlocale" not in l)
    return r.returncode, out


def current():
    try:
        rd = open(os.path.join(BASE, "current"), encoding="utf-8").read().strip()
    except OSError:
        return None
    return rd if os.path.isdir(rd) else None


def watch_pid(rd):
    try:
        pid = int(open(os.path.join(rd, "watch.pid")).read())
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError):
        return None


def need_watch():
    rd = current()
    if not rd or not watch_pid(rd):
        die("watch 沒在跑：先在背景執行 e5-phone-test.py watch")
    return rd


def event(rd, tag, msg, echo=True):
    line = "%s %-6s %s\n" % (ts(), tag, msg)
    with LOCK:
        fd = os.open(os.path.join(rd, "events.log"), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, line.encode("utf-8"))
        finally:
            os.close(fd)
    if echo:
        sys.stdout.write(line)
        sys.stdout.flush()


# ---------------------------------------------------------------- check

def vps_publisher_is_home():
    """VPS 上最近一次推流和 OBS 讀取的來源 IP 是否相同（只回 True/False/None，不回 IP）。
    相同 = 手機的流是從家裡出去的，多半是 WireGuard 開了全通道。"""
    rc, out = ssh("docker logs --since 6h mediamtx 2>&1 | grep -E \"is (publishing to|reading from) path 'irl'\" | tail -n 40", 60)
    pub = read = None
    for l in out.splitlines():
        m = re.search(r"\[conn \[?([0-9A-Fa-f:.]+?)\]?:\d+\] is (publishing|reading)", l)
        if m:
            if m.group(2) == "publishing":
                pub = m.group(1)
            else:
                read = m.group(1)
    if not pub or not read:
        return None
    return pub == read


def precheck(with_wg=True):
    lines, ok = [], [True]

    def item(cond, text, required=True):
        if required and not cond:
            ok[0] = False
        lines.append(("✓ " if cond else ("✗ " if required else "？ ")) + text)

    d = failover()
    if d is None:
        item(False, "讀不到切換器狀態（srt-failover 有在跑嗎？）")
    else:
        item(d.get("mode") == "auto", "切換器是自動模式（現在：%s）" % d.get("mode"))
        item(d.get("target") == "vps", "切換器指向 VPS（現在：%s）" % d.get("target"))
        item(bool(d.get("vps_ok")), "切換器看 VPS 正常")
        item(bool(d.get("home_ok")), "切換器看家裡的 MediaMTX 正常（不正常就不會切過去）")
    v, vr = vps_irl()
    item(v == "有流", "VPS 的 irl 有流，也就是 Moblin 正推到 VPS（現在：%s）" % v)
    item((vr or 0) >= 1, "VPS 的 irl 有讀取端，也就是 OBS 正從 VPS 讀（現在：%s）" % vr)
    if with_wg:
        same = vps_publisher_is_home()
        if same is None:
            item(False, "看不出推流端是不是家裡的 IP（VPS 最近 6 小時的紀錄裡沒有推流或沒有 OBS 讀取）", required=False)
        else:
            item(not same, "推流端不是家裡的 IP（%s）" % ("手機的流是從家裡的網路出去的：可能連著家裡的 Wi-Fi，或 WireGuard 開了全通道。請改用 5G、關掉 WireGuard 再測" if same else "手機直接從 5G 推到 VPS"))
    p, _ = pi_irl()
    item(p == "沒有流", "Pi 的 irl 沒有流（現在：%s）" % p)
    a = doh()
    item(a == "VPS", "DoH（Cloudflare）回答 VPS（現在：%s）" % a)
    return ok[0], lines


def cmd_check():
    ok, lines = precheck()
    print("\n".join(lines))
    print("→ 可以開始 T0" if ok else "→ 還不能開始 T0")
    return 0 if ok else 1


# ---------------------------------------------------------------- watch

def cmd_watch():
    os.makedirs(BASE, mode=0o700, exist_ok=True)
    os.chmod(BASE, 0o700)
    old = current()
    if old and watch_pid(old):
        die("已經有 watch 在跑（%s）。要重來先執行 stop。" % old)
    rd = os.path.join(BASE, now().strftime("%Y%m%d-%H%M%S"))
    os.makedirs(rd, mode=0o700)
    put(os.path.join(rd, "start_utc"), datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") + "\n")
    put(os.path.join(rd, "watch.pid"), str(os.getpid()))
    tmp = os.path.join(BASE, ".current.tmp")
    with open(tmp, "w") as f:
        f.write(rd + "\n")
    os.replace(tmp, os.path.join(BASE, "current"))

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *a: stop.set())
    signal.signal(signal.SIGINT, lambda *a: stop.set())
    prev = {}

    def seen(key, val, tag, fmt_):
        old = prev.get(key)
        if old != val:
            prev[key] = val
            event(rd, tag, fmt_.format(old="(開始)" if old is None else old, new=val))

    def poll_pi():
        st, readers = pi_irl()
        seen("pi", st, "PI", "Pi irl：{old} → {new}")
        if readers is not None:
            seen("pi_r", readers, "PI", "Pi irl 讀取端：{old} → {new}")

    def poll_vps():
        st, readers = vps_irl()
        seen("vps", st, "VPS", "VPS irl：{old} → {new}")
        if readers is not None:
            seen("vps_r", readers, "VPS", "VPS irl 讀取端：{old} → {new}")

    def poll_switch():
        d = failover()
        if d is None:
            seen("sw", "讀不到", "SWITCH", "切換器狀態：{old} → {new}")
            return
        seen("sw", "讀得到", "SWITCH", "切換器狀態：{old} → {new}")
        seen("sw_mode", d.get("mode"), "SWITCH", "切換器模式：{old} → {new}")
        seen("sw_target", d.get("target"), "SWITCH", "切換器指向：{old} → {new}")
        seen("sw_vps", "正常" if d.get("vps_ok") else "失敗", "SWITCH", "切換器看 VPS：{old} → {new}")
        seen("sw_home", "正常" if d.get("home_ok") else "不正常", "SWITCH", "切換器看家裡：{old} → {new}")
        seen("sw_err", "有" if (d.get("dns_error") or d.get("switch_failing")) else "沒有", "SWITCH", "切換器 DNS 錯誤：{old} → {new}")

    def poll_doh():
        seen("doh", doh(), "DOH", "DoH（Cloudflare）回答：{old} → {new}")

    warned = [False]

    def poll_stats():
        if prev.get("pi") != "有流":
            return
        it = srt_publisher()
        if it is None:
            return
        vals = {k: it.get(k) for k in STAT_KEYS}
        if all(v is None for v in vals.values()):
            if not warned[0]:
                warned[0] = True
                event(rd, "STATS", "欄位對不上，API 有的欄位：%s" % ",".join(sorted(it.keys())))
            return
        event(rd, "STATS", " ".join("%s=%s" % (k, ("%.2f" % v) if isinstance(v, float) else v) for k, v in vals.items()))

    def loop(interval, fn):
        while not stop.is_set():
            t = time.time()
            try:
                fn()
            except Exception as e:
                event(rd, "ERR", "%s：%s" % (fn.__name__, type(e).__name__))
            stop.wait(max(0.05, interval - (time.time() - t)))

    event(rd, "START", "開始記錄，最多 %d 分鐘；紀錄在 %s" % (MAX_MIN, rd))
    threads = [threading.Thread(target=loop, args=a, daemon=True)
               for a in ((1, poll_pi), (2, poll_vps), (2, poll_switch), (5, poll_doh), (5, poll_stats))]
    for t in threads:
        t.start()
    end = time.time() + MAX_MIN * 60
    stopf = os.path.join(rd, "stop")
    while not stop.is_set():
        if os.path.exists(stopf) or time.time() > end:
            stop.set()
            break
        stop.wait(1)
    for t in threads:
        t.join(timeout=8)
    event(rd, "END", "結束記錄")
    try:
        os.remove(os.path.join(rd, "watch.pid"))
    except OSError:
        pass
    return 0


def cmd_stop():
    rd = current()
    if not rd or not watch_pid(rd):
        print("watch 沒在跑。")
        return 0
    put(os.path.join(rd, "stop"), "")
    for _ in range(20):
        if not watch_pid(rd):
            print("watch 已結束。")
            return 0
        time.sleep(0.5)
    print("watch 還沒結束（pid %s）。" % watch_pid(rd))
    return 1


# ---------------------------------------------------------------- t0 / t3 / restore

def cmd_t0():
    rd = need_watch()
    ok, lines = precheck()
    print("\n".join(lines))
    if not ok and not DRY:
        die("事前檢查沒過，沒有停 VPS。")
    cmd = "cd %s && docker compose stop 2>&1 | tail -n 2" % VPS_DIR
    if DRY:
        print("[DRY_RUN] 會執行：ssh vps '%s'" % cmd)
        event(rd, "T0", "（DRY_RUN 測試，沒有真的停）")
        return 0
    event(rd, "T0-", "送出停止 VPS MediaMTX 的指令")
    rc, out = ssh(cmd)
    event(rd, "T0", "VPS 的 MediaMTX 已停止（rc=%d：%s）" % (rc, mask(out.strip().replace("\n", " / "))[:120]))
    return rc


def vps_running():
    rc, out = ssh("docker inspect -f '{{.State.Running}}' mediamtx", 60)
    return out.strip().splitlines()[-1:] == ["true"]


def cmd_t3():
    rd = need_watch()
    if vps_running() and not DRY:
        die("VPS 的 MediaMTX 已經在跑，不用 T3。")
    cmd = "cd %s && docker compose start 2>&1 | tail -n 2" % VPS_DIR
    if DRY:
        print("[DRY_RUN] 會執行：ssh vps '%s'" % cmd)
        event(rd, "T3", "（DRY_RUN 測試，沒有真的啟動）")
        return 0
    event(rd, "T3-", "送出啟動 VPS MediaMTX 的指令")
    rc, out = ssh(cmd)
    event(rd, "T3", "VPS 的 MediaMTX 已啟動（rc=%d：%s）" % (rc, mask(out.strip().replace("\n", " / "))[:120]))
    return rc


def cmd_restore():
    steps = []
    if not vps_running():
        steps.append(("ssh vps", "cd %s && docker compose start 2>&1 | tail -n 2" % VPS_DIR))
    d = failover()
    if d is None or d.get("mode") != "auto":
        steps.append(("pi", "docker exec srt-failover python3 -I -B /app/failover.py auto"))
    if not steps:
        print("不用復原：VPS 的 MediaMTX 在跑，切換器是自動模式。")
    for where, cmd in steps:
        if DRY:
            print("[DRY_RUN] 會執行（%s）：%s" % (where, cmd))
            continue
        if where == "ssh vps":
            rc, out = ssh(cmd)
        else:
            r = subprocess.run(cmd.split(), capture_output=True, text=True, timeout=30)
            rc, out = r.returncode, r.stdout + r.stderr
        print("%s：rc=%d %s" % (cmd.split(" && ")[-1][:60], rc, mask(out.strip())[:300]))
        rd = current()
        if rd:
            event(rd, "FIX", "復原：%s（rc=%d）" % (cmd[:80], rc), echo=False)
    return 0


# ---------------------------------------------------------------- status / summary

def cmd_status():
    rd = current()
    print("紀錄：%s（watch %s）" % (rd or "還沒有", "在跑" if rd and watch_pid(rd) else "沒在跑"))
    d = failover() or {}
    print("切換器：模式 %s，指向 %s，看 VPS %s，看家裡 %s" % (
        d.get("mode"), d.get("target"), "正常" if d.get("vps_ok") else "失敗", "正常" if d.get("home_ok") else "不正常"))
    print("Pi irl：%s，讀取端 %s ｜ VPS irl：%s，讀取端 %s ｜ DoH：%s" % (pi_irl() + vps_irl() + (doh(),)))
    if rd and os.path.exists(os.path.join(rd, "events.log")):
        lines = open(os.path.join(rd, "events.log"), encoding="utf-8").read().splitlines()
        stats = [l for l in lines if " STATS " in l]
        other = [l for l in lines if " STATS " not in l]
        print("--- 最近的事件 ---")
        print("\n".join(other[-15:]))
        if stats:
            print("--- 最新一筆 SRT 數據（共 %d 筆）---\n%s" % (len(stats), stats[-1]))
    return 0


def read_events(rd):
    evs = []
    for l in open(os.path.join(rd, "events.log"), encoding="utf-8"):
        m = re.match(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) (\S+)\s+(.*)", l.rstrip("\n"))
        if m:
            t = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=TW)
            evs.append((t, m.group(2), m.group(3)))
    return evs


def find(items, a, b, pred):
    """第一個時間在 [a, b] 之間、而且符合 pred 的項目（a、b 是 None 就不限）。"""
    for it in items:
        if (a is None or it[0] >= a) and (b is None or it[0] <= b) and pred(it):
            return it
    return None


def mtx_lines(raw):
    """docker logs --timestamps 的輸出 → [(台灣時間, 已遮的訊息)]。
    只留 irl 的事件、這些連線的關閉、啟動和關閉；OBS 每 2 秒試讀一次的雜訊不留。"""
    conns, out = set(), []
    for l in raw.splitlines():
        parts = l.split(" ", 1)
        if len(parts) < 2 or not parts[0][:4].isdigit():
            continue
        try:
            t = datetime.strptime(parts[0][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).astimezone(TW)
        except ValueError:
            continue
        msg = re.sub(r"^\d{4}/\d\d/\d\d \d\d:\d\d:\d\d ", "", parts[1])
        cm = re.search(r"\[conn ([^\]]+\]?[^\]]*)\]", msg)
        key = cm.group(1) if cm else None
        if "is publishing to path 'irl'" in msg or "is reading from path 'irl'" in msg:
            conns.add(key)
        elif "closed:" in msg:
            if key not in conns and "no stream is available" in msg:
                continue
        elif not re.search(r"\[path irl\]|shutting down gracefully|MediaMTX v\d", msg):
            continue
        out.append((t, mask(msg)))
    return out


def stats_rows(evs, a, b):
    rows = []
    for t, g, msg in evs:
        if g == "STATS" and a and t >= a and (b is None or t <= b) and "=" in msg:
            d = {}
            for kv in msg.split():
                k, _, v = kv.partition("=")
                try:
                    d[k] = float(v)
                except ValueError:
                    pass
            rows.append(d)
    return rows


def cmd_summary():
    rd = current()
    if not rd:
        die("還沒有任何紀錄。")
    evs = read_events(rd)
    start = open(os.path.join(rd, "start_utc")).read().strip()
    START = datetime.strptime(start, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).astimezone(TW)
    end_ev = find(evs, None, None, lambda e: e[1] == "END")
    END = end_ev[0] if end_ev else now()
    until = (END + timedelta(seconds=5)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    r = subprocess.run(["docker", "logs", "--since", start, "--until", until, "srt-failover"],
                       capture_output=True, text=True, timeout=30)
    sw = []
    for l in (r.stdout + r.stderr).splitlines():
        m = re.match(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) (.*)", l)
        if m:
            sw.append((datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=TW), mask(m.group(2))))
    r = subprocess.run(["docker", "logs", "--timestamps", "--since", start, "--until", until, "mediamtx"],
                       capture_output=True, text=True, timeout=60)
    pi = mtx_lines(r.stdout + r.stderr)
    rc, out = ssh("docker logs --timestamps --since %s --until %s mediamtx 2>&1 | grep -E 'irl|closed:|shutting down|MediaMTX v'" % (start, until))
    vps = mtx_lines(out)

    t0s = find(evs, None, None, lambda e: e[1] in ("T0-", "T0"))
    t0m = find(evs, None, None, lambda e: e[1] == "T0")
    t3s = find(evs, None, None, lambda e: e[1] in ("T3-", "T3"))
    t3m = find(evs, None, None, lambda e: e[1] == "T3")
    T0 = t0m[0] if t0m else None
    T3 = t3m[0] if t3m else None
    sec90 = timedelta(seconds=90)
    down = find(vps, t0s[0] - timedelta(seconds=2), t0s[0] + sec90, lambda e: "shutting down" in e[1]) if t0s else None
    up = find(vps, t3s[0] - timedelta(seconds=2), t3s[0] + sec90, lambda e: re.search(r"MediaMTX v\d", e[1])) if t3s else None
    T0x = down[0] if down else T0
    W1 = T3 or END                              # T1、T2 一定在 T0 和 T3 之間

    t1 = find(sw, T0x, W1, lambda e: e[1].startswith("切到家裡")) if T0x else None
    t1w = find(evs, T0x, W1, lambda e: e[1] == "SWITCH" and e[2].startswith("切換器指向") and e[2].endswith("home")) if T0x else None
    d1 = find(evs, T0x, W1, lambda e: e[1] == "DOH" and e[2].endswith("家WAN2")) if T0x else None
    t2 = find(pi, T0x, W1, lambda e: "[path irl]" in e[1] and "available" in e[1] and "not available" not in e[1]) if T0x else None
    t2w = find(evs, T0x, W1, lambda e: e[1] == "PI" and e[2].endswith("→ 有流")) if T0x else None

    def pick(precise, rough):
        return precise[0] if precise else (rough[0] if rough else None)

    T1, T2 = pick(t1, t1w), pick(t2, t2w)
    obs_pi = find(pi, T2, W1, lambda e: "is reading from path 'irl'" in e[1] and "OBS電腦" in e[1]) if T2 else None
    t4 = find(sw, T3, END, lambda e: e[1].startswith("切回 VPS")) if T3 else None
    t4w = find(evs, T3, END, lambda e: e[1] == "SWITCH" and e[2].startswith("切換器指向") and e[2].endswith("vps")) if T3 else None
    T4 = pick(t4, t4w)
    d4 = find(evs, T3, END, lambda e: e[1] == "DOH" and e[2].endswith("→ VPS")) if T3 else None
    kicked_early = find(evs, T3, T4, lambda e: e[1] == "PI" and e[2].endswith("→ 沒有流")) if (T3 and T4) else None
    t5 = find(vps, T4, END, lambda e: "is publishing to path 'irl'" in e[1]) if T4 else None
    t5w = find(evs, T4, END, lambda e: e[1] == "VPS" and e[2].endswith("→ 有流")) if T4 else None
    T5 = pick(t5, t5w)
    pi_off = find(evs, T4, END, lambda e: e[1] == "PI" and e[2].endswith("→ 沒有流")) if T4 else None
    obs_vps = find(vps, T5, END, lambda e: "is reading from path 'irl'" in e[1]) if T5 else None

    def sec(a, b):
        return "%d 秒" % round((b - a).total_seconds()) if a and b else "算不出來"

    L = []
    L.append("# E5 手機實測紀錄（e5-phone-test.py 自動整理）")
    L.append("")
    L.append("- 紀錄目錄：`%s`；整理時間 %s（台灣時間）" % (rd, ts()))
    L.append("- 時間都是台灣時間，精確到秒。IP 都換成標籤（VPS、家WAN2、OBS電腦、外部）。")
    L.append("")
    L.append("| 時間點 | 時間 | 依據 |")
    L.append("|---|---|---|")
    L.append("| T0 停掉 VPS 的 MediaMTX | %s | %s |" % (hms(T0x), ("VPS 的 MediaMTX 紀錄「shutting down」；停止指令 %s 完成" % hms(T0)) if down else "停止指令完成的時間"))
    L.append("| T1 切換器改 DNS 到家裡 | %s | %s |" % (hms(T1), "切換器紀錄（API 讀回確認）" if t1 else "watch 看到切換器狀態改變（±2 秒）"))
    L.append("| T2 Moblin 重連到家裡（Pi 的 irl 有流） | %s | %s |" % (hms(T2), "Pi 的 MediaMTX 紀錄「stream is available」" if t2 else "watch 看到 Pi 的 irl 有流（±1 秒）"))
    L.append("| T3 啟動 VPS 的 MediaMTX | %s | %s |" % (hms(up[0] if up else T3), ("VPS 的 MediaMTX 紀錄啟動；啟動指令 %s 完成" % hms(T3)) if up else "啟動指令完成的時間"))
    L.append("| T4 DNS 自動改回 VPS | %s | %s |" % (hms(T4), "切換器紀錄（API 讀回確認）" if t4 else "watch 看到切換器狀態改變（±2 秒）"))
    L.append("| T5 Moblin 重新推到 VPS | %s | %s |" % (hms(T5), "VPS 的 MediaMTX 紀錄「is publishing」" if t5 else "watch 看到 VPS 的 irl 有流（±2 秒）"))
    L.append("")
    L.append("## 耗時")
    L.append("- T1 − T0 = %s（規則：VPS 連續 3 次檢查失敗，每 10 秒一次）" % sec(T0x, T1))
    L.append("- DoH（Cloudflare）回答家裡：%s（T0 後 %s）" % (hms(d1[0]) if d1 else "沒記錄到", sec(T0x, d1[0] if d1 else None)))
    if T0x and T2:
        ok = (T2 - T0x).total_seconds() <= 120
        L.append("- **T2 − T0 = %s（目標 120 秒內：%s）**" % (sec(T0x, T2), "通過" if ok else "沒通過，請記下 Moblin 重試的情形和電信業者的 DNS 快取"))
    else:
        L.append("- T2 − T0 = 算不出來")
    L.append("- OBS 開始從 Pi 讀：%s（T2 後 %s）" % (hms(obs_pi[0]) if obs_pi else "沒記錄到", sec(T2, obs_pi[0] if obs_pi else None)))
    L.append("- T4 − T3 = %s（規則：VPS 連續正常 10 分鐘才改回）" % sec(T3, T4))
    L.append("- DoH 回答 VPS：%s" % (hms(d4[0]) if d4 else "沒記錄到"))
    L.append("- T3 到 T4 之間 Moblin 有沒有被踢掉：%s" % (("**有**，%s Pi 的 irl 沒有流了" % hms(kicked_early[0])) if kicked_early else ("沒有" if T4 else "還不知道（T4 沒記錄到）")))
    L.append("- 停止推流（Pi 的 irl 沒有流）：%s；T5 − T4 = %s" % (hms(pi_off[0]) if pi_off else "沒記錄到", sec(T4, T5)))
    L.append("- OBS 重新從 VPS 讀：%s" % (hms(obs_vps[0]) if obs_vps else "沒記錄到"))
    L.append("")
    rows = stats_rows(evs, T2, W1)
    L.append("## 家裡這條路的 SRT 數據（T2 到 T3，每 5 秒一筆，共 %d 筆）" % len(rows))
    if rows:
        L.append("| 項目 | 平均 | 最小 | 最大 |")
        L.append("|---|---|---|---|")
        for k, name in (("mbpsReceiveRate", "收到的碼率（Mbps）"), ("msRTT", "RTT（ms）"), ("mbpsLinkCapacity", "估計的連線容量（Mbps）")):
            v = [r[k] for r in rows if k in r]
            if v:
                L.append("| %s | %.2f | %.2f | %.2f |" % (name, sum(v) / len(v), min(v), max(v)))
        for k, name in (("packetsReceivedLoss", "掉包"), ("packetsReceivedDrop", "丟棄（來不及播）"), ("packetsReceivedRetrans", "重傳"), ("packetsReceived", "收到的封包")):
            v = [r[k] for r in rows if k in r]
            if v:
                L.append("- %s：這段期間增加 %d（累計 %d）" % (name, v[-1] - v[0], v[-1]))
    else:
        L.append("- 沒有數據（Pi 的 irl 在 T2 到 T3 之間沒有流，或 API 欄位對不上）。")
    L.append("")
    L.append("## 給 PC 端對照 OBS log 的時間點")
    L.append("OBS 的 VPS-SRT 在 VPS 的 MediaMTX 關閉時斷線；之後看 OBS 什麼時候從 Pi 讀到、音訊緩衝有沒有跳到 960 ms。")
    L.append("")
    L.append("| 時間 | 哪裡 | 事件 |")
    L.append("|---|---|---|")
    merged = [(t, "VPS MediaMTX", m) for t, m in vps] + [(t, "Pi MediaMTX", m) for t, m in pi] + [(t, "切換器", m) for t, m in sw]
    merged += [(t, "測試", "%s %s" % (g, m)) for t, g, m in evs if g in ("T0-", "T0", "T3-", "T3", "FIX")]
    for t, where, m in sorted((x for x in merged if START - timedelta(seconds=2) <= x[0] <= END), key=lambda x: x[0]):
        L.append("| %s | %s | %s |" % (hms(t), where, m.replace("|", "/")[:160]))
    L.append("")
    d = failover() or {}
    L.append("## 最後狀態（%s）" % ts())
    L.append("- 切換器：模式 %s，指向 %s%s" % (d.get("mode"), d.get("target"), "（測試完應該是 auto、vps）" if (d.get("mode"), d.get("target")) != ("auto", "vps") else "，正常"))
    pis, pir = pi_irl()
    vs, vr = vps_irl()
    L.append("- Pi 的 irl：%s；VPS 的 irl：%s，讀取端 %s；DoH：%s" % (pis, vs, vr, doh()))
    text = "\n".join(L) + "\n"
    path = os.path.join(rd, "summary.md")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    print(text)
    print("（已寫入 %s）" % path)
    return 0


def main(argv):
    cmds = {"check": cmd_check, "watch": cmd_watch, "t0": cmd_t0, "t3": cmd_t3, "status": cmd_status,
            "summary": cmd_summary, "stop": cmd_stop, "restore": cmd_restore}
    if len(argv) != 2 or argv[1] not in cmds:
        print(__doc__)
        return 2
    return cmds[argv[1]]() or 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
