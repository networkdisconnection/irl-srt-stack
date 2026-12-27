#!/usr/bin/env python3
"""The whole stack, with the real pinned images, on a Docker network of its own: a "VPS" and a "Pi" that only reach each other.

    python3 -I -B tests/stack/stack.py [--keep]      exit code 0 = all pass, 77 = skipped (a tool is missing)

Real: every compose.yaml (image, user, read-only, capabilities, mounts), every config made by tools/render.py and setup.sh,
certificates made the way docs/setup.md says, SRT with passwords and passphrases, OwnTracks posts, the overlay pages in Chrome,
and the automatic switch to home and back.
Replaced: Let's Encrypt by a certificate made here, the Cloudflare API by fake_cloudflare.py, the waiting times of the switch.
Not started: cloudflared and Uptime Kuma (they need an account).
No host port is used and no running container is touched, so it can also run on the Pi itself. Needs docker, ffmpeg with SRT and
openssl; Chrome for the pages (left out without it, but not on GitHub)."""
import base64
import contextlib
import hashlib
import http.client
import json
import os
import re
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
ID = "irlci-%d" % os.getpid()
PC, PI, VPS = "10.213.77.1", "10.213.77.10", "10.213.77.20"          # .1 is this machine: the PC and the phone
ALPINE = re.search(r"^ALPINE_IMG=(\S+)", (ROOT / "tools/ci/run.sh").read_text(), re.M)[1]
CHROME = os.environ.get("CHROME_BIN", next(filter(None, map(shutil.which, ("google-chrome", "chromium"))), ""))       # empty: leave the pages out
STACKS = [("vps", "mediamtx"), ("vps", "caddy"), ("vps", "gps-relay"), ("pi", "mediamtx"), ("pi", "overlay"), ("pi", "gps"), ("pi", "srt-failover")]
LAT, LON = STATION = 25.0478, 121.5170
results, phones, t_start = [], [], time.monotonic()


def check(name, cond, note=""):
    results.append((bool(cond), name))
    print("%s %s%s" % ("PASS" if cond else "FAIL", name, "" if cond else "\n     " + str(note)[:600]), flush=True)
    return bool(cond)


def part(name):
    print("-- %s (%.0f s)" % (name, time.monotonic() - t_start), flush=True)


def run(*cmd, timeout=120, ok=True, **kw):
    p = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, timeout=timeout, **kw)
    if ok and p.returncode:
        sys.exit("%s failed (%d):\n%s%s" % (" ".join(map(str, cmd))[:300], p.returncode, p.stdout[-1500:], p.stderr[-1500:]))
    return p


def docker(*a, **kw):
    return run("docker", *a, **kw).stdout.strip()


def until(cond, seconds, pause=0.25):
    """Seconds until cond() is true, or None."""
    t = time.monotonic()
    while time.monotonic() - t < seconds:
        with contextlib.suppress(OSError, ValueError, KeyError, http.client.HTTPException):
            if cond():
                return time.monotonic() - t
        time.sleep(pause)
    return None


# ── requests, the way the phone, the PC and the Pi send them ─────────────────
def http_get(host, port, path, method="GET", headers=None, body=None):
    c = http.client.HTTPConnection(host, port, timeout=6)
    try:
        c.request(method, path, body, headers or {})
        r = c.getresponse()
        return r.status, r.read(), r.headers
    finally:
        c.close()


def as_json(*a, **kw):
    code, body, _ = http_get(*a, **kw)
    return json.loads(body) if code == 200 else {}


def https(name, path, cert=None, method="GET", headers=None, body=None):
    """Status and body from the VPS's Caddy, or (0, why) when it hangs up on us. cert: which client certificate to show.
    A server certificate we do not trust is not "refused": that stops the test."""
    ctx = ssl.create_default_context(cafile=W / "public-ca.crt")
    if cert:
        ctx.load_cert_chain(W / "certs" / (cert + ".crt"), W / "certs" / (cert + ".key"))
    c = http.client.HTTPConnection(name, timeout=6)
    try:
        c.sock = ctx.wrap_socket(socket.create_connection((VPS, 443), 6), server_hostname=name)
        c.request(method, path, body, headers or {})
        r = c.getresponse()
        return r.status, r.read(), r.headers
    except ssl.SSLCertVerificationError:
        raise
    except (ssl.SSLError, ConnectionError, http.client.RemoteDisconnected) as e:
        return 0, str(e), {}
    finally:
        c.close()


def srt(ip, action, user, password, passphrase, path="irl"):
    return "srt://%s:8890?streamid=%s:%s:%s:%s%s" % (ip, action, path, user, password, "&passphrase=" + passphrase if passphrase else "")


def phone(url):
    """Starts sending the test picture, the way Moblin does."""
    p = subprocess.Popen(["ffmpeg", "-hide_banner", "-loglevel", "error", "-re", "-stream_loop", "-1", "-i", str(W / "test.ts"),
                          "-c", "copy", "-f", "mpegts", url + "&pkt_size=1316"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    phones.append(p)
    return p


def refused(url):
    p = phone(url)
    try:
        return p.wait(8) != 0
    except subprocess.TimeoutExpired:
        return False
    finally:
        p.kill()


def watch(url):
    p = run("ffprobe", "-v", "error", "-show_entries", "stream=codec_name,width,height", "-of", "csv=p=0", url, timeout=20, ok=False)
    return p.stdout.split()


# ── building it ──────────────────────────────────────────────────────────────
def certificates():
    """The private CA and client certificates with the commands and files of docs/setup.md 3.3; the public one stands in for Let's Encrypt."""
    d = W / "certs"
    d.mkdir()
    for f in ("ca.cnf", "client.ext"):
        shutil.copy(ROOT / "pi/cert-renew/ca" / f, d)
    (d / "server.ext").write_text((d / "client.ext").read_text().replace("clientAuth", "serverAuth") + "subjectAltName = DNS:hub.example.com,DNS:gps.example.com\n")
    run("sh", "-ec", """
        key() { openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$1.key"; }
        sign() { key "$1"; openssl req -new -key "$1.key" -subj "/CN=$1" -out "$1.csr"
                 openssl x509 -req -in "$1.csr" -CA "$2.crt" -CAkey "$2.key" -set_serial "0x$(openssl rand -hex 16)" -days 2 -sha256 -extfile "$3" -out "$1.crt"; }
        key ca; openssl req -x509 -new -key ca.key -config ca.cnf -days 2 -sha256 -out ca.crt
        key public; openssl req -x509 -new -key public.key -subj /CN=ci-public -addext keyUsage=critical,keyCertSign -days 2 -sha256 -out public.crt
        for n in pi-hub-client pi-gps somebody; do sign "$n" ca client.ext; done
        sign server public server.ext
        key stranger; openssl req -x509 -new -key stranger.key -subj /CN=pi-hub-client -days 2 -out stranger.crt""", cwd=d)
    shutil.copy(d / "public.crt", W / "public-ca.crt")


def settings():
    env = dict(x.split("=", 1) for x in (ROOT / "tools/ci/ci.env").read_text().splitlines() if x and x[0] != "#")
    b64 = lambda s: base64.b64encode(hashlib.sha256(s.encode()).digest()).decode()
    env.update(PI_IP=PI, LAN_CIDR="10.213.77.0/28", DNS_RESOLVER="127.0.0.11", VPS_PUBLIC_IP=VPS, HOME_WAN2_IP=PI, POS_TOKEN="ci-pos-token",
               PRIVACY_ZONES="%f,%f,300" % (LAT + 0.02, LON), PUBLISH_USER_HASH=b64("moblin"), PUBLISH_PASSWORD_HASH=b64(SECRET["MOBLIN_PASS"]),
               PUBLISH_PASSPHRASE=SECRET["PUBLISH_PASSPHRASE"])
    f = W / "irl.env"
    f.write_text("".join("%s=%s\n" % kv for kv in env.items()))
    return env, f


def as_root(script):
    """Runs a script as root on the temporary folder: owners and modes like in production, whoever runs the test."""
    return docker("run", "--rm", "-v", "%s:/w" % W, "-w", "/w", "--label", "irlci=" + ID, ALPINE, "sh", "-ec", script, timeout=180)


def render(env_file, *stacks):
    for host, name in stacks:
        run(sys.executable, "-I", "-B", ROOT / "tools/render.py", env_file, ROOT / host / name, W / host / name)
        shutil.copy(env_file, W / host / name / ".env")


def override(host, name, extra=""):
    """compose.yaml stays as it is; only the network, the name and what `extra` adds are different."""
    (W / host / name / "ci.yaml").write_text(
        "services:\n  %s:\n    container_name: %s-%s-%s\n    network_mode: container:%s-%s\n    restart: \"no\"\n    labels: {irlci: %s}\n%s"
        % (name, ID, host, name, ID, host, ID, extra))


def up(stack):
    host, name = stack
    d = W / host / name
    return run("docker", "compose", "-p", "%s-%s-%s" % (ID, host, name), "--project-directory", d, "-f", d / "compose.yaml", "-f", d / "ci.yaml",
               "up", "-d", "--build", "--quiet-pull", timeout=300, ok=False)


def images():
    out = [ALPINE]
    for host, name in STACKS:
        d = ROOT / host / name
        out += re.findall(r"^\s*(?:image:|FROM)\s*(\S+)", (d / ("Dockerfile" if (d / "Dockerfile").exists() else "compose.yaml")).read_text(), re.M)
    return sorted(set(out))


def fetch(image):
    if docker("image", "inspect", "-f", "{{.Id}}", image, ok=False) == "":
        docker("pull", "-q", image, timeout=600)


def test_picture():
    run("ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30", "-f", "lavfi", "-i", "sine=440:sample_rate=48000",
        "-t", "4", "-c:v", "libx264", "-preset", "ultrafast", "-bf", "0", "-g", "30", "-b:v", "400k", "-pix_fmt", "yuv420p", "-c:a", "aac", "-f", "mpegts", W / "test.ts")


def vps_mediamtx():
    """setup.sh makes the passwords, the way docs/setup.md says; the others need them. Returns handoff.env as a dict."""
    first = W / "first.env"
    first.write_text((ROOT / "tools/ci/ci.env").read_text())
    render(first, ("vps", "mediamtx"))
    out = as_root("apk add -q --no-cache openssl; cd vps/mediamtx; sh setup.sh >/dev/null; cat secrets/handoff.env")
    return dict(x.split("=", 1) for x in out.splitlines())


def caddy_password():
    img = re.search(r"image: (caddy:\S+)", (ROOT / "vps/caddy/compose.yaml").read_text())[1]
    return docker("run", "--rm", "-i", "--network", "none", img, "caddy", "hash-password", "--algorithm", "bcrypt", input="ci-owntracks")


def build():
    global SECRET, ENV
    part("images")
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(fetch, images()))
        part("files and certificates")
        jobs = [pool.submit(f) for f in (vps_mediamtx, caddy_password, certificates, test_picture, start_hosts)]
        SECRET, hashed = [j.result() for j in jobs][:2]
    ENV, env_file = settings()
    shutil.copy(env_file, W / "vps/mediamtx/.env")
    render(env_file, *[s for s in STACKS if s != ("vps", "mediamtx")])

    caddy = W / "vps/caddy"
    text, n = re.subn(r"tls \{\n\t\tissuer acme \{\n\t\t\tdisable_http_challenge\n\t\t\}\n", "tls /ci/server.crt /ci/server.key {\n", (caddy / "Caddyfile").read_text())
    if n != 2:
        sys.exit("the Caddyfile has %d ACME blocks, this test expects 2" % n)
    (caddy / "Caddyfile").write_text(text)
    (caddy / "gps-pub-auth.caddy").write_text("basic_auth {\n\towntracks %s\n}\n" % hashed)
    for d, files in ((caddy / "mtls", ["ca.crt"]), (caddy / "ci", ["server.crt", "server.key"]), (W / "pi/overlay/mtls", ["pi-hub-client.crt", "pi-hub-client.key"]),
                     (W / "pi/gps/mtls", ["pi-gps.crt", "pi-gps.key"])):
        d.mkdir()
        for f in files:
            shutil.copy(W / "certs" / f, d)
    pmtiles(W / "pi/overlay/html/tiles/taipei.pmtiles")
    (W / "pi/srt-failover/cf-token").write_text("ci-cf-token\n")
    (W / "pi/srt-failover/zone-id").write_text("0" * 32 + "\n")
    for name in ("overlay", "gps"):
        shutil.copy(W / "public-ca.crt", W / "pi" / name / "ci-ca.crt")
    override("vps", "mediamtx")
    override("vps", "gps-relay")
    override("vps", "caddy", "    volumes: [\"%s/vps/mediamtx/secrets/mtx-api-basic:/run/secrets/mtx-api-basic:ro\", \"./ci:/ci:ro\"]\n" % W)
    override("pi", "mediamtx")
    override("pi", "overlay", "    volumes: [\"./ci-ca.crt:/etc/ssl/certs/ca-certificates.crt:ro\"]\n")
    override("pi", "gps", "    ports: !reset []\n    environment: {SSL_CERT_FILE: /ci-ca.crt, STATS_EVERY: \"1\", UPSTREAM_EVERY: \"1\"}\n    volumes: [\"./ci-ca.crt:/ci-ca.crt:ro\"]\n")
    override("pi", "srt-failover", "    environment: {CF_API: \"http://127.0.0.1:18080/client/v4\", INTERVAL: \"1\", RECOVER: \"4\", MIN_GAP: \"1\", DNS_REFRESH: \"2\"}\n")
    as_root("""
        chown -R 0:0 vps/caddy; chmod 600 vps/caddy/gps-pub-auth.caddy vps/caddy/ci/server.key
        chown 65534:65534 pi/mediamtx/mediamtx.yml; chown 0:10101 pi/overlay/mtls/*.key pi/gps/mtls/*.key; chmod 640 pi/overlay/mtls/*.key pi/gps/mtls/*.key
        install -d -m 700 -o 10102 -g 10102 pi/gps/data; install -d -m 700 -o 10103 -g 10103 pi/srt-failover/state
        chown 10103:10103 pi/srt-failover/cf-token pi/srt-failover/zone-id; chmod 600 pi/srt-failover/cf-token pi/srt-failover/zone-id""")

    part("starting it")
    with ThreadPoolExecutor(len(STACKS)) as pool:
        for (host, name), p in zip(STACKS, pool.map(up, STACKS)):
            if p.returncode:
                sys.exit("%s/%s does not start:\n%s" % (host, name, p.stderr[-2000:]))


def start_hosts():
    """The two machines: containers that do nothing but own an address. The services join their network, like network_mode: host."""
    docker("network", "create", "--internal", "--subnet", "10.213.77.0/24", "--label", "irlci=" + ID, ID)
    for host, ip, names in (("vps", VPS, ("hub.example.com", "gps.example.com")), ("pi", PI, ())):
        docker("run", "-d", "--name", "%s-%s" % (ID, host), "--label", "irlci=" + ID, "--network", ID, "--ip", ip,
               *[x for n in names for x in ("--network-alias", n)], "--init", ALPINE, "sleep", "3600")
    python = re.search(r"image: (python:\S+)", (ROOT / "pi/srt-failover/compose.yaml").read_text())[1]
    docker("run", "-d", "--name", ID + "-cf", "--label", "irlci=" + ID, "--network", "container:%s-pi" % ID, "-v", "%s:/f.py:ro" % (HERE / "fake_cloudflare.py"),
           "--init", python, "python3", "-I", "-B", "/f.py", "0" * 32, "srt.example.com", "ci-cf-token", VPS)


def pmtiles(path):
    """A map archive with one tile: an empty one at zoom 0. Enough for the map to load; the roads are not tested."""
    root = bytes([1, 0, 1, 2, 1])                                    # one entry: tile 0, run 1, two bytes at offset 0
    meta, tile = b"{}", b"\x1a\x00"                                  # a layer without anything in it is dropped by the reader
    head = b"PMTiles\x03" + b"".join(n.to_bytes(8, "little") for n in (127, len(root), 127 + len(root), len(meta), 0, 0, 127 + len(root) + len(meta), len(tile), 1, 1, 1))
    head += bytes([1, 1, 1, 1, 0, 15]) + b"".join(round(v * 1e7).to_bytes(4, "little", signed=True) for v in (121.45, 24.96, 121.67, 25.13))
    head += bytes([12]) + b"".join(round(v * 1e7).to_bytes(4, "little", signed=True) for v in (LON, LAT))
    path.write_bytes(head.ljust(127, b"\0") + root + meta + tile)


# ── the tests ────────────────────────────────────────────────────────────────
def names():
    return ["%s-%s-%s" % (ID, h, n) for h, n in STACKS]


def logs(name):
    p = run("docker", "logs", name, ok=False)
    return p.stdout + p.stderr


def test_started():
    part("containers")
    waited = until(lambda: http_get(PI, 8096, "/health")[1] == b"ok" and http_get(PI, 8098, "/health")[0] == 200, 30)
    check("the Pi reaches the VPS's MediaMTX through nginx, mTLS and Caddy", waited is not None, http_get(PI, 8096, "/health")[:2])
    bad = []
    for name, c in zip(names(), json.loads(docker("inspect", *names()))):
        h = c["HostConfig"]
        if not (c["State"]["Running"] and h["ReadonlyRootfs"] and h["CapDrop"] == ["ALL"] and "no-new-privileges:true" in (h["SecurityOpt"] or []) and not h["Privileged"]):
            bad.append((name, c["State"]["Status"], h["ReadonlyRootfs"], h["CapDrop"], h["SecurityOpt"]))
        if c["Config"]["User"].split(":")[0] in ("", "0", "root") and not name.endswith("-caddy"):
            bad.append((name, "runs as root"))
    check("every container runs, read-only and without privileges", not bad, bad)
    noise = {n: [x for x in logs(n).splitlines() if re.search(r"\bERR\b|\bWAR\b|\berror\b|\[emerg\]|Traceback", x)] for n in names() if "mediamtx" in n or "caddy" in n}
    check("MediaMTX and Caddy accept their settings without a complaint", not any(noise.values()), noise)
    check("the API of both MediaMTX listens only on 127.0.0.1", all(socket.socket().connect_ex((ip, 9997)) for ip in (VPS, PI)))


def test_srt():
    part("SRT")
    pw, pub, read = SECRET["MOBLIN_PASS"], SECRET["PUBLISH_PASSPHRASE"], SECRET["READ_PASSPHRASE"]
    cases = {"a wrong password": srt(VPS, "publish", "moblin", "x" * 32, pub), "a wrong passphrase": srt(VPS, "publish", "moblin", pw, "y" * 40),
             "no passphrase": srt(VPS, "publish", "moblin", pw, ""), "the reader's account": srt(VPS, "publish", "obs", SECRET["OBS_PASS"], pub),
             "another path": srt(VPS, "publish", "moblin", pw, pub, "other")}
    with ThreadPoolExecutor(len(cases)) as pool:
        for name, r in zip(cases, pool.map(refused, cases.values())):
            check("sending with %s is refused" % name, r)
    phone(srt(VPS, "publish", "moblin", pw, pub))
    took = until(lambda: as_json(PI, 8096, "/v3/paths/get/irl").get("ready"), 15)
    check("the phone's stream arrives, NOALBS sees it", took is not None, as_json(PI, 8096, "/v3/paths/get/irl"))
    cases = {"the right account": (srt(VPS, "read", "obs", SECRET["OBS_PASS"], read), ["h264,320,180", "aac"]),
             "a wrong password": (srt(VPS, "read", "obs", "x" * 32, read), []), "a wrong passphrase": (srt(VPS, "read", "obs", SECRET["OBS_PASS"], pub), []),
             "the phone's account": (srt(VPS, "read", "moblin", pw, read), [])}
    with ThreadPoolExecutor(len(cases)) as pool:
        for (name, (_, want)), got in zip(cases.items(), pool.map(lambda c: watch(c[0]), cases.values())):
            check("OBS with %s: %s" % (name, "gets picture and sound" if want else "gets nothing"), sorted(set(got)) == sorted(want), got)
    p = as_json(PI, 8096, "/v3/paths/get/irl")
    c = as_json(PI, 8096, "/v3/srtconns/get/" + p["source"]["id"]) if p.get("source") else {}
    need = {"path": {"ready", "readyTime", "source", "tracks2", "inboundBytes", "bytesReceived"} - set(p),
            "connection": {"created", "msRTT", "msReceiveTsbPdDelay", "mbpsReceiveRate", "packetsReceivedUnique", "packetsReceivedLoss", "packetsReceivedDrop"} - set(c)}
    check("MediaMTX still has every field that NOALBS and the delay overlay read", p.get("source", {}).get("type") == "srtConn" and not any(need.values()), need)


def test_hub():
    part("hub and gps on the VPS")
    want = {None: (0, 0, 0, 0, 0), "stranger": (0, 0, 0, 0, 0), "somebody": (404, 404, 404, 404, 404), "pi-hub-client": (200, 200, 404, 404, 404), "pi-gps": (404, 200, 200, 404, 404)}
    paths = ("/v3/paths/get/irl", "/health", "/export?since=0", "/v3/config/global/get", "/v3/paths/list")
    for cert, codes in want.items():
        got = tuple(https("hub.example.com", p, cert)[0] for p in paths)
        check("hub, %s: %s" % ({None: "no certificate", "stranger": "a certificate from another CA"}.get(cert, "certificate CN=%s" % cert), "refused" if not any(codes) else "only what it may read"),
              got == codes, got)
    why = [str(https("hub.example.com", "/health", c)[1]) for c in (None, "stranger")]
    check("it is the certificate that hub asks for", "CERTIFICATE_REQUIRED" in why[0].upper().replace(" ", "_") and "CA" in why[1].upper(), why)
    check("hub never takes anything but GET", https("hub.example.com", "/v3/paths/get/irl", "pi-hub-client", "POST")[0] == 404)
    auth = {"Authorization": "Basic " + base64.b64encode(b"owntracks:ci-owntracks").decode()}
    bad = {"Authorization": "Basic " + base64.b64encode(b"owntracks:wrong").decode()}
    got = [https("gps.example.com", p, None, m, h, b)[0] for p, m, h, b in
           (("/pub", "POST", {}, b"{}"), ("/pub", "POST", bad, b"{}"), ("/pub", "GET", auth, None), ("/export", "GET", auth, None), ("/", "GET", {}, None), ("/pub", "POST", auth, b"x" * 70000))]
    check("gps takes only OwnTracks posts with the password", got == [401, 401, 404, 404, 404, 413], got)
    check("gps tells browsers to stay on HTTPS", "max-age=" in (https("gps.example.com", "/")[2].get("Strict-Transport-Security") or ""))


def point(north=0.0, age=0, **more):
    p = {"_type": "location", "lat": LAT + north, "lon": LON, "acc": 5, "vel": 4, "batt": 88, "cog": 90, "tst": int(time.time()) - age, **more}
    auth = {"Authorization": "Basic " + base64.b64encode(b"owntracks:ci-owntracks").decode()}
    return https("gps.example.com", "/pub", None, "POST", auth, json.dumps(p).encode())


def test_gps():
    part("GPS")
    code, body, _ = point(0, 40)
    point(0.0004, 5)
    check("OwnTracks gets its answer from the VPS", (code, body) == (200, b"[]"), (code, body))
    took = until(lambda: as_json(PI, 8098, "/map").get("lat") == round(LAT + 0.0004, 5), 12)
    m, g = as_json(PI, 8098, "/map"), as_json(PI, 8098, "/gps")
    check("the Pi pulls the points through the hub", took is not None and g["has_fix"] and abs(g["session_km"] - 0.044) < 0.003 and g["batt"] == 88, (m, g))
    check("a page of another domain cannot read the position", http_get(PI, 8098, "/map", headers={"Host": "evil.example:8098"})[0] == 403)
    pos = [http_get(PI, 8098, "/pos", headers=h)[0] for h in ({}, {"Authorization": "Bearer ci-pos-token"})]
    check("/pos needs its token", pos == [403, 200], pos)


def test_gateway():
    part("overlay gateway")
    pages = ["/irl-telemetry.html", "/obs-delay-overlay.html", "/leave-scene.html", "/gps-map.html", "/map/gps-map.js", "/map/maplibre-gl.mjs", "/map/style.json", "/tiles/regions.json"]
    got = {p: http_get(PI, 8097, p) for p in pages}
    bad = {p: (r[0], r[2]["Content-Type"]) for p, r in got.items() if r[0] != 200 or not r[2]["Content-Type"].startswith({"html": "text/html", "json": "application/json"}.get(p.rsplit(".", 1)[1], "text/javascript"))}
    check("every page and script is served with the right type", not bad, bad)
    code, body, h = http_get(PI, 8097, "/tiles/taipei.pmtiles", headers={"Range": "bytes=0-6"})
    check("map data can be read in pieces", (code, body) == (206, b"PMTiles"), (code, body))
    codes = [http_get(PI, port, p, m)[0] for port, p, m in ((8097, "/", "GET"), (8097, "/map/", "GET"), (8097, "/v3/config/global/get", "GET"), (8097, "/v3/paths/list", "GET"),
             (8097, "/v3/paths/get/irl", "POST"), (8096, "/v3/srtconns/kick/x", "POST"), (8097, "/vps/v3/paths/get/irl", "GET"), (8097, "/v3/paths/get/irl", "GET"))]
    check("the gateway shows two things of MediaMTX and nothing else", codes == [404, 404, 404, 404, 403, 404, 200, 200], codes)
    codes = [http_get(PI, port, p, headers={"Host": "evil.example:%d" % port})[0] for port, p in ((8097, "/irl-telemetry.html"), (8097, "/v3/paths/get/irl"), (8096, "/v3/paths/get/irl"), (8096, "/health"))]
    check("a page of another domain cannot read the overlay or the gateway", codes == [403] * 4, codes)
    outside = docker("exec", ID + "-vps", "sh", "-c", "for u in 8096/health 8097/irl-telemetry.html 8097/v3/paths/get/irl; do wget -q -O /dev/null http://%s:$u && echo open || echo refused; done" % PI, ok=False)
    check("outside LAN_CIDR nothing of it can be read", outside.split() == ["refused"] * 3, outside)


class Browser:
    """Chrome over its debugging pipe (messages on file descriptors 3 and 4). Every page is a window of its own and runs in real time, like in OBS."""

    def __init__(self):
        self.replies, self.errors, self.pages, self.n = {}, {}, {}, 0
        self.process = subprocess.Popen(
            ["sh", "-c", 'exec "$0" "$@" 3<&0 4>&1 1>&2', CHROME, "--headless=new", "--remote-debugging-pipe", "--no-sandbox", "--disable-dev-shm-usage",
             "--user-data-dir=%s" % (W / "chrome"), "--no-first-run", "--disable-background-networking", "--disable-background-timer-throttling",
             "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows", "--ignore-gpu-blocklist", "--enable-unsafe-swiftshader"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        phones.append(self.process)
        threading.Thread(target=self.listen, daemon=True).start()

    def listen(self):
        rest = b""
        while data := os.read(self.process.stdout.fileno(), 1 << 16):
            *messages, rest = (rest + data).split(b"\0")
            for m in map(json.loads, messages):
                p = m.get("params", {})
                if "id" in m:
                    self.replies[m["id"]] = m
                elif m["method"] == "Runtime.exceptionThrown":
                    self.errors[m["sessionId"]].append(p["exceptionDetails"].get("exception", {}).get("description") or p["exceptionDetails"]["text"])
                elif m["method"] == "Runtime.consoleAPICalled" and p["type"] in ("error", "warning", "assert"):
                    self.errors[m["sessionId"]].append(" ".join(str(a.get("value", a.get("description"))) for a in p["args"]))
                elif m["method"] == "Log.entryAdded" and p["entry"]["level"] == "error" and p["entry"]["source"] != "network":      # such as what the CSP blocked
                    self.errors[m["sessionId"]].append(p["entry"]["text"] + " " + p["entry"].get("url", ""))

    def call(self, method, session=None, **params):
        self.n += 1
        n = self.n
        self.process.stdin.write(json.dumps({"id": n, "method": method, "params": params, **({"sessionId": session} if session else {})}).encode() + b"\0")
        self.process.stdin.flush()
        if until(lambda: n in self.replies, 30, 0.02) is None:
            sys.exit("Chrome does not answer: " + method)
        return self.replies[n].get("result", {})

    def open(self, name):
        target = self.call("Target.createTarget", url="about:blank", newWindow=True, width=1920, height=1080)["targetId"]
        self.pages[name] = s = self.call("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
        self.errors[s] = []
        for domain in ("Runtime", "Log", "Page"):
            self.call(domain + ".enable", s)
        self.call("Page.navigate", s, url="http://%s:8097/%s" % (PI, name))

    def read(self, name, *ids):
        """The text of these elements; None for one that is not there."""
        js = "JSON.stringify(%s.map(i => { const e = document.getElementById(i); return e && e.textContent.trim(); }))" % json.dumps(ids)
        return json.loads(self.call("Runtime.evaluate", self.pages[name], expression=js)["result"]["value"])

    def shows(self, name, ids, cond, seconds=40):
        """Waits until the page shows it. Returns (whether, what it shows)."""
        ok = until(lambda: cond(*self.read(name, *ids)), seconds) is not None
        return ok, dict(zip(ids, self.read(name, *ids)))


BROWSER = None
PAGES = ("irl-telemetry.html", "obs-delay-overlay.html", "leave-scene.html", "gps-map.html")


def open_pages():
    """Before anything is sent, like in OBS. By the time the pages are tested, the map has loaded."""
    global BROWSER
    if CHROME:
        BROWSER = Browser()
        for n in PAGES[::-1]:
            BROWSER.open(n)


def test_pages():
    part("overlay pages")
    b, names = BROWSER, PAGES
    if not b:
        return check("Chrome is installed", False) if os.environ.get("CI") else print("skipped: no Chrome")
    check("telemetry shows speed, distance and battery", *b.shows(names[0], ("spd", "dist", "batt"), lambda s, d, p: re.fullmatch(r"\d+\.\d ?km/h", s) and re.fullmatch(r"0\.04 ?km", d) and p == "88%"))
    check("the delay overlay shows the stream on the VPS", *b.shows(names[1], ("src", "v-lag", "s-lag", "v-rate", "s-rate"),
          lambda s, v, _, r, d: s == "VPS" and v.startswith("≈") and "320×180" in d and "H264" in d and re.match(r"[\d.]+", r)))
    check("the leave page counts and names no place", *b.shows(names[2], ("away", "wx-p"), lambda a, p: re.fullmatch(r"\d+:\d\d", a) and a != "00:00" and p is None))
    check("the map is live and points the way we walk", *b.shows(names[3], ("state", "hdg", "speedval"), lambda s, h, v: s == "LIVE" and h == "HDG 000° N" and v))
    for n in names:
        check("no error in the console of " + n, not b.errors[b.pages[n]], b.errors[b.pages[n]][:5])


def test_privacy():
    part("privacy zone")
    point(0.02)
    took = until(lambda: as_json(PI, 8098, "/map").get("hidden"), 12)
    m = as_json(PI, 8098, "/map")
    check("inside a privacy zone the map gets no position", took is not None and not {"lat", "lon", "track"} & set(m), m)
    if BROWSER:
        check("and the map page stops showing one", *BROWSER.shows("gps-map.html", ("state", "speedval"), lambda s, _: s == "MASKED"))


def record():
    return as_json(PI, 18080, "/")


def test_switch():
    part("automatic switch")
    check("nothing was switched while the VPS was fine", record()["history"] == [VPS], record()["history"])
    docker("stop", ID + "-vps-mediamtx")
    took = until(lambda: record()["record"]["content"] == PI, 25)
    check("VPS down: the address goes to home", took is not None, record())
    check("the health page says so", http_get(PI, 8096, "/health")[0] == 404)
    phone(srt(record()["record"]["content"], "publish", "moblin", SECRET["MOBLIN_PASS"], SECRET["PUBLISH_PASSPHRASE"]))
    took = until(lambda: as_json(PI, 8097, "/v3/paths/get/irl").get("ready"), 15)
    check("the phone, with the same settings, now sends to the Pi", took is not None)
    check("OBS reads it at home without a password", sorted(set(watch("srt://%s:8890?streamid=read:irl" % PI))) == ["aac", "h264,320,180"])
    check("sending to the Pi with a wrong password is refused", refused(srt(PI, "publish", "moblin", "x" * 32, SECRET["PUBLISH_PASSPHRASE"])))
    if BROWSER:
        check("the delay overlay now shows the stream at home", *BROWSER.shows("obs-delay-overlay.html", ("src", "s-rate"), lambda s, d: s == "家" and "320×180" in d))
    docker("start", ID + "-vps-mediamtx")
    took = until(lambda: record()["record"]["content"] == VPS, 30)
    check("VPS back: the address returns to it", took is not None and record()["history"] == [VPS, PI, VPS], record())


def test_end():
    part("stopping it")
    if BROWSER:
        BROWSER.process.kill()
    ours = ["%s-%s" % (ID, n) for n in ("pi-gps", "vps-gps-relay", "pi-srt-failover")]
    docker("stop", *ours)
    codes = docker("inspect", "-f", "{{.State.ExitCode}}", *ours).split()
    check("our programs stop when asked, nobody has to kill them", not {"137"} & set(codes), codes)
    text = {n: logs(n) for n in names()}
    hidden = [*SECRET.values(), "ci-owntracks", "ci-cf-token", "ci-pos-token", "%.4f" % LAT, str(LON)]
    found = {n: [x[:4] + "…" for x in hidden if x in t] for n, t in text.items()}
    check("no log has a password, a token or a position", not any(found.values()), found)


def clean():
    for p in phones:
        p.kill()
    left = docker("ps", "-aq", "--filter", "label=irlci=" + ID, ok=False).split()
    if left:
        docker("rm", "-f", *left, ok=False)
    docker("network", "rm", ID, ok=False)
    docker("rmi", "%s-pi-gps-gps" % ID, ok=False)
    run("docker", "run", "--rm", "-v", "%s:/w" % W, ALPINE, "sh", "-c", "rm -rf /w/* /w/.[!.]*", ok=False)
    shutil.rmtree(W, ignore_errors=True)


def main():
    global W
    missing = [t for t in ("docker", "ffmpeg", "ffprobe", "openssl") if not shutil.which(t)]
    if not missing and " srt" not in run("ffmpeg", "-hide_banner", "-protocols").stdout:
        missing = ["ffmpeg with SRT"]
    if missing:
        print("not installed: " + ", ".join(missing))
        return 1 if os.environ.get("CI") else 77
    W = Path(tempfile.mkdtemp(prefix="irlci-"))
    W.chmod(0o755)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit("stopped"))
    try:
        build()
        test_started()
        open_pages()
        test_srt()
        test_hub()
        test_gps()
        test_gateway()
        test_pages()
        test_privacy()
        test_switch()
        test_end()
        failed = [n for ok, n in results if not ok]
        if failed:
            for n in names():
                print("---- log of %s\n%s" % (n, "\n".join(logs(n).splitlines()[-25:])))
        print("%d/%d passed in %.0f s%s" % (len(results) - len(failed), len(results), time.monotonic() - t_start, "".join("\nFAIL " + n for n in failed)))
        return 1 if failed else 0
    finally:
        if "--keep" in sys.argv:
            print("left as it is: %s, containers %s-*" % (W, ID))
        else:
            clean()


if __name__ == "__main__":
    sys.exit(main())
