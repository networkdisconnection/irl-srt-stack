#!/usr/bin/env bash
# CI checks for this repo. Runs the same way on GitHub Actions and on your own machine:
#     tools/ci/run.sh            everything (from anywhere; needs bash, python3, openssl and docker)
#     tools/ci/run.sh checks     files, templates, configs and unit tests
#     tools/ci/run.sh stack      the whole stack, started for real on a Docker network of its own
#                                (also needs ffmpeg with SRT, and Chrome for the overlay pages)
# Nothing here touches a running service: every template is rendered with the fake values in
# tools/ci/ci.env into a temporary folder, and each config is checked with the same pinned image
# that runs it in production (nginx -t, caddy validate, nft -c, docker compose config).
# Checks that do not depend on each other run at the same time. Prints one PASS / FAIL / SKIP line
# per check at the end; exit code 1 if any check failed.
set -uo pipefail
cd "$(dirname "$0")/../.." || exit 1
ROOT=$PWD
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
CI_ENV=$ROOT/tools/ci/ci.env
PART=${1:-all}
case $PART in all | checks | stack) ;; *) echo "usage: tools/ci/run.sh [checks|stack]"; exit 2 ;; esac

# Pinned helper images (multi-arch index digests). The service images come from the compose files.
NODE_IMG=node:24-alpine@sha256:0b019592717d952c939500c73f855a8441f7b6d0b9ad4b4cdcaf086c7de477c4
SHELLCHECK_IMG=koalaman/shellcheck-alpine:v0.11.0@sha256:9955be09ea7f0dbf7ae942ac1f2094355bb30d96fffba0ec09f5432207544002
ALPINE_IMG=alpine:3.23@sha256:469c9ea410b9215eaee7976ba6c0639039b444be8e5d638f7abbada189971eb2

names=()
step() {   # step "name" command...  Starts it, at most four at a time (exit 0 = PASS, 77 = SKIP, anything else = FAIL)
    local log=$TMP/step${#names[@]}
    names+=("$1")
    shift
    while [ "$(jobs -rp | wc -l)" -ge 4 ]; do wait -n; done
    { local t=$SECONDS; "$@"; echo "$? $((SECONDS - t))" > "$log.rc"; } > "$log.log" 2>&1 &
}
finish() {   # prints what every step said, then the list. On GitHub also a table in the summary and the end of a failed step as an annotation
    local i rc took line failed=0 results=()
    wait
    for i in "${!names[@]}"; do
        rc=stopped took="?"
        [ ! -f "$TMP/step$i.rc" ] || read -r rc took < "$TMP/step$i.rc"
        case $rc in 0) line=PASS ;; 77) line=SKIP ;; *) line=FAIL; failed=1 ;; esac
        results+=("$line  ${names[i]} ($took s)")
        if [ -n "${GITHUB_ACTIONS:-}" ] && [ $line != FAIL ]; then
            echo "::group::${results[i]}"; cat "$TMP/step$i.log"; echo "::endgroup::"
        else
            echo "== ${results[i]}"; cat "$TMP/step$i.log"
        fi
        [ -z "${GITHUB_ACTIONS:-}" ] || [ $line != FAIL ] ||
            echo "::error title=${names[i]}::$(grep -v '^PASS' "$TMP/step$i.log" | tail -n 25 | cut -c1-300 | sed 's/%/%25/g; s/\r/%0D/g' | sed ':a;N;$!ba;s/\n/%0A/g')"
    done
    echo
    printf '%s\n' "${results[@]}"
    [ -z "${GITHUB_STEP_SUMMARY:-}" ] || { echo "### $PART"; printf '%s\n' '```' "${results[@]}" '```'; } >> "$GITHUB_STEP_SUMMARY"
    [ $failed -eq 0 ] && echo "RESULT: PASS" || echo "RESULT: FAIL"
    exit $failed
}
image_of() { sed -n -E 's/^[[:space:]]*image:[[:space:]]*([^[:space:]#]+).*/\1/p' "$1" | head -n 1; }
files_with_shebang() { git ls-files -z | xargs -0 grep -l -I -E "^#!.*($1)" -- 2>/dev/null | grep -v '^tools/ci/run.sh$' || true; }

check_public() {
    python3 -I tools/check-public.py
}

python_syntax() {
    { git ls-files '*.py'; files_with_shebang 'python'; } | sort -u > "$TMP/py.txt"
    python3 -I - "$TMP/py.txt" <<'PY'
import ast, sys
files = [l.strip() for l in open(sys.argv[1]) if l.strip()]
bad = 0
for f in files:
    text = open(f, encoding="utf-8").read()
    try:
        tree = ast.parse(text, f)
        compile(tree, f, "exec")
    except SyntaxError as e:
        bad += 1
        print("%s:%s %s" % (f, e.lineno, e.msg))
        continue
    used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    for n in ast.walk(tree):
        for a in n.names if isinstance(n, (ast.Import, ast.ImportFrom)) else []:
            name = (a.asname or a.name).split(".")[0]
            if name not in used:
                bad += 1
                print("%s:%d imports %s and does not use it" % (f, n.lineno, name))
print("%d file(s), %d error(s)" % (len(files), bad))
sys.exit(1 if bad else 0)
PY
}

unit_tests() {
    # in the image that runs these programs, with the same limits
    docker run --rm --network none --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges -u "$(id -u):$(id -g)" \
        -v "$ROOT:/repo:ro" -w /repo "$(image_of pi/srt-failover/compose.yaml)" sh -c '
            rc=0
            for t in tests/test_*.py; do echo "-- $t"; python3 -I -B "$t" || rc=1; done
            exit $rc'
}

render_all() {
    local d rc=0
    for d in pi/* vps/*; do
        [ -d "$d" ] || continue
        python3 -I -B tools/render.py "$CI_ENV" "$d" "$TMP/r/$d" >/dev/null || { echo "render failed: $d"; rc=1; }
    done
    [ $rc -eq 0 ] && echo "rendered $(find "$TMP/r" -type f | wc -l) file(s)"
    return $rc
}

js_syntax() {
    local n
    n=$(python3 -I -B tools/ci/js_check.py "$TMP/r/pi/overlay/html" "$TMP/js") || return 1
    echo "$n script(s)"
    docker run --rm --network none -v "$TMP/js:/js:ro" "$NODE_IMG" \
        sh -c 'rc=0; for f in /js/*; do node --check "$f" || { echo "syntax error: ${f#/js/}"; rc=1; }; done; exit $rc'
}

compose_files() {   # docker compose config, pinned images, no privileges
    local d
    for d in "$TMP"/r/*/*/; do cp "$CI_ENV" "$d/.env"; done
    python3 -I -B tools/ci/compose_check.py "$TMP/r"
}

systemd_units() {   # in a folder of its own, with an empty stand-in for every program they start
    local r=$TMP/systemd b
    mkdir -p "$r/etc/systemd/system" "$r/usr/lib/systemd"
    cp -r /usr/lib/systemd/system "$r/usr/lib/systemd/"
    cp pi/systemd/*.* vps/firewall/*.service "$r/etc/systemd/system/"
    for b in $(sed -n -E 's/^Exec[A-Za-z]*=([^ ]+).*/\1/p' pi/systemd/*.service vps/firewall/*.service | sort -u); do
        install -D -m 755 /dev/null "$r$b"
    done
    systemd-analyze verify --root="$r" --man=no "$r"/etc/systemd/system/*
}

dummy_certs() {   # a throwaway CA and client certificate, only so the configs can be loaded
    mkdir -p "$TMP/mtls"
    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 1 -subj /CN=ci-ca \
        -keyout "$TMP/mtls/ca.key" -out "$TMP/mtls/ca.crt" 2>/dev/null &&
    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 1 -subj /CN=pi-hub-client \
        -keyout "$TMP/mtls/client.key" -out "$TMP/mtls/client.crt" 2>/dev/null &&
    chmod 644 "$TMP/mtls/"*
}

nginx_test() {
    local img
    img=$(image_of pi/overlay/compose.yaml)
    docker run --rm --network none \
        -v "$TMP/r/pi/overlay/overlay.conf:/etc/nginx/conf.d/default.conf:ro" \
        -v "$TMP/r/pi/overlay/html:/usr/share/nginx/html:ro" \
        -v "$TMP/mtls/client.crt:/etc/nginx/mtls/pi-hub-client.crt:ro" \
        -v "$TMP/mtls/client.key:/etc/nginx/mtls/pi-hub-client.key:ro" \
        "$img" nginx -t
}

caddy_validate() {
    local img
    img=$(image_of vps/caddy/compose.yaml)
    printf 'ci:ci-fake' | base64 > "$TMP/mtx-api-basic"
    chmod 644 "$TMP/mtx-api-basic"
    docker run --rm --network none \
        -v "$TMP/r/vps/caddy/Caddyfile:/etc/caddy/Caddyfile:ro" \
        -v "$TMP/mtls/ca.crt:/etc/caddy/mtls/ca.crt:ro" \
        -v "$TMP/mtx-api-basic:/run/secrets/mtx-api-basic:ro" \
        "$img" sh -c '
            h=$(caddy hash-password --plaintext ci-fake-password) || exit 1
            printf "basic_auth {\n\tci %s\n}\n" "$h" > /tmp/gps-pub-auth.caddy
            sed "s#/etc/caddy/gps-pub-auth.caddy#/tmp/gps-pub-auth.caddy#" /etc/caddy/Caddyfile > /tmp/Caddyfile
            caddy validate --config /tmp/Caddyfile --adapter caddyfile'
}

nft_check() {
    docker run --rm --cap-add NET_ADMIN -v "$ROOT/vps/firewall:/fw:ro" "$ALPINE_IMG" sh -c '
        apk add -q --no-cache nftables >/dev/null || exit 1
        mkdir -p /etc/ssh-allowlist
        printf "define ALLOW_COUNTRY_V4 = { 192.0.2.0/24, 198.51.100.0/24 }\n" > /etc/ssh-allowlist/country-v4.nft
        rc=0
        for f in /fw/*.nft; do
            if nft -c -f "$f"; then echo "ok   ${f#/fw/}"; else echo "FAIL ${f#/fw/}"; rc=1; fi
        done
        exit $rc'
}

nft_try() {   # loads the host firewall for real. The container is the outside world, a second network inside it is the VPS
    docker run --rm --cap-add NET_ADMIN --cap-add SYS_ADMIN -v "$ROOT/vps/firewall:/fw:ro" -v "$ROOT/tools/ci/firewall.sh:/firewall.sh:ro" \
        "$ALPINE_IMG" sh /firewall.sh /fw/host-firewall.nft
}

shell_check() {
    files_with_shebang 'sh|bash' > "$TMP/sh.txt"
    echo "$(wc -l < "$TMP/sh.txt") file(s)"
    # shellcheck disable=SC2046
    docker run --rm --network none -v "$ROOT:/mnt:ro" -w /mnt "$SHELLCHECK_IMG" \
        shellcheck --severity=warning $(cat "$TMP/sh.txt") tools/ci/run.sh
}

powershell_parse() {
    git ls-files '*.ps1' > "$TMP/ps.txt"
    [ -s "$TMP/ps.txt" ] || return 0
    if ! command -v pwsh >/dev/null; then
        echo "pwsh not installed"
        [ -n "${CI:-}" ] && return 1   # GitHub's runners have it: missing there is a failure
        return 77
    fi
    # -File, not -Command: with -Command the file names are glued onto the script text, not passed as $args.
    cat > "$TMP/parse.ps1" <<'PS1'
$bad = 0
foreach ($f in $args) {
    $errs = $null
    [void][System.Management.Automation.Language.Parser]::ParseFile((Resolve-Path $f), [ref]$null, [ref]$errs)
    if ($errs) { $bad++; $errs | ForEach-Object { "{0}:{1} {2}" -f $f, $_.Extent.StartLineNumber, $_.Message } }
    else { "ok   $f" }
}
exit [int]($bad -gt 0)
PS1
    # shellcheck disable=SC2046
    pwsh -NoProfile -NonInteractive -File "$TMP/parse.ps1" $(cat "$TMP/ps.txt")
}

stack() {   # exit code 77 = a tool is missing on this machine (never on GitHub)
    python3 -I -B tests/stack/stack.py
}

if [ "$PART" != stack ]; then
    render_all && dummy_certs || exit 1      # the others need these two
    step "public check (gitleaks, IPv4, coordinates, denylist)" check_public
    step "unit tests" unit_tests
    step "python syntax and imports" python_syntax
    step "javascript syntax" js_syntax
    step "compose files: valid, pinned, unprivileged" compose_files
    step "nginx -t (overlay)" nginx_test
    step "caddy validate (VPS)" caddy_validate
    step "nft -c (VPS firewall)" nft_check
    step "VPS firewall, loaded: IPv4 and IPv6 from outside" nft_try
    step "systemd units" systemd_units
    step "shellcheck" shell_check
    step "powershell parse" powershell_parse
fi
[ "$PART" = checks ] || step "the whole stack: SRT, GPS, overlay, switching" stack
finish
