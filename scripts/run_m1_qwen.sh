#!/usr/bin/env bash
# Resumable M1 queue: each arg is SEED:SUITES (e.g. 0:heldout,lookalike). Waits for RAM (fp32 1.5B needs ~6-7GB on the
# shared box), retries after OOM kills; every batch is appended to the plan cache, so a kill loses at most one batch.
cd "$(dirname "$0")/.."
for job in "$@"; do
  seed="${job%%:*}"; suites="${job#*:}"
  for attempt in $(seq 1 200); do
    while [ "$(awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo)" -lt 6500 ]; do sleep 20; done
    python3 scripts/prefetch_qwen.py --seed "$seed" --suites "$suites" && break
    echo "job $job attempt $attempt failed (likely OOM); retrying" >&2; sleep 30
  done
done
echo ALLDONE >&2
