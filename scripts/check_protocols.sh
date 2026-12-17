#!/usr/bin/env bash
# Milestone 1: confirm that the server really speaks HTTP/1.1, HTTP/2 and HTTP/3,
# and that netem works on both sides.
set -uo pipefail
cd "$(dirname "$0")/.."

echo "== Versions"
docker exec hv-server nginx -v 2>&1
docker exec hv-server openssl version
docker exec hv-client curl -V | head -1
docker exec hv-client curl -V | grep -o 'HTTP3' >/dev/null && echo "curl has HTTP3" || echo "!! curl has NO HTTP3"

echo "== Protocols (expect 1.1, 2, 3)"
ok=1
for p in --http1.1 --http2 --http3-only; do
  v=$(docker exec hv-client curl -sk $p -o /dev/null -w '%{http_version}' https://server/T/tiny_000.bin)
  echo "  curl $p -> HTTP/$v"
  case "$p:$v" in --http1.1:1.1|--http2:2|--http3-only:3) ;; *) ok=0 ;; esac
done

echo "== netem (expect ~100 ms RTT)"
for c in hv-client-net hv-server-net; do
  docker exec $c tc qdisc replace dev eth0 root netem delay 50ms || ok=0
done
docker exec hv-client-net ping -c 3 -q server | tail -1
for c in hv-client-net hv-server-net; do
  docker exec $c tc qdisc del dev eth0 root 2>/dev/null
done

[ $ok = 1 ] && echo "ALL GOOD" || { echo "SOMETHING FAILED (see above)"; exit 1; }
