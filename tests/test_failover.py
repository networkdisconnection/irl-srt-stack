#!/usr/bin/env python3
"""Offline scenarios for pi/srt-failover/failover.py: fake clock, fake Cloudflare API, fake health checks.
Usage: python3 -I tests/test_failover.py [PATH_TO_FAILOVER_PY]   (default: the one in this repo)
Covers: a real VPS outage switches home; a Pi/home network outage (Cloudflare unreachable) never does,
also when the network comes back in the middle of the switch retries; after an outage a real VPS
failure still switches. Exit code 0 = all pass."""
import importlib.util
import os
import sys
import tempfile
import types

d = tempfile.mkdtemp()
os.environ.update(STATE_DIR=d, STATUS_FILE=os.path.join(d, "status.json"), VPS_IP="203.0.113.1", HOME_IP="203.0.113.2")
path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pi", "srt-failover", "failover.py")
spec = importlib.util.spec_from_file_location("fo", path)
fo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fo)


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
check("switch happened within 100 s after the net came back",
      bool(sw) and float(sw[0].split()[0]) <= start + 360 + 100)

print("\n".join(LOG[-6:]))
sys.exit(0 if all(r for _, r in results) else 1)
