#!/usr/bin/env python3
"""What every service in this repo has to keep: a pinned image (one version of each in the whole repo) and a container without privileges.
Usage: python3 -I -B tools/ci/compose_check.py RENDERED_DIR      reads every compose.yaml in it with `docker compose config`"""
import json
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
OPEN = {"pi/uptime-kuma"}                          # watches the other containers through docker.sock, and its image needs root and a writable disk
rendered, bad, pins = Path(sys.argv[1]), [], {}

for f in sorted(rendered.rglob("compose.yaml")):
    where = f.parent.relative_to(rendered).as_posix()
    p = subprocess.run(["docker", "compose", "--project-directory", f.parent, "-f", f, "config", "--format", "json"], capture_output=True, text=True)
    if p.returncode:
        bad.append("%s: %s" % (where, p.stderr.strip()))
        continue
    for name, s in json.loads(p.stdout)["services"].items():
        rules = {"no privileged mode": not s.get("privileged"),
                 "no capability but the one for ports below 1024": set(s.get("cap_add") or []) <= {"NET_BIND_SERVICE"}}
        if where not in OPEN:
            rules.update({"read_only: true": s.get("read_only"), "cap_drop: [ALL]": s.get("cap_drop") == ["ALL"],
                          "no-new-privileges": "no-new-privileges:true" in (s.get("security_opt") or []),
                          "no docker.sock": "docker.sock" not in json.dumps(s.get("volumes") or [])})
        bad += ["%s (%s): missing: %s" % (where, name, r) for r, ok in rules.items() if not ok]
        print("ok   " + where)

for f in subprocess.run(["git", "ls-files"], cwd=REPO, capture_output=True, text=True, check=True).stdout.splitlines():
    if not (REPO / f).is_file() or f.endswith((".png", ".pbf", ".mjs")):
        continue
    text = (REPO / f).read_text(encoding="utf-8", errors="replace")
    if f.endswith(("compose.yaml", "Dockerfile")):
        bad += ["%s: not pinned by digest: %s" % (f, i) for i in re.findall(r"^\s*(?:image:|FROM)\s*(\S+)", text, re.M) if not re.search(r"@sha256:[0-9a-f]{64}$", i)]
    for name, version in re.findall(r"([a-z0-9][\w./-]*)(:[\w.-]+@sha256:[0-9a-f]{64})", text):
        pins.setdefault(name, {}).setdefault(version, []).append(f)
for name, versions in sorted(pins.items()):
    if len(versions) > 1:
        bad.append("%s has %d different versions: %s" % (name, len(versions), "; ".join("%s in %s" % (v[:24], ", ".join(fs)) for v, fs in versions.items())))
print("%d image(s) pinned" % len(pins))
print("\n".join("FAIL " + b for b in bad))
sys.exit(1 if bad else 0)
