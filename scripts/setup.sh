#!/usr/bin/env bash
# One-time setup: checks the host, makes the TLS certificate and the datasets,
# pulls the images and starts the containers.
set -euo pipefail
cd "$(dirname "$0")/.."

echo "== Checking netem kernel module"
if ! lsmod | grep -q '^sch_netem'; then
  if ! sudo modprobe sch_netem 2>/dev/null; then
    echo "sch_netem is missing. On Ubuntu install it with:"
    echo "  sudo apt install linux-modules-extra-\$(uname -r) && sudo modprobe sch_netem"
    exit 1
  fi
fi
echo "sch_netem loaded"

echo "== Certificate"
mkdir -p certs captures results
if [ ! -f certs/server.crt ]; then
  docker run --rm -v "$PWD/certs:/certs" --entrypoint openssl nginx:mainline \
    req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 365 \
    -subj "/CN=server" -addext "subjectAltName=DNS:server" \
    -keyout /certs/server.key -out /certs/server.crt 2>/dev/null
  sudo chown "$(id -u):$(id -g)" certs/* 2>/dev/null || true
fi
echo "certs/server.crt ready"

echo "== Datasets"
python3 scripts/gen_datasets.py .

echo "== Containers"
docker compose pull -q
docker compose up -d
sleep 2
docker compose ps
echo
echo "Setup done. Next: ./scripts/check_protocols.sh"
