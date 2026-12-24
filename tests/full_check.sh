#!/usr/bin/env bash
# The whole path with the real programs and a real model: pack a bundle, install
# it in a container that has no network, run `airgap-agent check`, then let the
# agent fix the bug in examples/discount-bug.
#
#   tests/full_check.sh [MODEL]      default: qwen3.5-4b. Needs Docker and about 7 GB of disk.
#
# Set IMAGE to try another distribution. The image needs Python for the last two steps.
set -euo pipefail

cd "$(dirname "$0")/.."
model=${1:-qwen3.5-4b}
image=${IMAGE:-python:3.12-slim}
work=$(mktemp -d)
box=""
cleanup() {
    [ -z "$box" ] || docker rm -f "$box" >/dev/null
    rm -rf "$work"
}
trap cleanup EXIT

PYTHONPATH=src python3 -m airgap_agent_kit pack --model "$model" --output "$work/bundle" | tee "$work/pack.log"
fingerprint=$(sed -n 's/^Fingerprint: *//p' "$work/pack.log")

docker pull --quiet "$image"
# --network none is the point. The extra rights are for the network recorder,
# which builds a second, private network namespace inside the container.
box=$(docker run --detach --network none --cap-add SYS_ADMIN --cap-add NET_ADMIN --device /dev/net/tun \
    --security-opt apparmor=unconfined --volume "$work/bundle:/usb:ro" --volume "$PWD/examples:/examples:ro" \
    "$image" sleep infinity)
docker exec "$box" /usb/install.sh --expect "$fingerprint"
docker exec "$box" airgap-agent check
docker exec "$box" bash -c '
    cp -r /examples/discount-bug /tmp/project && cd /tmp/project
    airgap-agent run "The tests in test_prices.py fail. Find the bug, fix it and run the tests." </dev/null
    echo "--- the tests, run by this script and not by the agent"
    python3 -m unittest'
