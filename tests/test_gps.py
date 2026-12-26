#!/usr/bin/env python3
"""pi/gps/app.py: distance, order, privacy zones and who may read what, over real HTTP on 127.0.0.1.
Usage: python3 -I -B tests/test_gps.py [PATH_TO_APP_PY]   Exit code 0 = all pass."""
import base64
import contextlib
import http.client
import importlib.util
import io
import json
import os
import sys
import tempfile
import threading
import time

LAT, LON = STATION = 25.0478, 121.5170      # Taipei Main Station
M = 1 / 111195                              # one metre north, in degrees
tmp = tempfile.TemporaryDirectory()
os.environ.update(
    PUB_USER="u", PUB_PASS="p", POS_TOKEN="t", READ_TOKEN="", CORS_ORIGINS="http://192.168.1.10:8097",
    STATE_FILE=os.path.join(tmp.name, "state.json"), MTX_PATHS=",", UPSTREAM_URL="", MTX_VPS_URL="",
    PRIVACY_ZONES="%f,%f,200" % (LAT + 2000 * M, LON),
    TZ_OFFSET_HOURS=str(12 - time.gmtime().tm_hour))      # local time is always around noon: "today" cannot end during the test
path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pi", "gps", "app.py")
spec = importlib.util.spec_from_file_location("app", path)
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)
app.maybe_refresh_weather = lambda *a: None               # the only part that goes to the internet

srv = app.Server(("127.0.0.1", 0), app.H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
AUTH = {"Authorization": "Basic " + base64.b64encode(b"u:p").decode()}
results, errors = [], io.StringIO()


def check(name, cond, note=""):
    results.append(bool(cond))
    print("%s %s%s" % ("PASS" if cond else "FAIL", name, "" if cond else "  " + str(note)[:200]))


def ask(target, headers=None, method="GET", body=None, host="192.168.1.10:8098"):
    """host=None leaves the Host header out."""
    c = http.client.HTTPConnection(*srv.server_address, timeout=5)
    try:
        c.putrequest(method, target, skip_host=True)
        for k, v in ({"Host": host} if host else {}).items() | (headers or {}).items():
            c.putheader(k, v)
        if body is not None and not (headers or {}).get("Transfer-Encoding"):
            c.putheader("Content-Length", str(len(body)))
        c.endheaders(body)
        r = c.getresponse()
        data = r.read()
        return r.status, (json.loads(data) if data[:1] in (b"{", b"[") else data), r.headers
    finally:
        c.close()


T0 = int(time.time()) - 3000


def walk(sec, north=0.0, east=0.0, acc=5, **more):
    p = {"_type": "location", "lat": LAT + north * M, "lon": LON + east * M, "acc": acc, "tst": T0 + sec, "vel": 4, "batt": 88, **more}
    return ask("/pub", AUTH, "POST", json.dumps(p).encode())[0]


def gps():
    return ask("/gps")[1]


def view():
    return ask("/map")[1]


with contextlib.redirect_stderr(errors):
    check("before the first point there is no fix", gps()["has_fix"] is False and view()["has_fix"] is False)
    codes = [walk(s, north=s) for s in range(0, 120, 20)]                             # 100 m in 100 s
    d = gps()
    check("100 m walked are 0.1 km", codes == [200] * 6 and abs(d["session_km"] - 0.1) < 0.003 and abs(d["avg_kmh"] - 3.6) < 0.2, d)
    for i, (n, e) in enumerate([(103, 2), (98, -3), (101, 3), (97, 1), (104, -2), (100, 0)]):
        walk(120 + i * 20, north=n, east=e)
    check("standing still adds nothing", abs(gps()["session_km"] - 0.1) < 0.003, gps()["session_km"])
    before = view()
    walk(60, north=900)
    check("an older point changes nothing", (view()["lat"], gps()["session_km"]) == (before["lat"], d["session_km"]))
    walk(240, north=140, acc=80)
    check("an inaccurate point does not move the position", view()["lat"] == before["lat"])
    walk(300, north=160)
    walk(300, north=200)
    app.ingest_merged({"_type": "location", "lat": LAT + 260 * M, "lon": LON, "acc": 5, "tst": T0 + 300})
    km = gps()["session_km"]
    app.ingest_merged({"_type": "location", "lat": LAT + 220 * M, "lon": LON, "acc": 5, "tst": T0 + 320})
    check("the same point from two sources counts once", abs(gps()["session_km"] - km - 0.02) < 0.003, (km, gps()["session_km"]))
    walk(4000 + 86400, north=230)
    check("a time far in the future is replaced by the time of arrival", abs(gps()["ts"] - time.time()) < 5, gps()["ts"])

    app.STATE["ts"] = T0 + 400
    today = gps()["distance_km"]
    app.reset_session("test")
    d = gps()
    check("a new stream starts at 0 km, today's distance stays", (d["session_km"], d["distance_km"]) == (0, today) and today > 0.1, d)

    walk(500, north=1700)
    walk(520, north=1720)
    walk(600, north=1900)
    inside = view()
    check("inside a privacy zone the map gets no position, heading or track", inside["hidden"] is True
          and not {"lat", "lon", "track", "heading", "kmh", "acc"} & set(inside), inside)
    check("/gps never has coordinates", not {"lat", "lon"} & set(gps()) and gps()["has_fix"] is True)
    walk(900, north=2300)
    walk(920, north=2320)
    v = view()
    lats = [[round((p[1] - LAT) / M) for p in seg] for seg in v["track"]]
    check("after leaving it, the track has a gap there", v["hidden"] is False and lats == [[1700, 1720], [2300, 2320]], lats)

    for name, host, want in [("the address", "192.168.1.10:8098", 200), ("localhost", "localhost:8098", 200), ("an IPv6 address", "[::1]:8098", 200),
                             ("no Host header", None, 200), ("another domain", "evil.example:8098", 403), ("a name that starts like an address", "192.168.1.10.evil.example:8098", 403)]:
        got = [ask(p, host=host)[0] for p in ("/gps", "/map")]
        check("reading with %s in Host: %d" % (name, want), got == [want] * 2, got)
    check("/pos can be read by container name, with the token", [ask("/pos", h, host="gps:8098")[0] for h in ({"Authorization": "Bearer t"}, {}, {"Authorization": "Bearer x"})]
          == [200, 403, 403])
    check("/health answers under any name", ask("/health", host="gps:8098")[0] == 200)
    ok, bad = (ask("/gps", {"Origin": o})[2]["Access-Control-Allow-Origin"] for o in ("http://192.168.1.10:8097", "http://evil.example"))
    check("CORS only for the overlay pages", (ok, bad) == ("http://192.168.1.10:8097", None), (ok, bad))
    check("only private networks count as the LAN", [app.is_private(x) for x in ("192.168.1.5", "10.1.2.3", "172.20.0.1", "127.0.0.1", "203.0.113.9", "172.%d.0.1" % 32, "100.%d.0.1" % 64)]
          == [True] * 4 + [False] * 3)

    check("/pub needs the password", [ask("/pub", h, "POST", b"{}")[0] for h in ({}, {"Authorization": "Basic " + base64.b64encode(b"u:x").decode()})] == [401, 401])
    check("/pub refuses what is not JSON or too large", [ask("/pub", AUTH, "POST", b)[0] for b in (b"{", b" " * 65537)] == [400, 413])
    check("/pub never answers OK to a body it did not read", ask("/pub", {**AUTH, "Transfer-Encoding": "chunked"}, "POST", b"2\r\n{}\r\n0\r\n\r\n")[0] == 411)
    code = ask("/pub", AUTH, "POST", b'{"_type":"location","lat":1' + b"0" * 400 + b',"lon":2}')[0]
    check("a latitude too large for a float is ignored", code == 200 and view()["lat"] == v["lat"], code)

    app.save()
    with open(os.environ["STATE_FILE"]) as f:
        saved = json.load(f)
    check("the state file has no track", "track" not in json.dumps(saved).lower() and len(json.dumps(saved)) < 600, saved.keys())

check("the log has no coordinates", not any(x in errors.getvalue() for x in ("25.0", "121.5")), errors.getvalue())
print("%d/%d passed" % (sum(results), len(results)))
sys.exit(0 if all(results) else 1)
