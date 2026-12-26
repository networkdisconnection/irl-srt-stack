#!/usr/bin/env python3
"""
IRL 方案 B 第 2 階段:VPS 上的 GPS 暫存服務(gps-relay)。只用 Python 標準函式庫。

  OwnTracks  → Caddy(gps.<DOMAIN>,Basic auth)→ POST /pub
  Pi 接收端  → Caddy(hub.<DOMAIN>,mTLS,CN=pi-gps)→ GET /export?since=<序號>、GET /health

  · 定位只放記憶體,最多 RETAIN_S 秒(預設 60 分鐘),不寫磁碟;容器本身是唯讀的
  · log 只記時間、端點、HTTP 狀態和序號,不記座標、不記來源位址
  · 只綁 127.0.0.1,一定要經過前面的 Caddy 才進得來
"""
import json
import math
import os
import re
import secrets
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

BIND        = os.environ.get("BIND", "127.0.0.1")
PORT        = int(os.environ.get("PORT", "9180"))
RETAIN_S    = int(os.environ.get("RETAIN_S", "3600"))     # 定位最多留幾秒
MAX_POINTS  = int(os.environ.get("MAX_POINTS", "20000"))  # 記憶體上限:就算一秒一筆,60 分鐘也才 3,600 筆
MAX_BODY    = 64000          # POST 主體上限(64 KB)。比 Caddy 的 request_body(64 KiB)小一點,
                             # 超過時由這裡回 413,不會變成 Caddy 截斷後的不完整主體
EXPORT_MAX  = 500                                          # /export 一次最多回幾筆
REQ_TIMEOUT = 20                                           # 單一連線最久撐幾秒

# 只留 Pi 接收端 ingest() 用得到的欄位;OwnTracks 送來的其他東西(SSID、地址等)一律不存
KEEP = ("_type", "lat", "lon", "acc", "vac", "vel", "alt", "batt", "tst", "cog", "tid")

# 一塊有多長:十六進位,後面可以接 ;擴充。不用 int() 直接轉:它也收 -1,read(-1) 會一直等到逾時
CHUNK = re.compile(rb"([0-9A-Fa-f]{1,8})[ \t]*(;[^\r\n]*)?\r?\n")

LOCK  = threading.Lock()
BUF   = deque()                     # (序號, 收到的時間, 定位)
STATE = {"seq": 0}
BOOT  = secrets.token_hex(8)        # 每次啟動都不同:Pi 看到它變了,就知道序號從頭算起


def log(msg):
    print(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), msg, flush=True)


def num(v):
    try:
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
    except OverflowError:                # 大到 float 裝不下的整數
        return False


def prune(now):
    while BUF and (now - BUF[0][1] > RETAIN_S or len(BUF) > MAX_POINTS):
        BUF.popleft()


def clean(p):
    """只留認得的欄位,而且只收簡單型別,不讓奇怪的巢狀結構佔記憶體。"""
    out = {}
    for k in KEEP:
        v = p.get(k)
        if num(v) or (isinstance(v, str) and len(v) <= 32):
            out[k] = v
    return out


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = REQ_TIMEOUT
    server_version = "gps-relay"
    sys_version = ""

    def log_message(self, *a):          # 內建的 access log 會記路徑和來源,不要
        pass

    def _send(self, code, body, note=""):
        if code >= 400:
            self.close_connection = True
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
        path = urlsplit(self.path).path
        label = path if path in ("/pub", "/export", "/health") else "(other)"
        log(f"{self.command} {label} {code}" + (f" {note}" if note else ""))

    def _body(self):
        """讀請求主體。Caddy 有時會用 chunked 轉過來(例如套了大小限制、或前端沒給長度),
        http.server 不會自己解 chunked,所以這裡兩種都處理。超過 MAX_BODY 丟 OverflowError。"""
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            buf = bytearray()
            while True:
                m = CHUNK.fullmatch(self.rfile.readline(1024))
                if not m:
                    raise ValueError("bad chunk size")
                size = int(m[1], 16)
                if size == 0:
                    while self.rfile.readline(1024) not in (b"\r\n", b"\n", b""):
                        pass                                  # 略過 trailer
                    return bytes(buf)
                if len(buf) + size > MAX_BODY:
                    raise OverflowError
                piece = self.rfile.read(size)
                if len(piece) < size or self.rfile.readline(3) not in (b"\r\n", b"\n"):
                    raise ValueError("bad chunk")
                buf += piece
        n = self.headers.get("Content-Length") or "0"
        if not n.isdecimal():
            raise ValueError("bad length")
        n = int(n)
        if n > MAX_BODY:
            raise OverflowError
        return self.rfile.read(n) if n else b""

    def do_POST(self):
        if urlsplit(self.path).path != "/pub":
            return self._send(404, b'{"error":"not found"}')
        try:
            raw = self._body()
        except OverflowError:
            return self._send(413, b'{"error":"too large"}')
        except ValueError:
            return self._send(400, b'{"error":"bad body"}')
        try:
            data = json.loads(raw or b"null")
        except ValueError:
            return self._send(400, b'{"error":"not json"}')
        items = data if isinstance(data, list) else [data]
        if not items or not all(isinstance(p, dict) and isinstance(p.get("_type"), str) for p in items):
            return self._send(400, b'{"error":"not owntracks"}')
        locs = [clean(p) for p in items
                if p.get("_type") == "location" and num(p.get("lat")) and num(p.get("lon"))]
        seqs = []
        if locs:
            now = time.time()
            with LOCK:
                for p in locs:
                    STATE["seq"] += 1
                    BUF.append((STATE["seq"], now, p))
                    seqs.append(STATE["seq"])
                prune(now)
        note = (f"seq={seqs[0]}" + (f"-{seqs[-1]}" if len(seqs) > 1 else "")) if seqs else "not stored"
        return self._send(200, b"[]", note)          # OwnTracks 收到陣列才算送達

    def do_GET(self):
        u = urlsplit(self.path)
        if u.path == "/health":
            with LOCK:
                prune(time.time())
                body = {"ok": True, "boot": BOOT, "latest": STATE["seq"], "points": len(BUF)}
            return self._send(200, json.dumps(body).encode())
        if u.path == "/export":
            try:
                since = int((parse_qs(u.query).get("since") or ["0"])[0])
            except ValueError:
                return self._send(400, b'{"error":"bad since"}')
            with LOCK:
                prune(time.time())
                pts = [{"seq": s, "p": p} for s, _, p in BUF if s > since][:EXPORT_MAX]
                latest = STATE["seq"]
            body = json.dumps({"boot": BOOT, "latest": latest, "points": pts}, separators=(",", ":")).encode()
            return self._send(200, body, f"since={since} n={len(pts)} latest={latest}")
        return self._send(404, b'{"error":"not found"}')


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if not isinstance(exc, (ConnectionError, TimeoutError, OSError)):
            log(f"[err] {type(exc).__name__}")


if __name__ == "__main__":
    log(f"gps-relay on {BIND}:{PORT}  retain={RETAIN_S}s  max_points={MAX_POINTS}  boot={BOOT}")
    Server((BIND, PORT), H).serve_forever()
