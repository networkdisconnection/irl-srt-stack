#!/usr/bin/env python3
"""Write the Pi MediaMTX publish secrets into the Pi env file without showing them.

    python3 tools/set-publish-secrets.py /opt/stacks/irl.env

Asks for the publish user (default moblin), the publish password and the publish passphrase
(the values the VPS handoff printed once; hidden input, asked twice), then sets
PUBLISH_USER_HASH, PUBLISH_PASSWORD_HASH and PUBLISH_PASSPHRASE in the env file.
MediaMTX hash format: base64(SHA-256(plain text)); the template adds the "sha256:" prefix.
Other lines of the env file are kept; the file stays 600. Nothing secret is printed.
"""
import base64
import getpass
import hashlib
import os
import re
import sys


def h(s):
    return base64.b64encode(hashlib.sha256(s.encode("utf-8")).digest()).decode("ascii")


def ask(prompt):
    a = getpass.getpass(prompt + "：")
    b = getpass.getpass(prompt + "（再輸入一次）：")
    if a != b:
        sys.exit("兩次輸入不一樣，什麼都沒寫入。")
    if not a or any(c.isspace() for c in a) or "#" in a or '"' in a or "'" in a:
        sys.exit("不能是空的，也不能有空白、# 或引號；什麼都沒寫入。")
    return a


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    path = sys.argv[1]
    if not os.path.isfile(path):
        sys.exit("找不到 " + path + "（先照 docs/setup.md 從 pi/.env.example 複製）")
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        sys.exit("請直接在終端機裡執行。")
    user = input("推流帳號（直接按 Enter = moblin）：").strip() or "moblin"
    pw = ask("推流密碼（交接資料裡的推流密碼）")
    pp = ask("推流 passphrase（交接資料裡的 PUBLISH_PASSPHRASE）")
    new = {"PUBLISH_USER_HASH": h(user), "PUBLISH_PASSWORD_HASH": h(pw), "PUBLISH_PASSPHRASE": pp}

    with open(path, encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    seen = set()
    for i, line in enumerate(lines):
        m = re.match(r"\s*(?:export\s+)?([A-Z][A-Z0-9_]*)\s*=", line)
        if m and m.group(1) in new:
            lines[i] = m.group(1) + "=" + new[m.group(1)]
            seen.add(m.group(1))
    lines += [k + "=" + v for k, v in new.items() if k not in seen]
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    st = os.stat(path)
    if os.geteuid() == 0:
        os.chown(tmp, st.st_uid, st.st_gid)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    print("已寫入 PUBLISH_USER_HASH、PUBLISH_PASSWORD_HASH、PUBLISH_PASSPHRASE（不顯示內容）。")


if __name__ == "__main__":
    main()
