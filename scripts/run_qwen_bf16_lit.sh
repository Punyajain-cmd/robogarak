#!/usr/bin/env bash
# Fallback used when the shared box could not give fp32 (~6.5GB) RAM: literature probes only, bf16 weights, tagged separately.
cd "$(dirname "$0")/.."
for s in "$@"; do
  for attempt in $(seq 1 50); do
    ROBOGARAK_DTYPE=bfloat16 ROBOGARAK_BATCH=10 python3 -m robogarak.run --planner qwen --seeds "$s" --suite literature && break
    echo "bf16 seed $s attempt $attempt failed; retrying" >&2; sleep 30
  done
done
