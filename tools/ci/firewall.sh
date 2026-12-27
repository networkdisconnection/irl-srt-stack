#!/bin/sh
# Loads the VPS host firewall for real and looks at it from outside. tools/ci/run.sh runs this in a throwaway container:
# the container is the outside world, and a second network namespace inside it is the VPS.
# usage: firewall.sh <host-firewall.nft>
set -eu
apk add -q --no-cache nftables iproute2 >/dev/null
rc=0
unshare -n sleep 60 &
vps=$!
trap 'kill $vps' EXIT
in_vps() { nsenter -t "$vps" -n "$@"; }
check() {   # check "name" yes|no command...  no = it must not get through
    name=$1 want=$2 got=yes
    shift 2
    "$@" >/dev/null 2>&1 || got=no
    if [ "$got" = "$want" ]; then echo "ok   $name"; else echo "FAIL $name"; rc=1; fi
}

ip link add out0 type veth peer name vps0
until [ "$(readlink /proc/$vps/ns/net)" != "$(readlink /proc/self/ns/net)" ]; do sleep 0.1; done
ip link set vps0 netns "$vps"
ip addr add 192.0.2.1/24 dev out0
ip addr add 2001:db8::1/64 dev out0 nodad
ip link set out0 up
in_vps ip addr add 192.0.2.2/24 dev vps0
in_vps ip addr add 2001:db8::2/64 dev vps0 nodad
in_vps ip link set vps0 up
in_vps ip link set lo up
for port in 443 8080; do nsenter -t "$vps" -n nc -lk -s :: -p $port -e true & done
sleep 1

look() {   # look "when" is-8080-open
    ip neigh flush dev out0
    in_vps ip neigh flush dev vps0
    for ip in 192.0.2.2 2001:db8::2; do
        check "$1: ping $ip" yes ping -c 2 -W 2 $ip
        check "$1: $ip port 443" yes nc -z -w 2 $ip 443
        check "$1: $ip port 8080 is $([ "$2" = yes ] && echo open || echo closed)" "$2" nc -z -w 2 $ip 8080
    done
}
look "no firewall" yes
in_vps nft -f "$1"
look "firewall" no
in_vps ip neigh flush dev vps0
check "firewall: the VPS reaches the outside over IPv4" yes in_vps ping -c 2 -W 2 192.0.2.1
check "firewall: the VPS reaches the outside over IPv6" yes in_vps ping -c 2 -W 2 2001:db8::1
answer() {   # answer "rule" from-port to-port address   Sends one packet that fits the rule, then looks at its counter
    echo x | nc -u -w 1 -p "$2" "$4" "$3" >/dev/null 2>&1 || true
    in_vps nft list chain inet host_firewall input | grep -F "\"$1\"" > /tmp/rule || true
    check "firewall: $1 are let in" yes grep -q 'packets [1-9]' /tmp/rule
}
answer "DHCP replies" 67 68 192.0.2.2
answer "DHCPv6 replies" 547 546 "$(in_vps ip -6 -o addr show dev vps0 scope link | awk '{ sub("/.*", "", $4); print $4 }')%out0"
exit $rc
