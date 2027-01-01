#!/usr/bin/env python3
"""vps/gps-relay/relay.py over real HTTP on 127.0.0.1: what it accepts, refuses, keeps and logs.
Usage: python3 -I -B tests/test_gps_relay.py [PATH_TO_RELAY_PY]   Exit code 0 = all pass."""
import contextlib
import importlib.util
import io
import json
import os
import socket
import sys
import threading
import time

path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "vps", "gps-relay", "relay.py")
spec = importlib.util.spec_from_file_location("relay", path)
relay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(relay)

log = io.StringIO()
srv = relay.Server(("127.0.0.1", 0), relay.H)
srv.daemon_threads = False      # so that server_close() below waits for the requests
threading.Thread(target=srv.serve_forever, daemon=True).start()
results = []


def check(name, cond, note=""):
    results.append(bool(cond))
    sys.__stdout__.write("%s %s%s\n" % ("PASS" if cond else "FAIL", name, "" if cond else "  " + str(note)[:200]))


def send(raw, close=False):
    """Send bytes as they are; returns (status, body, seconds). Status 0 = no answer within 3 seconds."""
    t = time.monotonic()
    with socket.create_connection(srv.server_address, timeout=3) as s:
        s.sendall(raw)
        if close:
            s.shutdown(socket.SHUT_WR)
        got = b""
        with contextlib.suppress(OSError):
            while b"\r\n\r\n" not in got:
                more = s.recv(65536)
                if not more:
                    break
                got += more
            head, _, body = got.partition(b"\r\n\r\n")
            size = next((int(x.split(b":")[1]) for x in head.split(b"\r\n") if x.lower().startswith(b"content-length:")), 0)
            while len(body) < size:
                body += s.recv(65536)
            return int(head.split()[1]), body, time.monotonic() - t
    return 0, b"", time.monotonic() - t


def get(target):
    code, body, _ = send(b"GET %s HTTP/1.1\r\nHost: x\r\n\r\n" % target.encode())
    return code, json.loads(body)


def post(body, target="/pub"):
    return send(b"POST %s HTTP/1.1\r\nHost: x\r\nContent-Length: %d\r\n\r\n%s" % (target.encode(), len(body), body))


def chunked(rest, close=False):
    return send(b"POST /pub HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n" + rest, close)


def stored():
    return get("/health")[1]["latest"]


POINT = json.dumps({"_type": "location", "lat": 25.0478, "lon": 121.5170, "tst": 1800000000, "acc": 5, "SSID": "home-wifi"}).encode()

with contextlib.redirect_stdout(log):
    code, body, _ = post(POINT)
    check("a point with Content-Length is stored, OwnTracks gets an array", (code, body, stored()) == (200, b"[]", 1), (code, body))
    code, body, _ = chunked(b"%x\r\n%s\r\n%X;ext=1\r\n%s\r\n0\r\nX-Trailer: 1\r\n\r\n" % (10, POINT[:10], len(POINT) - 10, POINT[10:]))
    check("a chunked body in two pieces is stored", (code, stored()) == (200, 2), code)

    for name, size in [("-1", b"-1"), ("-5", b"-5"), ("0x10", b"0x10"), ("1_0", b"1_0"), ("+5", b"+5"), ("empty", b""), ("not hex", b"zz")]:
        code, _, took = chunked(size + b"\r\n" + POINT + b"\r\n0\r\n\r\n")
        check("chunk size %s is refused at once" % name, code == 400 and took < 1, "status %s after %.1f s" % (code, took))
    code, _, took = chunked(b"%x\r\n%s" % (len(POINT) + 50, POINT), close=True)
    check("a chunk that ends early is refused", code == 400 and took < 1, code)
    code, _, took = chunked(b"%x\r\n%sXX0\r\n\r\n" % (len(POINT), POINT))
    check("a chunk longer than it says is refused", code == 400 and took < 1, code)

    check("a body over the limit is refused (Content-Length)", post(b"x" * (relay.MAX_BODY + 1))[0] == 413)
    check("a body over the limit is refused (chunked)", chunked(b"%x\r\n" % (relay.MAX_BODY + 1))[0] == 413)
    for bad in (b"-1", b"abc", b"1_0", b"+3"):
        code, _, took = send(b"POST /pub HTTP/1.1\r\nHost: x\r\nContent-Length: " + bad + b"\r\n\r\n" + POINT)
        check("Content-Length %s is refused at once" % bad.decode(), code in (400, 413) and took < 1, "status %s after %.1f s" % (code, took))
    check("not JSON is refused", post(b"{")[0] == 400)
    check("JSON that is not from OwnTracks is refused", [post(x)[0] for x in (b"[]", b"3", b'{"lat":1}', b'[{"_type":1}]')] == [400] * 4)
    code = post(b'{"_type":"location","lat":1' + b"0" * 400 + b',"lon":2}')[0]
    check("a latitude too large for a float does not break the request", code == 200, code)
    check("none of that was stored", stored() == 2, stored())
    check("other paths do not exist", (get("/")[0], post(POINT, "/export")[0], get("/pub")[0]) == (404, 404, 404))

    code, d = get("/export?since=1")
    check("export returns only what is newer", code == 200 and [p["seq"] for p in d["points"]] == [2] and d["latest"] == 2, d)
    check("export keeps only the fields the Pi uses", "SSID" not in d["points"][0]["p"] and d["points"][0]["p"]["lat"] == 25.0478, d)
    check("a bad since is refused", get("/export?since=abc")[0] == 400)
    with relay.LOCK:
        relay.BUF[0] = (1, time.time() - relay.RETAIN_S - 1, relay.BUF[0][2])
    check("points past the retention time are gone", [p["seq"] for p in get("/export")[1]["points"]] == [2])
    # The relay answers first and writes its log line after that. Wait for the last line: the log is
    # complete then, and no thread writes to stdout any more while Python exits (it crashed on that).
    srv.shutdown()
    srv.server_close()

check("the log has no coordinates and no addresses", log.getvalue().count("POST /pub 200") >= 2
      and not any(x in log.getvalue() for x in ("25.0", "121.5", "127.0.0.1", "home-wifi")), log.getvalue())
print("%d/%d passed" % (sum(results), len(results)))
sys.exit(0 if all(results) else 1)
