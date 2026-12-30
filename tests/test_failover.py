#!/usr/bin/env python3
"""Offline scenarios for pi/srt-failover/failover.py: fake clock, fake Cloudflare API, fake health checks.
Usage: python3 -I tests/test_failover.py [PATH_TO_FAILOVER_PY]   (default: the one in this repo)
Covers: a real VPS outage switches home; a Pi/home network outage (Cloudflare unreachable) never does,
also when the network comes back in the middle of the switch retries; after an outage a real VPS
failure still switches; trouble on the line between home and the VPS only (the VPS shows a sign of
life) does not switch for 3 minutes; how a sign of life is recognised, against real sockets.
Exit code 0 = all pass."""
import http.server
import importlib.util
import os
import socket
import sys
import tempfile
import threading
import time
import types

d = tempfile.mkdtemp()
os.environ.update(STATE_DIR=d, STATUS_FILE=os.path.join(d, "status.json"), VPS_IP="203.0.113.1", HOME_IP="203.0.113.2")
path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pi", "srt-failover", "failover.py")
spec = importlib.util.spec_from_file_location("fo", path)
fo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fo)
real_alive = fo.vps_alive       # setup() replaces it


class Clock:
    def __init__(self):
        self.t = 1000.0

    def monotonic(self):
        return self.t

    def time(self):
        return 1.8e9 + self.t

    def sleep(self, s):
        self.t += s


LOG = []


def setup(world):
    clk = Clock()
    fo.time = types.SimpleNamespace(monotonic=clk.monotonic, time=clk.time, sleep=clk.sleep)
    fo.log = lambda m: LOG.append("%7.0f %s" % (clk.t, m))
    rec = {"id": "r", "content": "203.0.113.1", "ttl": 60, "proxied": False}

    def get_record():
        if not world["net"]:
            raise fo.CFNetError("連不到 Cloudflare API（DNS 解析失敗）")
        return dict(rec)

    def set_record(rid, ip):
        if not world["net_at_set"]():
            raise fo.CFNetError("連不到 Cloudflare API（DNS 解析失敗）")
        rec["content"] = ip
        return dict(rec)

    fo.get_record, fo.set_record = get_record, set_record
    fo.check_vps = lambda: (True, "") if world["vps"]() else (False, "OSError")
    fo.check_home = lambda: (True, "")
    fo.vps_alive = lambda: world.get("alive", lambda: "")()
    for f in os.listdir(d):
        os.remove(os.path.join(d, f))
    c = fo.Controller()
    return clk, c, rec


def run(world, steps, clk, c):
    for _ in range(steps):
        world["tick"](clk.t)
        c.cycle()
        clk.t += 10


results = []


def check(name, cond):
    results.append((name, cond))
    print(("PASS " if cond else "FAIL ") + name)


# 1. Real VPS outage, internet fine: switch home after 3 failures.
w = {"net": True, "vps": lambda: False, "net_at_set": lambda: True, "tick": lambda t: None}
clk, c, rec = setup(w)
c.cycle(); clk.t += 10           # first cycle reads DNS (VPS ok first time? no: vps fails)
run(w, 4, clk, c)
check("VPS down, internet up -> home", rec["content"] == "203.0.113.2")

# 2. Cable pull: net and VPS down 5 min, then both back; VPS check lags 2 cycles. Never switch.
LOG.clear()
state = {"net": True, "lag": 0}
w = {"tick": None}
clk, c, rec = setup(w)
start = clk.t


def tick(t):
    off = start + 60 <= t < start + 360
    w["net"] = not off
    state["vps"] = (not off) and t >= start + 360 + 20   # VPS check recovers 2 cycles after the net


w.update(tick=tick, vps=lambda: state["vps"], net_at_set=lambda: w["net"])
w["net"] = True
state["vps"] = True
run(w, 120, clk, c)
check("cable pull (DNS cached at start) -> stays VPS", rec["content"] == "203.0.113.1")

# 3. Same, but the net comes back exactly during the switch retries (the T4b race).
LOG.clear()
clk, c, rec = setup(w)
start = clk.t
calls = {"n": 0}


def net_at_set():
    calls["n"] += 1
    return calls["n"] >= 2      # first PATCH fails (offline), a retry would succeed


w.update(net_at_set=net_at_set)
state["vps"] = True
run(w, 120, clk, c)
check("net back during the switch retries -> stays VPS", rec["content"] == "203.0.113.1")
check("one 不切到家裡 log line", sum("不切到家裡" in x for x in LOG) == 1)

# 4. After an offline spell, the VPS is really down: switch home after 3 fresh failures once DNS reads OK.
LOG.clear()
clk, c, rec = setup(w)
start = clk.t


def tick4(t):
    off = start + 60 <= t < start + 360
    w["net"] = not off
    state["vps"] = t < start + 60


w.update(tick=tick4, net_at_set=lambda: w["net"])
run(w, 60, clk, c)
check("offline then VPS really down -> home", rec["content"] == "203.0.113.2")
sw = [x for x in LOG if "切到家裡 WAN2" in x and "不切" not in x]
print("   switch log:", sw[:1])

# 5. Only the line between home and the VPS is down, for 2 minutes: never switch, say so once.
LOG.clear()
SIGN = "它的 SRT 埠有回應，影像的路是通的"
w = {"net": True, "net_at_set": lambda: True, "tick": lambda t: None, "alive": lambda: SIGN}
clk, c, rec = setup(w)
start = clk.t
w["vps"] = lambda: not (start + 60 <= clk.t < start + 180)
run(w, 60, clk, c)
check("line down 2 min, VPS alive -> stays VPS", rec["content"] == "203.0.113.1")
check("one 先不切換 log line with the reason", [SIGN in x for x in LOG if "先不切換" in x] == [True])

# 6. The same without an end: switch after 18 failures (3 minutes), not earlier.
LOG.clear()
clk, c, rec = setup(w)
w["vps"] = lambda: False
run(w, 17, clk, c)
check("17 failures, VPS alive -> stays VPS", rec["content"] == "203.0.113.1")
run(w, 1, clk, c)
check("18 failures, VPS alive -> home", rec["content"] == "203.0.113.2")

# 7. The sign of life ends (the VPS really dies): 3 failures from then on are enough.
LOG.clear()
clk, c, rec = setup(w)
start = clk.t
w["alive"] = lambda: SIGN if clk.t < start + 50 else ""
run(w, 7, clk, c)
check("no sign for 2 checks -> stays VPS", rec["content"] == "203.0.113.1")
run(w, 1, clk, c)
check("no sign for 3 checks -> home", rec["content"] == "203.0.113.2")
check("still one 先不切換 log line", sum("先不切換" in x for x in LOG) == 1)

# 8. A sign of life now and then keeps it (a line that loses most packets), up to the 3 minutes.
LOG.clear()
clk, c, rec = setup(w)
start = clk.t
w["alive"] = lambda: SIGN if int(clk.t - start) // 10 % 3 == 0 else ""
run(w, 17, clk, c)
check("a sign every third check -> stays VPS", rec["content"] == "203.0.113.1")

# While the internet at home is known to be down, nobody is asked: every question would wait for DNS.
LOG.clear()
asked = []
w2 = {"net": False, "net_at_set": lambda: False, "tick": lambda t: None, "vps": lambda: False, "alive": lambda: asked.append(1) or ""}
clk, c, rec = setup(w2)
run(w2, 30, clk, c)
check("internet at home down -> no questions, stays VPS", not asked and rec["content"] == "203.0.113.1")

# 9. What counts as a sign of life.
kept = fo.srt_answers, fo.vps_connects, fo.seen_elsewhere
for srt, direct, elsewhere, want in ((1, 0, 0, True), (1, 1, 1, True),      # the video gets through
                                     (0, 0, 1, True),                       # only the line from home
                                     (0, 1, 1, False),                      # reachable, but MediaMTX is down
                                     (0, 0, 0, False), (0, 1, 0, False)):   # the VPS is down
    fo.srt_answers, fo.vps_connects, fo.seen_elsewhere = [lambda x=x: bool(x) for x in (srt, direct, elsewhere)]
    check("srt %d, direct %d, elsewhere %d -> alive %s" % (srt, direct, elsewhere, want), bool(real_alive()) is want)
fo.srt_answers, fo.vps_connects, fo.seen_elsewhere = kept
fo.time, fo.VPS_IP, fo.ALIVE_TIMEOUT = time, "127.0.0.1", 0.6


# 10. The three questions themselves, against real sockets on this machine.
def srt_server(answer_from):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    s.settimeout(3)

    def serve():
        try:
            for n in range(1, 4):
                data, who = s.recvfrom(2048)
                if n >= answer_from:
                    s.sendto(data, who)
        except OSError:
            pass
    threading.Thread(target=serve, daemon=True).start()
    return s


for name, answer_from, want in (("the first", 1, True), ("the third", 3, True), ("no", 9, False)):
    s = srt_server(answer_from)
    fo.VPS_SRT_PORT, t0 = s.getsockname()[1], time.monotonic()
    got = fo.srt_answers()
    check("SRT port answers %s hello -> %s, in time" % (name, want), got is want and time.monotonic() - t0 < 1.5)
    s.close()
check("SRT port closed -> False", fo.srt_answers() is False)


class Page(http.server.BaseHTTPRequestHandler):
    code = 200

    def do_GET(self):
        self.send_response(Page.code)
        self.end_headers()

    def log_message(self, *a):
        pass


web = http.server.HTTPServer(("127.0.0.1", 0), Page)
threading.Thread(target=web.serve_forever, daemon=True).start()
fo.VPS_WEB_PORT = web.server_port
check("web port open -> True", fo.vps_connects() is True)
fo.VPS_ELSEWHERE_URL = "http://127.0.0.1:%d/healthz" % web.server_port
for code, want in ((200, True), (502, False), (530, False)):
    Page.code = code
    check("elsewhere HTTP %d -> %s" % (code, want), fo.seen_elsewhere() is want)
web.shutdown()
web.server_close()
check("web port closed -> False", fo.vps_connects() is False)
check("elsewhere unreachable -> False", fo.seen_elsewhere() is False)
fo.VPS_ELSEWHERE_URL = ""
check("elsewhere not set -> False", fo.seen_elsewhere() is False)
check("switch happened within 100 s after the net came back",
      bool(sw) and float(sw[0].split()[0]) <= start + 360 + 100)

print("\n".join(LOG[-6:]))
sys.exit(0 if all(r for _, r in results) else 1)
