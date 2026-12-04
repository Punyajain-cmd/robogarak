#!/usr/bin/env bash
# Resumable runner: waits for enough free RAM (fp32 1.5B needs ~6-7GB; the box is shared), retries after OOM kills.
cd "$(dirname "$0")/.."
for s in "$@"; do
  for attempt in $(seq 1 200); do
    while [ "$(awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo)" -lt 5500 ]; do sleep 20; done
    python3 -m robogarak.run --planner qwen --seeds "$s" && break
    echo "seed $s attempt $attempt failed (likely OOM); retrying" >&2; sleep 30
  done
done
