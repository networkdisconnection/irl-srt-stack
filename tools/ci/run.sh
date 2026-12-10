#!/usr/bin/env bash
# CI checks for this repo. Runs the same way on GitHub Actions and on your own machine:
#     tools/ci/run.sh            (from anywhere; needs bash, python3, openssl and docker)
# Nothing here touches a running service: every template is rendered with the fake values in
# tools/ci/ci.env into a temporary folder, and each config is checked with the same pinned image
# that runs it in production (nginx -t, caddy validate, nft -c, docker compose config).
# Prints one PASS / FAIL / SKIP line per check at the end; exit code 1 if any check failed.
set -uo pipefail
cd "$(dirname "$0")/../.." || exit 1
ROOT=$PWD
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
CI_ENV=$ROOT/tools/ci/ci.env

# Pinned helper images (multi-arch index digests). The service images come from the compose files.
NODE_IMG=node:24-alpine@sha256:0b019592717d952c939500c73f855a8441f7b6d0b9ad4b4cdcaf086c7de477c4
SHELLCHECK_IMG=koalaman/shellcheck-alpine:v0.11.0@sha256:9955be09ea7f0dbf7ae942ac1f2094355bb30d96fffba0ec09f5432207544002
ALPINE_IMG=alpine:3.23@sha256:469c9ea410b9215eaee7976ba6c0639039b444be8e5d638f7abbada189971eb2

RESULTS=()
FAILED=0
step() {   # step "name" command...  (exit 0 = PASS, 77 = SKIP, anything else = FAIL)
    local name=$1 rc
    shift
    [ -n "${GITHUB_ACTIONS:-}" ] && echo "::group::$name" || echo "== $name"
    "$@"
    rc=$?
    [ -n "${GITHUB_ACTIONS:-}" ] && echo "::endgroup::"
    case $rc in
        0) RESULTS+=("PASS  $name") ;;
        77) RESULTS+=("SKIP  $name") ;;
        *) RESULTS+=("FAIL  $name"); FAILED=1 ;;
    esac
}
image_of() { sed -n -E 's/^[[:space:]]*image:[[:space:]]*([^[:space:]#]+).*/\1/p' "$1" | head -n 1; }
files_with_shebang() { git ls-files -z | xargs -0 grep -l -I -E "^#!.*($1)" -- 2>/dev/null | grep -v '^tools/ci/run.sh$' || true; }

check_public() {
    python3 -I tools/check-public.py
}

python_syntax() {
    { git ls-files '*.py'; files_with_shebang 'python'; } | sort -u > "$TMP/py.txt"
    python3 -I - "$TMP/py.txt" "$TMP/pyc" <<'PY'
import os, py_compile, sys
files = [l.strip() for l in open(sys.argv[1]) if l.strip()]
bad = 0
for i, f in enumerate(files):
    try:
        py_compile.compile(f, cfile=os.path.join(sys.argv[2], "%d.pyc" % i), doraise=True)
    except py_compile.PyCompileError as e:
        bad += 1
        print(e.msg)
print("%d file(s), %d error(s)" % (len(files), bad))
sys.exit(1 if bad else 0)
PY
}

unit_tests() {
    local t rc=0
    for t in tests/test_*.py; do
        echo "-- $t"
        python3 -I -B "$t" || rc=1
    done
    return $rc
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

compose_config() {
    local f d rc=0
    for f in $(cd "$TMP/r" && find . -name compose.yaml | sort); do
        d=$TMP/r/${f%/compose.yaml}
        cp "$CI_ENV" "$d/.env"
        if docker compose --project-directory "$d" -f "$d/compose.yaml" config -q; then
            echo "ok   ${f#./}"
        else
            echo "FAIL ${f#./}"; rc=1
        fi
    done
    return $rc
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
    [ -f "$TMP/mtls/client.crt" ] || dummy_certs || return 1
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
    [ -f "$TMP/mtls/ca.crt" ] || dummy_certs || return 1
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

step "public check (gitleaks, IPv4, coordinates, denylist)" check_public
step "python syntax" python_syntax
step "unit tests" unit_tests
step "render templates with fake values" render_all
step "javascript syntax" js_syntax
step "docker compose config" compose_config
step "nginx -t (overlay)" nginx_test
step "caddy validate (VPS)" caddy_validate
step "nft -c (VPS firewall)" nft_check
step "shellcheck" shell_check
step "powershell parse" powershell_parse

echo
printf '%s\n' "${RESULTS[@]}"
[ $FAILED -eq 0 ] && echo "RESULT: PASS" || echo "RESULT: FAIL"
exit $FAILED
