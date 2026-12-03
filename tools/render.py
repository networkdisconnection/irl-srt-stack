#!/usr/bin/env python3
"""Install one stack folder from this repo, filling in *.template files from an env file.

    python3 tools/render.py ENV_FILE SRC_DIR DEST_DIR [--dry-run] [--force] [--secret-owner UID:GID]

Examples (see docs/setup.md):
    python3 tools/render.py /opt/stacks/irl.env pi/overlay /opt/stacks/overlay --dry-run
    sudo python3 tools/render.py /opt/stacks/irl.env vps/caddy /opt/stacks/caddy
    sudo python3 tools/render.py --secret-owner 65534:65534 /opt/stacks/irl.env pi/mediamtx /opt/stacks/mediamtx

Rules
- A NAME.template with no ${UPPER_CASE} placeholder is copied unchanged, keeping its name (another
  tool fills it, e.g. vps/mediamtx/setup.sh).
- NAME.template is written as NAME. Every ${NAME} whose NAME is an upper-case key with a
  non-empty value in ENV_FILE is replaced. Anything else (nginx $var, JS ${expr}, Caddy {placeholders})
  is left alone. A ${UPPER_CASE} name that ENV_FILE does not define stops the run before anything is written.
- Other files are copied byte for byte. .env, .env.example and *.example are not copied.
- Output that contains a value whose name looks secret (PASS, TOKEN, SECRET, KEY, HASH) is written 600,
  and chowned to --secret-owner when given (needs root). Other files: 644, or 755 when executable in the repo.
- An existing file that would change is not touched unless --force; with --force it is first copied
  to NAME.bak-YYYYmmdd-HHMMSS and keeps its owner, group and mode.
- New files and folders belong to whoever runs this (root under sudo). New folders are 755.
- Values are never printed: only file names and variable names.
Only the Python standard library is used.
"""
import argparse
import os
import re
import shutil
import stat
import sys
import time

VAR = re.compile(r"\$\{([A-Z][A-Z0-9_]*)\}")
SECRET_NAME = re.compile(r"PASS|TOKEN|SECRET|KEY|HASH")
SKIP = {".env", ".env.example"}


def read_env(path):
    env = {}
    with open(path, encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:].lstrip()
            if "=" not in line:
                sys.exit("%s:%d: not KEY=VALUE" % (path, n))
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            elif " #" in v:
                v = v.split(" #", 1)[0].rstrip()
            env[k] = v
    return env


def make_dirs(path):
    """Create missing folders as 755 (whatever the umask), so nginx and other containers can read them."""
    missing = []
    while path and not os.path.isdir(path):
        missing.append(path)
        path = os.path.dirname(path)
    for d in reversed(missing):
        os.mkdir(d)
        os.chmod(d, 0o755)


def plan(env, src, dest):
    items, missing = [], {}
    for root, dirs, files in os.walk(src):
        dirs[:] = sorted(d for d in dirs if d not in ("__pycache__", ".git"))
        for name in sorted(files):
            if name in SKIP or name.endswith(".example"):
                continue
            sp = os.path.join(root, name)
            rel = os.path.relpath(sp, src)
            with open(sp, "rb") as fh:
                data = fh.read()
            used = []
            if name.endswith(".template") and VAR.search(data.decode("utf-8", "replace")):
                rel = rel[: -len(".template")]
                text = data.decode("utf-8")

                def sub(m):
                    k = m.group(1)
                    if env.get(k):
                        used.append(k)
                        return env[k]
                    missing.setdefault(k, []).append(rel)
                    return m.group(0)

                data = VAR.sub(sub, text).encode("utf-8")
            secret = any(SECRET_NAME.search(k) for k in used)
            execu = bool(os.stat(sp).st_mode & stat.S_IXUSR)
            items.append((rel, data, secret, execu, sorted(set(used))))
    return items, missing


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("env_file")
    ap.add_argument("src_dir")
    ap.add_argument("dest_dir")
    ap.add_argument("--dry-run", action="store_true", help="only show what would happen")
    ap.add_argument("--force", action="store_true", help="replace changed files (a .bak copy is kept)")
    ap.add_argument("--secret-owner", metavar="UID:GID", help="chown files that contain secrets (needs root)")
    a = ap.parse_args()

    if not os.path.isdir(a.src_dir):
        sys.exit("not a folder: " + a.src_dir)
    owner = None
    if a.secret_owner:
        m = re.fullmatch(r"(\d+):(\d+)", a.secret_owner)
        if not m:
            sys.exit("--secret-owner must look like 65534:65534")
        owner = (int(m.group(1)), int(m.group(2)))
        if os.geteuid() != 0 and not a.dry_run:
            sys.exit("--secret-owner needs root (run with sudo)")
    env = read_env(a.env_file)
    items, missing = plan(env, a.src_dir, a.dest_dir)
    if missing:
        for k, files in sorted(missing.items()):
            print("missing in %s: %s (used by %s)" % (a.env_file, k, ", ".join(sorted(set(files)))))
        sys.exit("nothing was written")

    changed = []
    for rel, data, secret, execu, used in items:
        dp = os.path.join(a.dest_dir, rel)
        old = None
        if os.path.exists(dp):
            try:
                with open(dp, "rb") as fh:
                    old = fh.read()
            except PermissionError:
                sys.exit("cannot read %s to compare (try sudo); nothing was written" % dp)
        state = "new" if old is None else ("same" if old == data else "changed")
        if state == "changed":
            changed.append(rel)
        items_note = (" [${%s}]" % "}, ${".join(used)) if used else ""
        print("%-8s %s%s%s" % (state, rel, " (secret, 600)" if secret else "", items_note))
    if a.dry_run:
        print("dry run: nothing was written" + (" (%d file(s) would need --force)" % len(changed) if changed else ""))
        return
    if changed and not a.force:
        sys.exit("%d file(s) would change; nothing was written. Look at them, then run again with --force." % len(changed))

    stamp = time.strftime("%Y%m%d-%H%M%S")
    for rel, data, secret, execu, used in items:
        dp = os.path.join(a.dest_dir, rel)
        make_dirs(os.path.dirname(dp) or ".")
        prev = os.stat(dp) if os.path.exists(dp) else None
        if prev is not None:
            with open(dp, "rb") as fh:
                if fh.read() == data:
                    continue
            shutil.copy2(dp, dp + ".bak-" + stamp)
        tmp = dp + ".render-tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        if prev is not None:
            mode = stat.S_IMODE(prev.st_mode)
            ids = (prev.st_uid, prev.st_gid)
        else:
            mode = 0o600 if secret else (0o755 if execu else 0o644)
            ids = owner if (secret and owner) else None
        os.chmod(tmp, mode)
        if ids and os.geteuid() == 0:
            os.chown(tmp, *ids)
        os.replace(tmp, dp)
    print("done: %d file(s) in %s" % (len(items), a.dest_dir))


if __name__ == "__main__":
    main()
