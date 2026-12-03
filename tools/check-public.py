#!/usr/bin/env python3
"""Check that the files of this repo are safe to publish. Run through tools/check-public.sh.

    tools/check-public.sh            files git would commit (tracked + untracked, not ignored)
    tools/check-public.sh --staged   exactly what is staged (the pre-commit hook uses this)

Checks (numbers follow the release checklist):
  1  gitleaks (pinned image, `dir` mode, --redact) must exit 0
  3  IPv4 addresses: only private ranges, 127/8, 0.0.0.0, the documentation ranges
     (192.0.2.0/24, 198.51.100.0/24, 203.0.113.0/24) and reviewed values in tools/check-public.allow
  4  coordinates with 3+ decimals: only the landmarks in tools/check-public.allow
     (vendor files listed there are skipped when their SHA-256 matches)
  5  your local denylist (default ~/.irl-public-denylist, or $IRL_PUBLIC_DENYLIST); never stored in git.
     Lines: "text" or "lit:text" (case-insensitive), "re:regex", "review:text", "review-re:regex".
     review entries are listed but do not fail the check.
  6  every file 5 MiB or less; binary files only as images, fonts or video
Output is file names, line numbers and rule names only, never the matched text.
Exit code 0 = all checks passed.
"""
import hashlib
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

GITLEAKS_IMAGE = ("ghcr.io/gitleaks/gitleaks:v8.30.1@sha256:"
                  "c00b6bd0aeb3071cbcb79009cb16a60dd9e0a7c60e2be9ab65d25e6bc8abbb7f")
MAX_BYTES = 5 * 1024 * 1024
BINARY_OK = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".woff", ".woff2", ".ttf", ".otf", ".webm", ".mp4", ".mov"}
ALLOWED_NETS = [ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "0.0.0.0/32",
    "192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")]
IPV4 = re.compile(r"(?<![\w.])((?:\d{1,3}\.){3}\d{1,3})(?!\w|\.\d)")
NUM = r"-?\d{1,3}\.\d{3,}"
PAIR = re.compile(r"(?<![\w.])(" + NUM + r")\s*,\s*(" + NUM + r")(?!\w|\.\d)")
KEYED = re.compile(r"\b(lat|latitude|lon|lng|longitude)\b[\"']?\s*[:=]\s*(" + NUM + r")(?!\d)", re.I)
TOL = 0.0005

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
results = []
failed = False


def report(num, name, ok, detail=""):
    global failed
    failed |= not ok
    results.append("[%s] %-28s %s%s" % (num, name, "PASS" if ok else "FAIL", ("  " + detail) if detail else ""))


def export_tree(staged):
    work = tempfile.mkdtemp(prefix="check-public-")
    tree = os.path.join(work, "tree")
    os.mkdir(tree)
    in_git = subprocess.run(["git", "-C", ROOT, "rev-parse", "--is-inside-work-tree"],
                            capture_output=True, text=True).returncode == 0
    if staged:
        subprocess.run(["git", "-C", ROOT, "checkout-index", "--all", "--prefix=" + tree + "/"], check=True)
        return work, tree
    if in_git:
        out = subprocess.run(["git", "-C", ROOT, "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                             check=True, capture_output=True).stdout.decode()
        files = [f for f in out.split("\0") if f and os.path.isfile(os.path.join(ROOT, f))]
    else:
        files = []
        for r, ds, fs in os.walk(ROOT):
            ds[:] = [d for d in ds if d != ".git"]
            files += [os.path.relpath(os.path.join(r, f), ROOT) for f in fs]
    for f in files:
        dst = os.path.join(tree, f)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(os.path.join(ROOT, f), dst)
    return work, tree


def walk(tree):
    for r, ds, fs in os.walk(tree):
        ds.sort()
        for f in sorted(fs):
            p = os.path.join(r, f)
            yield os.path.relpath(p, tree), p


def load_allow(tree):
    ips, coords, vendor = set(), [], {}
    path = os.path.join(tree, "tools", "check-public.allow")
    if not os.path.isfile(path):
        return ips, coords, vendor
    for n, line in enumerate(open(path, encoding="utf-8"), 1):
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        f = line.split()
        if f[0] == "ip" and len(f) >= 2:
            ips.add(f[1])
        elif f[0] == "coord" and len(f) >= 3:
            coords.append((float(f[1]), float(f[2])))
        elif f[0] == "vendor" and len(f) >= 3:
            vendor[f[1]] = f[2].replace("sha256:", "")
        else:
            sys.exit("tools/check-public.allow:%d: not understood" % n)
    return ips, coords, vendor


def text_of(p):
    with open(p, "rb") as fh:
        data = fh.read()
    return data, data.decode("utf-8", "replace")


def check_gitleaks(tree, work):
    if os.environ.get("IRL_CHECK_SKIP_GITLEAKS") == "1":
        report(1, "gitleaks", False, "skipped by IRL_CHECK_SKIP_GITLEAKS=1 (counts as not passed)")
        return
    if not shutil.which("docker"):
        report(1, "gitleaks", False, "docker not found")
        return
    out = os.path.join(work, "gl")
    os.mkdir(out)
    cmd = ["docker", "run", "--rm", "--network", "none", "--user", "%d:%d" % (os.getuid(), os.getgid()),
           "-v", tree + ":/scan:ro", "-v", out + ":/out", GITLEAKS_IMAGE,
           "dir", "/scan", "--no-banner", "--redact", "--log-level", "error",
           "--report-format", "json", "--report-path", "/out/report.json"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    findings = []
    try:
        findings = json.load(open(os.path.join(out, "report.json"), encoding="utf-8"))
    except (OSError, ValueError):
        pass
    for f in findings:
        print("  gitleaks: %s:%s %s" % (str(f.get("File", "?")).replace("/scan/", "", 1), f.get("StartLine", "?"), f.get("RuleID", "?")))
    if r.returncode not in (0, 1):
        print("  gitleaks: exit %d (tool error)" % r.returncode)
    report(1, "gitleaks v8.30.1", r.returncode == 0, "exit %d, %d finding(s)" % (r.returncode, len(findings)))


def check_ips(files, allow_ips):
    bad, allowed = [], 0
    for rel, p in files:
        _, text = text_of(p)
        for n, line in enumerate(text.splitlines(), 1):
            for m in IPV4.finditer(line):
                s = m.group(1)
                try:
                    ip = ipaddress.IPv4Address(s)
                except ValueError:
                    continue
                if any(ip in net for net in ALLOWED_NETS):
                    continue
                if s in allow_ips:
                    allowed += 1
                    continue
                bad.append("%s:%d" % (rel, n))
    for b in bad:
        print("  public IPv4 not allowed: " + b)
    report(3, "public IPv4", not bad, "%d reviewed value(s) allowed" % allowed + ("; %d not allowed" % len(bad) if bad else ""))


def near(a, b):
    return abs(a - b) <= TOL


def check_coords(files, landmarks, vendor):
    bad, ok, skipped = [], 0, 0
    for rel, p in files:
        data, text = text_of(p)
        if rel in vendor:
            if hashlib.sha256(data).hexdigest() == vendor[rel]:
                skipped += 1
                continue
            bad.append("%s (vendor file changed: SHA-256 differs from tools/check-public.allow)" % rel)
            continue
        for n, line in enumerate(text.splitlines(), 1):
            for m in PAIR.finditer(line):
                a, b = float(m.group(1)), float(m.group(2))
                if max(abs(a), abs(b)) < 1:
                    continue
                cands = []
                if abs(a) <= 90 and abs(b) <= 180:
                    cands.append((a, b))
                if abs(b) <= 90 and abs(a) <= 180:
                    cands.append((b, a))
                if not cands:
                    continue
                if any(near(la, x) and near(lo, y) for la, lo in landmarks for x, y in cands):
                    ok += 1
                else:
                    bad.append("%s:%d (pair)" % (rel, n))
            for m in KEYED.finditer(line):
                k, v = m.group(1).lower(), float(m.group(2))
                comps = [la for la, _ in landmarks] if k.startswith("lat") else [lo for _, lo in landmarks]
                if any(near(v, c) for c in comps):
                    ok += 1
                else:
                    bad.append("%s:%d (%s)" % (rel, n, k))
    for b in bad:
        print("  coordinate not allowed: " + b)
    report(4, "coordinates", not bad, "%d landmark match(es); %d vendor file(s) skipped by checksum" % (ok, skipped))


def load_denylist():
    path = os.environ.get("IRL_PUBLIC_DENYLIST", os.path.expanduser("~/.irl-public-denylist"))
    if not os.path.isfile(path):
        return None, path
    entries = []
    for n, line in enumerate(open(path, encoding="utf-8"), 1):
        s = line.rstrip("\n")
        if not s.strip() or s.lstrip().startswith("#"):
            continue
        review = False
        if s.startswith("review-re:"):
            kind, pat, review = "re", s[10:], True
        elif s.startswith("review:"):
            kind, pat, review = "lit", s[7:], True
        elif s.startswith("re:"):
            kind, pat = "re", s[3:]
        elif s.startswith("lit:"):
            kind, pat = "lit", s[4:]
        else:
            kind, pat = "lit", s
        try:
            rx = re.compile(pat) if kind == "re" else re.compile(re.escape(pat), re.I)
        except re.error:
            sys.exit("denylist line %d: bad regular expression" % n)
        entries.append((n, rx, review))
    return entries, path


def check_denylist(files):
    entries, path = load_denylist()
    if entries is None:
        report(5, "denylist", True, "SKIPPED: %s not found (only the maintainer has it)" % path)
        return
    bad, review = [], []
    for rel, p in files:
        _, text = text_of(p)
        for n, line in enumerate(text.splitlines(), 1):
            for en, rx, is_review in entries:
                if rx.search(line):
                    (review if is_review else bad).append("%s:%d (entry at denylist line %d)" % (rel, n, en))
    for b in bad:
        print("  denylist hit: " + b)
    for r in review:
        print("  review (does not fail): " + r)
    report(5, "denylist (%d entries)" % len(entries), not bad,
           "%d hit(s); %d line(s) to review" % (len(bad), len(review)))


def check_size_type(files):
    bad, binaries = [], []
    for rel, p in files:
        size = os.path.getsize(p)
        if size > MAX_BYTES:
            bad.append("%s: %d bytes (over 5 MiB)" % (rel, size))
            continue
        data, _ = text_of(p)
        is_text = b"\0" not in data
        if is_text:
            try:
                data.decode("utf-8")
            except UnicodeDecodeError:
                is_text = False
        if not is_text:
            ext = os.path.splitext(rel)[1].lower()
            if ext in BINARY_OK:
                binaries.append(rel)
            else:
                bad.append("%s: binary file of a type that is not allowed" % rel)
    for b in bad:
        print("  size/type: " + b)
    for b in binaries:
        print("  binary (check its licence is listed in THIRD_PARTY.md): " + b)
    report(6, "size and type", not bad, "%d binary file(s)" % len(binaries))


def main():
    staged = "--staged" in sys.argv[1:]
    work, tree = export_tree(staged)
    try:
        files = list(walk(tree))
        print("checking %d file(s) (%s)" % (len(files), "staged" if staged else "working tree"))
        allow_ips, landmarks, vendor = load_allow(tree)
        check_gitleaks(tree, work)
        check_ips(files, allow_ips)
        check_coords(files, landmarks, vendor)
        check_denylist(files)
        check_size_type(files)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("\n".join(results))
    print("RESULT: " + ("FAIL" if failed else "PASS"))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
