#!/usr/bin/env python3
"""Collect the JavaScript of a rendered tree for a syntax check.
    python3 tools/ci/js_check.py RENDERED_DIR OUT_DIR
Writes OUT_DIR/<n>-<name>.mjs for every module file (*.js / *.mjs that we wrote, not vendor
libraries) and OUT_DIR/<n>-<page>.js for every inline <script> without src. Prints the count.
tools/ci/run.sh then runs `node --check` on each file. Standard library only."""
import os
import re
import sys

VENDOR = {"maplibre-gl.mjs", "maplibre-gl-worker.mjs", "pmtiles.js"}   # checked by checksum in check-public
src, out = sys.argv[1], sys.argv[2]
os.makedirs(out, exist_ok=True)
n = 0
for root, dirs, files in os.walk(src):
    dirs.sort()
    for f in sorted(files):
        p = os.path.join(root, f)
        if f.endswith((".js", ".mjs")) and f not in VENDOR:
            n += 1
            with open(p, encoding="utf-8") as fh, open(os.path.join(out, "%02d-%s.mjs" % (n, f.rsplit(".", 1)[0])), "w", encoding="utf-8") as o:
                o.write(fh.read())
        elif f.endswith(".html"):
            html = open(p, encoding="utf-8").read()
            for i, m in enumerate(re.finditer(r"<script(?![^>]*\bsrc=)([^>]*)>(.*?)</script>", html, re.S)):
                n += 1
                ext = ".mjs" if 'type="module"' in m.group(1) else ".js"
                with open(os.path.join(out, "%02d-%s-%d%s" % (n, f[:-5], i, ext)), "w", encoding="utf-8") as o:
                    o.write(m.group(2))
print(n)
