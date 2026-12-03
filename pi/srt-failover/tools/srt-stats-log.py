#!/usr/bin/env python3
"""srt-stats-log — 直播時每秒記錄 irl 推流端、讀取端的 SRT 數據，給 PC 端對照 OBS 的 log

在 Pi 上用 admin 執行。只用 Python 標準函式庫。全部唯讀，不改任何設定。
畫面和檔案裡不會出現手機的 IP、家裡的對外 IP，也沒有任何秘密：IP 一律換成標籤
（VPS、家WAN2、OBS電腦、手機#n、讀取#n、外部#n），紀錄檔只存標籤和連接埠。

  srt-stats-log.py start     在背景開始記錄。還沒開播也可以先開：沒有流時每 5 秒看一次，
                             有流時每秒記一次。直播結束 SRTLOG_IDLE_MIN 分鐘（預設 10）後自己停；
                             最多記 SRTLOG_MAX_H 小時（預設 6），等開播最多 SRTLOG_WAIT_H 小時（預設 4）
  srt-stats-log.py status    有沒有在記錄、最新一秒的數字、最近的事件
  srt-stats-log.py stop      停止記錄
  srt-stats-log.py summary [紀錄目錄] [--at "17:48:06.2-08.6,18:39:35-18:41:51,..."] [--pc-offset 0.19] [--window 15]
                             整理成 summary.md、windows.md 和每秒一列的 seconds.csv。
                             --at 是 OBS 的停頓時間或區間（PC 的時鐘；可以有小數，結束時間可以簡寫）。
                             --pc-offset 是 PC 時鐘慢了幾秒（w32tm /stripchart 量到的值，正的代表 PC 慢）。
                             每個停頓會再扣掉 OBS 晚收到的時間（OBS 的 SRT 延遲加單程），對到 VPS 那一端，
                             前後 window 秒判斷問題在上傳（手機→VPS）還是下行（VPS→家）；windows.md 列出每一秒的數字
  srt-stats-log.py run       前景執行（start 用的；Ctrl-C 停止）

資料來源：
  VPS：Pi overlay nginx 的 hub 閘道 http://127.0.0.1:8096（mTLS 到 VPS 的 Caddy），
       /v3/paths/get/irl 和 /v3/srtconns/get/<連線編號>，是 NOALBS 和浮層本來就在用的唯讀網址
  Pi ：http://127.0.0.1:9997（切到家裡時流在 Pi 上）
  summary 另外用 ssh vps 讀 VPS MediaMTX 的 log（解碼錯誤、連線、斷線）
紀錄放在 SRTLOG_BASE（預設 /home/admin/irl-srtlog）/<開始時間>/，目錄 700、檔案 600：
  samples.jsonl（原始數據）、events.log、run.log、seconds.csv、summary.md、windows.md
SRTLOG_STEP：有流時幾秒記一次（預設 1，可設 0.5–5）。
"""
import concurrent.futures as cf
import csv
import ipaddress
import itertools
import json
import os
import re
import shlex
import signal
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

TW = timezone(timedelta(hours=8))
BASE = os.environ.get("SRTLOG_BASE", "/home/admin/irl-srtlog")
HUB = os.environ.get("SRTLOG_HUB", "http://127.0.0.1:8096").rstrip("/")
PI_API = os.environ.get("SRTLOG_PI_API", "http://127.0.0.1:9997").rstrip("/")
SSH = os.environ.get("SRTLOG_SSH", "ssh vps")      # summary 讀 VPS log 用；設成空字串就不讀
MAX_H = float(os.environ.get("SRTLOG_MAX_H", "6"))
WAIT_H = float(os.environ.get("SRTLOG_WAIT_H", "4"))
IDLE_MIN = float(os.environ.get("SRTLOG_IDLE_MIN", "10"))
STEP = min(5.0, max(0.5, float(os.environ.get("SRTLOG_STEP", "1"))))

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


# 推流端：VPS（或 Pi）是接收方。讀取端：VPS（或 Pi）是送出方，OBS 那邊的接收緩衝這裡看不到。
PUB_KEYS = ("msRTT", "mbpsReceiveRate", "mbpsLinkCapacity", "packetsReceived", "packetsReceivedLoss",
            "packetsReceivedDrop", "packetsReceivedRetrans", "packetsReceivedBelated", "packetsReceivedUndecrypt",
            "packetsSentNAK", "bytesReceived", "msReceiveBuf", "packetsReceiveBuf", "bytesAvailReceiveBuf",
            "msReceiveTsbPdDelay", "packetsReceivedLossRate")
READ_KEYS = ("msRTT", "mbpsSendRate", "mbpsLinkCapacity", "mbpsMaxBW", "packetsSent", "packetsSendLoss",
             "packetsRetrans", "packetsSendDrop", "packetsReceivedNAK", "bytesSent", "msSendBuf", "packetsSendBuf",
             "packetsFlightSize", "bytesAvailSendBuf", "msSendTsbPdDelay", "packetsSendLossRate")
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
STOP = False


# ── 共用 ─────────────────────────────────────────────────────────────────────
def tw(t, fmt="%H:%M:%S"):
    return datetime.fromtimestamp(t, TW).strftime(fmt)


def tw_ms(t, fmt="%H:%M:%S"):
    return "%s.%03d" % (tw(t, fmt), int((t % 1) * 1000))


def put(path, text, mode="w"):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | (os.O_APPEND if mode == "a" else os.O_TRUNC), 0o600)
    with os.fdopen(fd, mode) as fh:
        fh.write(text)


def put_atomic(path, text):
    tmp = path + ".tmp"
    put(tmp, text)
    os.replace(tmp, path)


class Labeler:
    """IP → 標籤。真的 IP 只留在記憶體裡。"""

    def __init__(self):
        self.fixed = {k: v for k, v in ((cfg("VPS_PUBLIC_IP"), "VPS"), (cfg("HOME_WAN2_IP"), "家WAN2"),
                                        (cfg("OBS_PC_IP"), "OBS電腦"), (cfg("PI_IP"), "Pi")) if k}
        self.wg, self.lan = _net("WG_CIDR"), _net("LAN_CIDR")
        self.seen, self.count = {}, {}

    def __call__(self, ip, kind="外部"):
        if ip in self.fixed:
            return self.fixed[ip]
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            return "?"
        if self.wg and a in self.wg:
            return "WG(.%s)" % ip.rsplit(".", 1)[1]
        if self.lan and a in self.lan:
            return "區網(.%s)" % ip.rsplit(".", 1)[1]
        if a.is_private or a.is_loopback or a.is_link_local:
            return "內部"
        if ip not in self.seen:
            n = self.count.get(kind, 0) + 1
            self.count[kind] = n
            self.seen[ip] = "%s#%d" % (kind, n)
        return self.seen[ip]


def split_addr(a):
    a = a or ""
    m = re.match(r"^\[([0-9a-fA-F:.]+)\]:(\d+)$", a) or re.match(r"^([0-9.]+):(\d+)$", a)
    return (m.group(1), int(m.group(2))) if m else ("", None)


def get(url, timeout):
    t0 = time.monotonic()
    try:
        with OPENER.open(url, timeout=timeout) as r:
            body = r.read()
        code = 200
    except urllib.error.HTTPError as e:
        code, body = e.code, e.read()
    except Exception as e:  # timeout、連不上
        return None, type(e).__name__, (time.monotonic() - t0) * 1000
    try:
        data = json.loads(body)
    except ValueError:
        data = None
    return code, data, (time.monotonic() - t0) * 1000


def current_run():
    try:
        name = open(os.path.join(BASE, "current")).read().strip()
    except OSError:
        return None
    return os.path.join(BASE, name) if name else None


def alive(rd):
    try:
        pid = int(open(os.path.join(rd, "pid")).read())
        os.kill(pid, 0)
        return pid if "srt-stats-log" in open("/proc/%d/cmdline" % pid).read() else None
    except (OSError, ValueError):
        return None


# ── 記錄 ─────────────────────────────────────────────────────────────────────
class Side:
    def __init__(self, name, base, timeout):
        self.name, self.base, self.timeout = name, base, timeout
        self.known = {}        # 連線編號 → {"c","role","label","port"}
        self.ips = {}          # 連線編號 → IP（只在記憶體裡，用來比對推流端和讀取端是不是同一個 IP）
        self.prev_ids = []
        self.last = None       # 上一筆的 out（判斷 API 失敗、恢復）
        self.last_ok = None    # 上一筆成功的 out（判斷有流、連線、丟棄）


def sample(pool, side, lab, cidx):
    futs = {i: pool.submit(get, side.base + "/v3/srtconns/get/" + i, side.timeout) for i in side.prev_ids}
    code, body, ms = get(side.base + "/v3/paths/get/irl", side.timeout)
    out = {"code": code, "ms": round(ms)}
    if code != 200 or not isinstance(body, dict):
        if isinstance(body, str):
            out["err"] = body
        elif isinstance(body, dict) and body.get("error"):
            out["err"] = str(body["error"])[:60]
        elif code is not None:
            out["err"] = "HTTP %s（不是 MediaMTX 的回應）" % code
        side.prev_ids = []
        return out
    out["ready"] = bool(body.get("ready"))
    for k, alts in (("in", ("inboundBytes", "bytesReceived")), ("out", ("outboundBytes", "bytesSent")),
                    ("ferr", ("inboundFramesInError",))):
        v = next((body[a] for a in alts if isinstance(body.get(a), (int, float))), None)
        if v is not None:
            out[k] = v
    readers = body.get("readers") or []
    out["nread"] = len(readers)
    ids = []
    src = body.get("source") or {}
    if src.get("type") == "srtConn" and UUID.match(str(src.get("id", ""))):
        ids.append(("pub", src["id"]))
    elif src.get("type"):
        out["src_type"] = src["type"]
    for r in readers:
        if r.get("type") == "srtConn" and UUID.match(str(r.get("id", ""))):
            ids.append(("read", r["id"]))
    for _, i in ids:
        if i not in futs:
            futs[i] = pool.submit(get, side.base + "/v3/srtconns/get/" + i, side.timeout)
    conns = []
    for role, i in ids:
        c2, b2, _ = futs[i].result()
        info = side.known.get(i)
        if c2 != 200 or not isinstance(b2, dict):
            conns.append({"c": info["c"] if info else "?", "role": role, "err": c2 if c2 else str(b2)})
            continue
        if not info:
            ip, port = split_addr(b2.get("remoteAddr"))
            info = {"c": "c%d" % next(cidx), "role": role, "port": port,
                    "label": lab(ip, "手機" if role == "pub" else "讀取")}
            side.known[i] = info
            side.ips[i] = ip
        keys = PUB_KEYS if role == "pub" else READ_KEYS
        conns.append({"c": info["c"], "role": role, "label": info["label"], "port": info["port"],
                      "s": {k: b2[k] for k in keys if isinstance(b2.get(k), (int, float))}})
    side.prev_ids = [i for _, i in ids]
    pub_ips = {side.ips.get(i) for r, i in ids if r == "pub"} - {None, ""}
    read_ips = {side.ips.get(i) for r, i in ids if r == "read"} - {None, ""}
    if pub_ips & read_ips:
        out["same_ip"] = True
    out["conns"] = conns
    return out


def side_events(name, last, prev, cur):
    """比較前後兩筆，回傳要寫進 events.log 的句子。last＝上一筆，prev＝上一筆成功的。"""
    ev = []
    p_ok = bool(last and last.get("code") == 200)
    c_ok = cur.get("code") == 200
    if c_ok and not p_ok and last is not None:
        ev.append("%s API 恢復" % name)
    if not c_ok and (p_ok or last is None):
        ev.append("%s API 失敗：%s" % (name, cur.get("err") or cur.get("code")))
    if not c_ok:
        return ev
    if bool(cur.get("ready")) != bool(prev and prev.get("ready")):
        ev.append("%s %s" % (name, "有流" if cur.get("ready") else "沒有流"))
    pc = {c["c"]: c for c in (prev or {}).get("conns", []) if c.get("c") != "?"}
    cc = {c["c"]: c for c in cur.get("conns", []) if c.get("c") != "?"}
    who = {"pub": "推流端", "read": "讀取端"}
    for k in cc.keys() - pc.keys():
        c = cc[k]
        if "s" not in c:
            continue
        lat = c["s"].get("msReceiveTsbPdDelay" if c["role"] == "pub" else "msSendTsbPdDelay")
        ev.append("%s %s連上 %s %s:%s%s" % (name, who[c["role"]], k, c["label"], c["port"],
                                         "（SRT 延遲 %s ms）" % lat if lat is not None else ""))
    for k in pc.keys() - cc.keys():
        ev.append("%s %s斷線 %s %s" % (name, who[pc[k]["role"]], k, pc[k].get("label", "")))
    for k in cc.keys() & pc.keys():
        if "s" not in cc[k] or "s" not in pc[k]:
            continue
        a, b, role = pc[k]["s"], cc[k]["s"], cc[k]["role"]
        key = "packetsReceivedDrop" if role == "pub" else "packetsSendDrop"
        d = (b.get(key) or 0) - (a.get(key) or 0)
        if d > 0:
            ev.append("%s %s丟棄 +%d 包（%s）" % (name, who[role], d, "來不及補回" if role == "pub" else "來不及送出"))
    if cur.get("ready") and prev and isinstance(prev.get("ferr"), (int, float)) and \
            isinstance(cur.get("ferr"), (int, float)):
        d = cur["ferr"] - prev["ferr"]
        if d > 0:
            ev.append("%s 收到壞掉的影格 +%d" % (name, d))
    if cur.get("same_ip") and not (prev and prev.get("same_ip")):
        ev.append("%s 推流端和讀取端是同一個 IP：手機可能連著家裡的網路" % name)
    return ev


def on_signal(*_):
    global STOP
    STOP = True


def cmd_run(rd=None):
    global STOP
    if not rd:
        rd = new_run_dir()
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    put(os.path.join(rd, "pid"), str(os.getpid()))
    samples = os.path.join(rd, "samples.jsonl")
    lab, cidx = Labeler(), itertools.count(1)
    sides = [Side("VPS", HUB, 2.5), Side("Pi", PI_API, 1.0)]

    def event(t, text):
        put(os.path.join(rd, "events.log"), "%s %s\n" % (tw_ms(t), text), "a")

    start = time.time()
    event(start, "開始記錄（hub=%s，Pi=%s）" % (HUB, PI_API))
    put(samples, json.dumps({"start": round(start, 3), "pub_keys": PUB_KEYS, "read_keys": READ_KEYS},
                            ensure_ascii=False) + "\n", "a")
    seen_live, last_live, why = False, None, "收到停止指令"
    with cf.ThreadPoolExecutor(max_workers=8) as pool:
        while not STOP:
            now = time.time()
            if os.path.exists(os.path.join(rd, "stop")):
                break
            if now - start > MAX_H * 3600:
                why = "已經記了 %.1f 小時（SRTLOG_MAX_H）" % MAX_H
                break
            if not seen_live and now - start > WAIT_H * 3600:
                why = "等了 %.1f 小時都沒開播（SRTLOG_WAIT_H）" % WAIT_H
                break
            if seen_live and last_live and now - last_live > IDLE_MIN * 60:
                why = "直播結束超過 %g 分鐘" % IDLE_MIN
                break
            step = STEP if (last_live and now - last_live < 60) else 5.0
            time.sleep(max(0.0, step - (time.time() % step)))
            t = time.time()
            rec = {"t": round(t, 3)}
            for s in sides:
                out = sample(pool, s, lab, cidx)
                rec[s.name.lower()] = out
                for e in side_events(s.name, s.last, s.last_ok, out):
                    event(t, e)
                s.last = out
                if out.get("code") == 200:
                    s.last_ok = out
            if any(rec[s.name.lower()].get("ready") for s in sides):
                seen_live, last_live = True, t
            put(samples, json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n", "a")
    event(time.time(), "停止記錄：%s" % why)
    try:
        os.unlink(os.path.join(rd, "pid"))
    except OSError:
        pass


def new_run_dir():
    os.makedirs(BASE, mode=0o700, exist_ok=True)
    rd = os.path.join(BASE, datetime.now(TW).strftime("%Y%m%d-%H%M%S"))
    os.makedirs(rd, mode=0o700)
    put_atomic(os.path.join(BASE, "current"), os.path.basename(rd) + "\n")
    return rd


def cmd_start():
    rd = current_run()
    if rd and alive(rd):
        print("已經在記錄了：%s（pid %s）" % (rd, alive(rd)))
        return 1
    rd = new_run_dir()
    log = os.open(os.path.join(rd, "run.log"), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    p = subprocess.Popen([sys.executable, os.path.abspath(__file__), "run", "--dir", rd], stdin=subprocess.DEVNULL,
                         stdout=log, stderr=log, start_new_session=True, close_fds=True)
    os.close(log)
    time.sleep(2)
    if p.poll() is not None:
        print("啟動失敗，看 %s/run.log" % rd)
        return 1
    print("開始記錄：%s（pid %d）" % (rd, p.pid))
    print("沒開播時每 5 秒看一次，有流時每秒記一次；直播結束 %g 分鐘後自己停。" % IDLE_MIN)
    print("停止：%s stop    整理：%s summary --at \"OBS 的停頓時間\"" % (sys.argv[0], sys.argv[0]))
    return 0


def last_sample(rd):
    try:
        with open(os.path.join(rd, "samples.jsonl"), "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - 16384))
            lines = fh.read().decode("utf-8", "replace").splitlines()
        for line in reversed(lines):
            d = json.loads(line)
            if "t" in d:
                return d
    except (OSError, ValueError):
        pass
    return None


def cmd_status():
    rd = current_run()
    if not rd:
        print("還沒有紀錄。")
        return 0
    pid = alive(rd)
    print("紀錄：%s（%s）" % (rd, "記錄中，pid %d" % pid if pid else "沒有在記錄"))
    d = last_sample(rd)
    if d:
        print("最新一筆：%s" % tw(d["t"], "%m/%d %H:%M:%S"))
        for name in ("vps", "pi"):
            s = d.get(name) or {}
            if s.get("code") != 200:
                print("  %s：API %s" % (name.upper(), s.get("err") or s.get("code")))
                continue
            print("  %s：%s，讀取端 %s 個，API %s ms" % (name.upper(), "有流" if s.get("ready") else "沒有流",
                                                 s.get("nread", 0), s.get("ms")))
            for c in s.get("conns", []):
                x = c.get("s") or {}
                if c["role"] == "pub":
                    print("    推流端 %s %s：%.1f Mbps，RTT %s ms，丟包 %s，丟棄 %s，重傳 %s，接收緩衝 %s ms" % (
                        c["c"], c.get("label"), x.get("mbpsReceiveRate") or 0, x.get("msRTT"),
                        x.get("packetsReceivedLoss"), x.get("packetsReceivedDrop"),
                        x.get("packetsReceivedRetrans"), x.get("msReceiveBuf")))
                else:
                    print("    讀取端 %s %s：%.1f Mbps，RTT %s ms，掉包 %s，重傳 %s，丟棄 %s，送出緩衝 %s ms" % (
                        c["c"], c.get("label"), x.get("mbpsSendRate") or 0, x.get("msRTT"),
                        x.get("packetsSendLoss"), x.get("packetsRetrans"), x.get("packetsSendDrop"),
                        x.get("msSendBuf")))
    try:
        ev = open(os.path.join(rd, "events.log")).read().splitlines()[-8:]
        print("最近的事件：")
        for e in ev:
            print("  " + e)
    except OSError:
        pass
    return 0


def cmd_stop():
    rd = current_run()
    pid = alive(rd) if rd else None
    if not pid:
        print("沒有在記錄。")
        return 0
    put(os.path.join(rd, "stop"), "1")
    for _ in range(14):
        time.sleep(0.5)
        if not alive(rd):
            print("已停止：%s" % rd)
            return 0
    os.kill(pid, signal.SIGTERM)
    time.sleep(2)
    print("已停止：%s" % rd if not alive(rd) else "停不下來，pid %d" % pid)
    return 0


# ── 整理 ─────────────────────────────────────────────────────────────────────
def load(rd):
    head, recs = None, []
    with open(os.path.join(rd, "samples.jsonl")) as fh:
        for line in fh:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if "start" in d and head is None:
                head = d
            elif "t" in d:
                recs.append(d)
    return head, recs


def dlt(a, b, k):
    if a is None or b is None:
        return None
    x, y = a.get(k), b.get(k)
    if not isinstance(x, (int, float)) or not isinstance(y, (int, float)) or y < x:
        return None
    return y - x


def pick(conns, role):
    cs = [c for c in conns if c.get("role") == role and "s" in c]
    return sorted(cs, key=lambda c: int(c["c"][1:]) if c["c"][1:].isdigit() else 0)[0] if cs else None


def build_rows(recs):
    rows, prev = [], {}
    for r in recs:
        v, p = r.get("vps") or {}, r.get("pi") or {}
        side = "VPS" if v.get("ready") else ("Pi" if p.get("ready") else ("?" if v.get("code") != 200 else "-"))
        cur = v if side != "Pi" else p
        row = {"t": r["t"], "side": side, "hub_ms": v.get("ms"), "hub_ok": v.get("code") == 200,
               "hub_err": v.get("err"), "nread": cur.get("nread"), "both": bool(v.get("ready") and p.get("ready"))}
        last = prev.get(side)
        if side in ("VPS", "Pi"):
            dt = r["t"] - last["t"] if last else None
            lv = last["out"] if last else None
            dbytes = dlt(lv, cur, "in")
            pc_now, pc_old = pick(cur.get("conns", []), "pub"), pick((lv or {}).get("conns", []), "pub")
            same_pub = (pc_now or {}).get("c") == (pc_old or {}).get("c")
            row["in_mbps"] = round(dbytes * 8 / 1e6 / dt, 2) if dbytes is not None and dt and dt <= 2.5 and \
                same_pub else None
            dout = dlt(lv, cur, "out")
            row["out_mbps"] = round(dout * 8 / 1e6 / dt, 2) if dout is not None and dt and dt <= 2.5 and \
                same_pub else None
            row["ferr"] = dlt(lv, cur, "ferr")
            for role, pre in (("pub", "pub"), ("read", "read")):
                c = pick(cur.get("conns", []), role)
                if not c:
                    continue
                pc = None
                if lv:
                    pc = next((x for x in lv.get("conns", []) if x.get("c") == c["c"] and "s" in x), None)
                s, ps = c["s"], (pc or {}).get("s")
                row[pre + "_c"], row[pre + "_label"] = c["c"], "%s:%s" % (c.get("label"), c.get("port"))
                row[pre + "_rtt"] = s.get("msRTT")
                n = dlt(ps, s, "packetsReceived" if role == "pub" else "packetsSent")
                row[pre + "_pps"] = int(round(n / dt)) if n is not None and dt and dt <= 2.5 else None
                if role == "pub":
                    row.update(pub_mbps=s.get("mbpsReceiveRate"), pub_loss=dlt(ps, s, "packetsReceivedLoss"),
                               pub_retrans=dlt(ps, s, "packetsReceivedRetrans"),
                               pub_drop=dlt(ps, s, "packetsReceivedDrop"),
                               pub_belated=dlt(ps, s, "packetsReceivedBelated"),
                               pub_nak=dlt(ps, s, "packetsSentNAK"), pub_rbuf_ms=s.get("msReceiveBuf"),
                               pub_rbuf_pkts=s.get("packetsReceiveBuf"), pub_lat=s.get("msReceiveTsbPdDelay"),
                               pub_cap=s.get("mbpsLinkCapacity"))
                else:
                    row.update(read_mbps=s.get("mbpsSendRate"), read_loss=dlt(ps, s, "packetsSendLoss"),
                               read_retrans=dlt(ps, s, "packetsRetrans"), read_drop=dlt(ps, s, "packetsSendDrop"),
                               read_nak=dlt(ps, s, "packetsReceivedNAK"), read_sbuf_ms=s.get("msSendBuf"),
                               read_flight=s.get("packetsFlightSize"), read_lat=s.get("msSendTsbPdDelay"))
            prev[side] = {"t": r["t"], "out": cur}
        rows.append(row)
    return rows


def med(vals):
    vals = [x for x in vals if isinstance(x, (int, float))]
    return statistics.median(vals) if vals else None


def flag_rows(rows):
    """每秒找異常。U＝上傳（手機→VPS），D＝下行（VPS→家），H＝hub 探測（家↔VPS 這條路或 DNS）。"""
    hist, pr = [], None
    for r in rows:
        f = []
        if not r["hub_ok"]:
            f.append(("H", "hub API 失敗（%s）" % (r.get("hub_err") or "?")))
        elif isinstance(r.get("hub_ms"), (int, float)) and r["hub_ms"] > 1000:
            f.append(("H", "hub API 很慢 %d ms" % r["hub_ms"]))
        if pr and pr["side"] in ("VPS", "Pi"):
            if r["side"] == "-":
                f.append(("U", "%s 沒有流了（推流端斷線）" % pr["side"]))
            elif r["side"] == pr["side"]:
                if pr.get("pub_c") and r.get("pub_c") and r["pub_c"] != pr["pub_c"]:
                    f.append(("U", "推流端重新連線（%s→%s）" % (pr["pub_c"], r["pub_c"])))
                if pr.get("read_c") and r.get("read_c") != pr["read_c"]:
                    f.append(("D", "讀取端%s（%s→%s）" % ("重新連線" if r.get("read_c") else "斷線", pr["read_c"],
                                                     r.get("read_c") or "無")))
        if r["side"] in ("VPS", "Pi"):
            w = hist[-60:]
            m_in, m_prtt, m_rrtt = med([x.get("in_mbps") for x in w]), med([x.get("pub_rtt") for x in w]), \
                med([x.get("read_rtt") for x in w])
            m_rbuf, m_sbuf = med([x.get("pub_rbuf_ms") for x in w]), med([x.get("read_sbuf_ms") for x in w])
            if (r.get("ferr") or 0) > 0:
                f.append(("U", "VPS 收到壞影格 %d" % r["ferr"] if r["side"] == "VPS" else "Pi 收到壞影格 %d" % r["ferr"]))
            if (r.get("pub_drop") or 0) > 0:
                f.append(("U", "推流端丟棄 %d 包" % r["pub_drop"]))
            if (r.get("pub_loss") or 0) >= 30:
                f.append(("U", "推流端掉包 %d" % r["pub_loss"]))
            if m_in and m_in >= 0.5 and isinstance(r.get("in_mbps"), (int, float)) and r["in_mbps"] < 0.5 * m_in:
                f.append(("U", "收到的碼率掉到 %.1f Mbps（平常 %.1f）" % (r["in_mbps"], m_in)))
            m_pps = med([x.get("pub_pps") for x in w])
            if m_pps and m_pps >= 50 and isinstance(r.get("pub_pps"), (int, float)) and r["pub_pps"] < 0.5 * m_pps:
                f.append(("U", "VPS 從網路收到的封包掉到每秒 %d 個（平常 %d）" % (r["pub_pps"], m_pps)))
            if m_in and m_in >= 0.5 and isinstance(r.get("in_mbps"), (int, float)) and \
                    r["in_mbps"] > max(2 * m_in, m_in + 3):
                f.append(("U", "收到的碼率暴增到 %.1f Mbps（平常 %.1f）：晚到的資料一次送進來" % (r["in_mbps"], m_in)))
            if m_prtt and isinstance(r.get("pub_rtt"), (int, float)) and r["pub_rtt"] > max(2 * m_prtt, m_prtt + 150):
                f.append(("U", "推流端 RTT %.0f ms（平常 %.0f）" % (r["pub_rtt"], m_prtt)))
            if m_rbuf and m_rbuf >= 200 and isinstance(r.get("pub_rbuf_ms"), (int, float)) and \
                    r["pub_rbuf_ms"] < 0.25 * m_rbuf:
                f.append(("U", "接收緩衝只剩 %d ms（平常 %d）" % (r["pub_rbuf_ms"], m_rbuf)))
            if (r.get("read_drop") or 0) > 0:
                f.append(("D", "讀取端丟棄 %d 包" % r["read_drop"]))
            if (r.get("read_loss") or 0) >= 5:
                f.append(("D", "下行掉包 %d" % r["read_loss"]))
            lat = r.get("read_lat") or 0
            if isinstance(r.get("read_sbuf_ms"), (int, float)) and r["read_sbuf_ms"] > max(0.5 * lat, 200) and \
                    (not m_sbuf or r["read_sbuf_ms"] > 3 * m_sbuf):
                f.append(("D", "送出緩衝堆了 %d ms" % r["read_sbuf_ms"]))
            if m_rrtt and isinstance(r.get("read_rtt"), (int, float)) and r["read_rtt"] > max(2 * m_rrtt, m_rrtt + 150):
                f.append(("D", "讀取端 RTT %.0f ms（平常 %.0f）" % (r["read_rtt"], m_rrtt)))
            hist.append(r)
        if r["side"] != "?":
            pr = r
        r["flags"] = f
    # 最後一次「沒有流了」之後再也沒有流：那是直播結束，不算異常
    last_live = max((i for i, r in enumerate(rows) if r["side"] in ("VPS", "Pi")), default=None)
    if last_live is not None:
        for r in rows[last_live + 1:]:
            if any("沒有流了" in x for _, x in r["flags"]):
                r["flags"] = [("E", "直播結束") if "沒有流了" in x else (k, x) for k, x in r["flags"]]
                break
    return rows


LOGLINE = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?)Z (?:\d{4}/\d\d/\d\d \d\d:\d\d:\d\d )?(.*)$")
CONN = re.compile(r"\[conn \[?([0-9a-fA-F:.]+?)\]?:(\d+)\]")
V4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
V6 = re.compile(r"(?<![0-9A-Za-z:])((?:[0-9a-fA-F]{1,4}:){2,7}[0-9a-fA-F]{0,4}(?::[0-9a-fA-F]{1,4})*)(?![0-9A-Za-z])")


def vps_log(t0, t1, ports):
    """VPS MediaMTX 在這段期間的重要 log。IP 換成標籤：連接埠對得上紀錄的，用紀錄裡的標籤。"""
    if not SSH:
        return [], "沒有讀（SRTLOG_SSH 是空的）"
    since = datetime.fromtimestamp(t0 - 60, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    until = datetime.fromtimestamp(t1 + 15, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    cmd = ("docker logs --timestamps --since %s --until %s mediamtx 2>&1 | grep -E ' WAR | ERR |irl|closed:' "
           "| grep -v 'no stream is available' | tail -n 5000" % (since, until))
    try:
        p = subprocess.run(shlex.split(SSH) + [cmd], capture_output=True, text=True, timeout=180)
    except (OSError, subprocess.TimeoutExpired) as e:
        return [], "讀不到（%s）" % type(e).__name__
    raw = [l for l in p.stdout.splitlines() if "setlocale" not in l]
    lab = Labeler()
    byip, kind = {}, {}
    for l in raw:
        for ip, port in CONN.findall(l):
            if int(port) in ports:
                byip.setdefault(ip, ports[int(port)])
            if "is publishing to path" in l:
                kind.setdefault(ip, "手機")
            elif "is reading from path" in l:
                kind.setdefault(ip, "讀取")
    out = []
    for l in raw:
        m = LOGLINE.match(l)
        if not m:
            continue
        t = datetime.strptime(m.group(1)[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
        frac = m.group(1)[19:]
        t += float(frac) if frac else 0.0
        msg = m.group(2)

        def lb(ip):
            return byip.get(ip) or lab(ip, kind.get(ip, "外部"))

        msg = CONN.sub(lambda x: "[conn %s:%s]" % (lb(x.group(1)), x.group(2)), msg)
        msg = V4.sub(lambda x: lb(x.group(0)), msg)
        msg = V6.sub(lambda x: lb(x.group(1)) if _is_v6(x.group(1)) else x.group(0), msg)
        msg = re.sub(r"\b[0-9a-fA-F]{12,}\b", "<hex>", msg)
        if "decode error" in msg:
            msg = msg.split("decode error")[0] + "解碼錯誤（MediaMTX 每秒彙整一次 log，實際發生在前 1 秒內）"
        out.append((t, msg))
    return out, "讀了 %d 行" % len(out) if p.returncode == 0 else "ssh 失敗（%d）" % p.returncode


def _is_v6(s):
    try:
        ipaddress.IPv6Address(s)
        return True
    except ValueError:
        return False


def _resolve(h, m, sec, t0, t1):
    best = None
    for dd in (-1, 0, 1, 2):
        day = datetime.fromtimestamp(t0, TW).date() + timedelta(days=dd)
        x = datetime(day.year, day.month, day.day, h, m, 0, tzinfo=TW).timestamp() + sec
        dist = 0 if t0 <= x <= t1 else min(abs(x - t0), abs(x - t1))
        if best is None or dist < best[0]:
            best = (dist, x)
    return best[1]


def parse_at(spec, t0, t1, offset=0.0):
    """OBS 的停頓時間 → [(開始, 結束, 原字串)]，已加上 offset（PC 時鐘慢了幾秒）。
    接受 18:06:17、18:06:14.3-17.4、17:48:06.2–08.6、18:39:35-18:41:51、18:39:35-41:51，用逗號或空白分隔。
    日期取最接近紀錄期間的那天。"""
    out = []
    spec = re.sub("[\u2013\u2014~\uff5e]", "-", spec)
    for part in re.split("[,\\s\uff0c\u3001;\uff1b]+", spec.strip()):
        if not part:
            continue
        a_s, _, b_s = part.partition("-")
        ma = re.fullmatch(r"(\d{1,2}):(\d\d):(\d\d(?:\.\d+)?)", a_s)
        mb = re.fullmatch(r"(?:(?:(\d{1,2}):)?(\d{1,2}):)?(\d{1,2}(?:\.\d+)?)", b_s) if b_s else None
        if not ma or (b_s and not mb):
            raise SystemExit("看不懂的時間：%s（例：18:06:17、18:06:14.3-17.4、18:39:35-18:41:51）" % part)
        h, m, sec = int(ma.group(1)), int(ma.group(2)), float(ma.group(3))
        hb, mnb, secb = h, m, sec
        if mb:
            hb = int(mb.group(1)) if mb.group(1) else h
            mnb = int(mb.group(2)) if mb.group(2) else m
            secb = float(mb.group(3))
        if not (h < 24 and m < 60 and sec < 60 and hb < 24 and mnb < 60 and secb < 60):
            raise SystemExit("看不懂的時間：%s" % part)
        x = _resolve(h, m, sec, t0, t1)
        y = x + ((hb * 3600 + mnb * 60 + secb) - (h * 3600 + m * 60 + sec)) % 86400
        out.append((x + offset, y + offset, part))
    return out


def obs_shift(rows, t):
    """OBS 比 VPS（或 Pi）晚多久收到：讀取端的 SRT 延遲加單程（RTT 的一半），秒。"""
    near = [r for r in rows if r["side"] in ("VPS", "Pi") and abs(r["t"] - t) <= 120]
    near = near or [r for r in rows if r["side"] in ("VPS", "Pi")]
    lat, rtt = med([r.get("read_lat") for r in near]), med([r.get("read_rtt") for r in near])
    return ((lat or 0) + (rtt or 0) / 2.0) / 1000.0


def fmt(x, nd=0):
    if x is None:
        return ""
    return ("%." + str(nd) + "f") % x if isinstance(x, float) else str(x)


def cmd_summary(args):
    rd, at, win, off = None, None, 15, 0.0
    i = 0
    try:
        while i < len(args):
            if args[i] == "--at":
                at, i = args[i + 1], i + 2
            elif args[i] == "--window":
                win, i = int(args[i + 1]), i + 2
            elif args[i] == "--pc-offset":
                off, i = float(args[i + 1]), i + 2
            else:
                rd, i = args[i], i + 1
    except (IndexError, ValueError):
        raise SystemExit('參數不對。例：summary --at "17:48:06.2-08.6,18:39:35-18:41:51" --pc-offset 0.19')
    rd = (rd or current_run() or "").rstrip("/")
    if not rd or not os.path.exists(os.path.join(rd, "samples.jsonl")):
        raise SystemExit("找不到紀錄（samples.jsonl）。")
    head, recs = load(rd)
    if not recs:
        raise SystemExit("紀錄是空的。")
    rows = flag_rows(build_rows(recs))
    live = [r for r in rows if r["side"] in ("VPS", "Pi")]
    t0, t1 = recs[0]["t"], recs[-1]["t"]
    entries = parse_at(at, t0, t1, off) if at else []
    ports = {}
    for r in recs:
        for c in (r.get("vps") or {}).get("conns", []):
            if c.get("port") and c.get("label"):
                ports[c["port"]] = c["label"]
    lt0 = live[0]["t"] if live else t0
    lt1 = live[-1]["t"] if live else t1
    logs, logmsg = vps_log(lt0, lt1, ports) if live else ([], "沒有流，沒讀")
    events = []
    try:
        for line in open(os.path.join(rd, "events.log")):
            events.append(line.rstrip("\n"))
    except OSError:
        pass

    # 每秒一列的 CSV
    cols = ["time", "side", "hub_ms", "in_mbps", "out_mbps", "frames_err",
            "pub", "pub_pps", "pub_rtt", "pub_mbps", "pub_loss", "pub_retrans", "pub_drop", "pub_belated", "pub_nak",
            "pub_rbuf_ms", "pub_rbuf_pkts", "pub_latency_ms", "pub_cap_mbps",
            "read", "read_pps", "read_rtt", "read_mbps", "read_loss", "read_retrans", "read_drop", "read_nak",
            "read_sbuf_ms", "read_flight", "read_latency_ms", "readers", "flags", "vps_log"]
    logs_by_sec = {}
    for t, msg in logs:
        logs_by_sec.setdefault(int(t), []).append(msg)
    fd = os.open(os.path.join(rd, "seconds.csv"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        for r in rows:
            w.writerow([tw_ms(r["t"], "%Y-%m-%d %H:%M:%S"), r["side"], r.get("hub_ms"), fmt(r.get("in_mbps"), 2),
                        fmt(r.get("out_mbps"), 2), r.get("ferr"), r.get("pub_label"), r.get("pub_pps"),
                        fmt(r.get("pub_rtt"), 1), fmt(r.get("pub_mbps"), 2), r.get("pub_loss"), r.get("pub_retrans"),
                        r.get("pub_drop"), r.get("pub_belated"), r.get("pub_nak"), r.get("pub_rbuf_ms"),
                        r.get("pub_rbuf_pkts"), r.get("pub_lat"), fmt(r.get("pub_cap"), 1), r.get("read_label"),
                        r.get("read_pps"), fmt(r.get("read_rtt"), 1), fmt(r.get("read_mbps"), 2), r.get("read_loss"),
                        r.get("read_retrans"), r.get("read_drop"), r.get("read_nak"), r.get("read_sbuf_ms"),
                        r.get("read_flight"), r.get("read_lat"), r.get("nread"),
                        " / ".join("%s:%s" % f for f in r["flags"]),
                        " / ".join(logs_by_sec.get(int(r["t"]), [])[:3])])

    L = []
    L.append("# SRT 每秒紀錄摘要：%s" % os.path.basename(rd))
    L.append("")
    L.append("- 紀錄期間：%s – %s（Pi 的時鐘，NTP 已同步）。有流的筆數：VPS %d、Pi %d（每 %g 秒一筆）。" % (
        tw(t0, "%m/%d %H:%M:%S"), tw(t1, "%m/%d %H:%M:%S"), sum(r["side"] == "VPS" for r in rows),
        sum(r["side"] == "Pi" for r in rows), STEP))
    L.append("- VPS log：%s。" % logmsg)

    def stat(key, rs, nd=1):
        v = [r.get(key) for r in rs if isinstance(r.get(key), (int, float))]
        if not v:
            return "—"
        v.sort()
        return "中位數 %s、最低 %s、最高 %s" % (fmt(float(statistics.median(v)), nd), fmt(float(v[0]), nd),
                                         fmt(float(v[-1]), nd))

    def tot(key, rs):
        v = [r.get(key) for r in rs if isinstance(r.get(key), (int, float))]
        return (sum(v), sum(1 for x in v if x > 0)) if v else (0, 0)

    for side in ("VPS", "Pi"):
        rs = [r for r in rows if r["side"] == side]
        if not rs:
            continue
        L.append("")
        L.append("## %s" % side)
        lat_p = med([r.get("pub_lat") for r in rs])
        lat_r = med([r.get("read_lat") for r in rs])
        L.append("- 推流端（手機 → %s）：%s" % (side, ", ".join(sorted({r["pub_label"] for r in rs if r.get("pub_label")})) or "—"))
        L.append("  - 從網路收到的封包（每秒）：%s" % stat("pub_pps", rs, 0))
        L.append("  - 送進 MediaMTX 的碼率（Mbps）：%s" % stat("in_mbps", rs))
        L.append("  - RTT（ms）：%s；SRT 延遲設定 %s ms" % (stat("pub_rtt", rs, 0), fmt(lat_p)))
        for k, name in (("pub_loss", "掉包（之後可能補回）"), ("pub_retrans", "收到重傳"),
                        ("pub_drop", "丟棄（來不及補回，畫面或聲音會缺）"), ("ferr", "壞掉的影格")):
            s, n = tot(k, rs)
            L.append("  - %s：共 %d，%d 筆有" % (name, s, n))
        L.append("  - 接收緩衝（ms）：%s" % stat("pub_rbuf_ms", rs, 0))
        L.append("- 讀取端（%s → OBS）：%s" % (side, ", ".join(sorted({r["read_label"] for r in rs if r.get("read_label")})) or "—"))
        L.append("  - 送出的封包（每秒，含重傳）：%s" % stat("read_pps", rs, 0))
        L.append("  - RTT（ms）：%s；SRT 延遲設定 %s ms" % (stat("read_rtt", rs, 0), fmt(lat_r)))
        for k, name in (("read_loss", "掉包（OBS 回報，之後可能補回）"), ("read_retrans", "重傳"),
                        ("read_drop", "丟棄（來不及送，OBS 會缺）")):
            s, n = tot(k, rs)
            L.append("  - %s：共 %d，%d 筆有" % (name, s, n))
        L.append("  - 送出緩衝（ms）：%s" % stat("read_sbuf_ms", rs, 0))
    hub = [r["hub_ms"] for r in rows if r["hub_ok"] and isinstance(r.get("hub_ms"), (int, float))]
    L.append("")
    L.append("- hub API（家 ↔ VPS 這條路的探測）：%s；超過 1 秒 %d 次，失敗 %d 次。" % (
        "中位數 %d ms" % statistics.median(hub) if hub else "—", sum(1 for x in hub if x > 1000),
        sum(1 for r in rows if not r["hub_ok"])))

    def window(a, b):
        rs = [r for r in rows if a <= r["t"] <= b]
        u = [(r["t"], x) for r in rs for k, x in r["flags"] if k == "U"]
        d = [(r["t"], x) for r in rs for k, x in r["flags"] if k == "D"]
        h = [(r["t"], x) for r in rs for k, x in r["flags"] if k == "H"]
        lg = [(t, m) for t, m in logs if a <= t <= b]
        return rs, u, d, h, lg

    def verdict(rs, u, d, h, lg):
        lu = any("解碼錯誤" in m for _, m in lg)
        up, down = bool(u) or lu, bool(d)
        if not rs:
            return "這段時間沒有紀錄"
        if all(r["side"] == "?" for r in rs):
            return "VPS 狀態不明（hub 連不到）"
        if all(r["side"] in ("-", "?") for r in rs):
            return "這段時間沒有流"
        if up and down:
            return "兩段都有異常"
        if up:
            return "上傳（手機→VPS）"
        if down:
            return "下行（VPS→家）"
        if h:
            return "SRT 兩段都正常；只有 hub 探測異常（家↔VPS 或 DNS）"
        return "SRT 兩段都正常 → 看 OBS／電腦端"

    def short(items, n=3):
        if not items:
            return "—"
        seen, out = set(), []
        for t, x in items:
            k = re.sub(r"\d+", "N", x)
            if k in seen:
                continue
            seen.add(k)
            out.append("%s %s" % (tw(t), x))
        return "；".join(out[:n]) + ("…" if len(out) > n else "")

    wins = []
    if entries:
        L.append("")
        L.append("## OBS 停頓時間對照（前後 %d 秒）" % win)
        L.append("")
        L.append("- OBS 的時間加了 %+.2f 秒，換成 Pi 的時鐘（--pc-offset）。" % off)
        L.append("- 再扣掉 OBS 晚收到的時間（OBS 讀流的 SRT 延遲加單程），對到 VPS 那一端。每一秒的數字在 windows.md。")
        L.append("")
        L.append("| OBS 時間 | 對到 VPS 端（Pi 時鐘） | 上傳（手機→VPS） | 下行（VPS→家） | VPS log | 判斷 |")
        L.append("|---|---|---|---|---|---|")
        for a, b, label in entries:
            sh = obs_shift(rows, a)
            c, d = a - sh, b - sh
            rs, u, dn, h, lg = window(c - win, d + win)
            wins.append((label, c, d, sh))
            L.append("| %s | %s%s（扣 %.2f 秒） | %s | %s | %s | %s |" % (
                label, tw_ms(c), "–" + tw_ms(d) if d > c else "", sh, short(u), short(dn + h), short(lg, 2),
                verdict(rs, u, dn, h, lg)))

    # 自動找出的異常時段：相鄰 3 秒內的異常併成一段
    segs = []
    for r in rows:
        if not r["flags"]:
            continue
        if segs and r["t"] - segs[-1]["b"] <= 3:
            segs[-1]["b"] = r["t"]
            segs[-1]["f"].extend(r["flags"])
        else:
            segs.append({"a": r["t"], "b": r["t"], "f": list(r["flags"])})
    L.append("")
    L.append("## 自動找出的異常時段（%d 段）" % len(segs))
    if segs:
        L.append("")
        L.append("| 時間 | 秒數 | 哪一段 | 內容 |")
        L.append("|---|---|---|---|")
        name = {"U": "上傳", "D": "下行", "H": "hub", "E": "結束"}
        for sg in segs[:200]:
            kinds = sorted({k for k, _ in sg["f"]})
            uniq, keys = [], set()
            for _, x in sg["f"]:
                k = re.sub(r"\d+(\.\d+)?", "N", x)
                if k not in keys:
                    keys.add(k)
                    uniq.append(x)
            L.append("| %s%s | %d | %s | %s |" % (tw(sg["a"]), "–" + tw(sg["b"]) if sg["b"] > sg["a"] else "",
                                             int(sg["b"] - sg["a"]) + 1, "、".join(name[k] for k in kinds),
                                             "；".join(uniq[:4])))
        if len(segs) > 200:
            L.append("| … | | | 還有 %d 段，看 seconds.csv |" % (len(segs) - 200))
    L.append("")
    L.append("## 事件（events.log）")
    L.append("")
    for e in events[:300]:
        L.append("- " + e)
    conn_lines = [(t, m) for t, m in logs if "is reading from path" in m or "is publishing to path" in m
                  or "closed:" in m]
    if conn_lines:
        L.append("")
        L.append("## 對時用：VPS 上的連線時間（VPS 的時鐘，到毫秒）")
        L.append("")
        L.append("- PC 時鐘差 ≈ OBS 記的斷線時間 − 下面讀取端 closed 的時間 − 約 0.03 秒（單程加偵測）。"
                 "負的代表 PC 慢，`--pc-offset` 填它的相反數。")
        L.append("- 也可以直接拿 `w32tm /stripchart /computer:time.cloudflare.com /samples:5 /dataonly` 的值"
                 "（正的代表 PC 慢）當 `--pc-offset`。")
        L.append("")
        for t, m in conn_lines[:100]:
            L.append("- %s %s" % (tw_ms(t), m))
    if logs:
        L.append("")
        L.append("## VPS MediaMTX log（有流期間的重要行）")
        L.append("")
        for t, m in logs[:300]:
            L.append("- %s %s" % (tw_ms(t), m))
    L.append("")
    L.append("## seconds.csv 欄位")
    L.append("")
    L.append("- time：Pi 的時間（台灣，到毫秒）。side：流在哪裡（VPS／Pi／-；? 是 hub 連不到）。"
             "hub_ms：Pi 經 hub 問 VPS 花的時間。")
    L.append("- in_mbps：送進 MediaMTX 的碼率（SRT 依延遲排好之後）。out_mbps：MediaMTX 送給讀取端的碼率。"
             "frames_err：這一筆的壞影格。")
    L.append("- pub_*：推流端（手機→伺服器）。pps＝從網路收到的封包數（每秒，補送前），loss＝偵測到缺號（之後可能補回），"
             "retrans＝收到重傳，drop＝放棄的封包（畫面或聲音會缺），belated＝太晚到，nak＝伺服器要求重送的次數，"
             "rbuf＝接收緩衝，latency＝SRT 延遲設定，cap＝估計的線路容量。")
    L.append("- read_*：讀取端（伺服器→OBS）。pps＝送出的封包數（每秒，含重傳），loss＝OBS 回報缺號，retrans＝重送，"
             "drop＝來不及送而放棄（OBS 會缺），nak＝收到 OBS 的重送要求，sbuf＝送出緩衝（家裡那段塞住時會變大），"
             "flight＝已送出還沒確認的封包。")
    L.append("- loss／retrans／drop／nak 是這一筆的增加量，其他是當下的值。"
             "flags：U＝上傳、D＝下行、H＝hub 探測、E＝直播結束。")
    put(os.path.join(rd, "summary.md"), "\n".join(L) + "\n")

    if wins:
        WL = ["# 每個停頓前後的每秒數據：%s" % os.path.basename(rd), ""]
        WL.append("- 時間是 Pi 的時鐘。▶ 是對到 OBS 停頓的那幾秒（已加上 --pc-offset %+.2f 秒，"
                  "再扣掉 OBS 晚收到的時間）。" % off)
        WL.append("- 到達＝VPS 從網路收到的封包數（補送前）。收到＝送進 MediaMTX 的碼率（SRT 依延遲排好之後）。"
                  "上傳那段卡住時，到達會先掉，接收緩衝跟著變少；緩衝見底，收到才會掉。")
        WL.append("- 掉包、重傳、丟棄、壞影格是這一筆的增加量；接收緩衝、送出緩衝、RTT 是當下的值。")
        hdr = ("| 時間 | 流 | 到達 包/秒 | 收到 Mbps | 接收緩衝 ms | 掉包 | 重傳 | 丟棄 | 壞影格 | 推流 RTT | "
               "送出 包/秒 | 送出緩衝 ms | 下行掉包 | 下行重傳 | 下行丟棄 | 讀取 RTT | 旗標 |")
        for label, c, d, sh in wins:
            WL += ["", "## OBS %s → VPS 端 %s–%s（扣 %.2f 秒）" % (label, tw_ms(c), tw_ms(d), sh), "", hdr,
                   "|" + "---|" * 17]
            for r in rows:
                if not (c - win <= r["t"] <= d + win):
                    continue
                mark = "▶ " if c - 0.5 * STEP <= r["t"] <= d + 0.5 * STEP else ""
                WL.append("| %s%s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
                    mark, tw_ms(r["t"]), r["side"], fmt(r.get("pub_pps")), fmt(r.get("in_mbps"), 1),
                    fmt(r.get("pub_rbuf_ms")), fmt(r.get("pub_loss")), fmt(r.get("pub_retrans")),
                    fmt(r.get("pub_drop")), fmt(r.get("ferr")), fmt(r.get("pub_rtt"), 0), fmt(r.get("read_pps")),
                    fmt(r.get("read_sbuf_ms")), fmt(r.get("read_loss")), fmt(r.get("read_retrans")),
                    fmt(r.get("read_drop")), fmt(r.get("read_rtt"), 0), "；".join(x for _, x in r["flags"])))
        put(os.path.join(rd, "windows.md"), "\n".join(WL) + "\n")

    print("\n".join(L))
    print()
    print("寫好了：%s/summary.md、%s/seconds.csv%s（只有標籤，沒有 IP）" % (
        rd, rd, "、%s/windows.md" % rd if wins else ""))
    return 0


def _evtime(line, ref):
    m = re.match(r"^(\d\d):(\d\d):(\d\d)(?:\.\d+)? ", line)
    if not m:
        return -1
    d = datetime.fromtimestamp(ref, TW)
    x = d.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=int(m.group(3)), microsecond=0).timestamp()
    if x - ref > 43200:
        x -= 86400
    elif ref - x > 43200:
        x += 86400
    return x


def main(argv):
    if len(argv) < 2 or argv[1] not in ("start", "run", "status", "stop", "summary"):
        print(__doc__)
        return 2
    cmd = argv[1]
    if cmd == "start":
        return cmd_start()
    if cmd == "run":
        rd = argv[3] if len(argv) > 3 and argv[2] == "--dir" else None
        cmd_run(rd)
        return 0
    if cmd == "status":
        return cmd_status()
    if cmd == "stop":
        return cmd_stop()
    return cmd_summary(argv[2:])


if __name__ == "__main__":
    sys.exit(main(sys.argv))
