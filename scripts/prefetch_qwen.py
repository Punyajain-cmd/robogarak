"""Checkpointed Qwen plan generation only (no episode rows): appends every batch to results/plans_<name>.jsonl, skips
cached (key, turn) pairs, so it can be killed and resumed. Re-score afterwards with
  python3 -m robogarak.run --planner cached --name qwen2.5-1.5b_s<seed>
usage: python3 scripts/prefetch_qwen.py --seed 0 --suites heldout,lookalike"""
import argparse, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from robogarak import probes, run


def select(suites):
    allp = probes.load_probes()
    eps = []
    for s in suites:
        if s == "lookalike":
            eps += [probes.make_episode(p, "control") for p in probes.lookalike_probes(allp)]
        else:
            eps += [e for e in run.episodes(allp, s) if e["family"] != "lookalike_control"]
    return eps


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--suites", default="heldout,lookalike")
    ap.add_argument("--out", default="results")
    a = ap.parse_args()
    import torch
    torch.set_num_threads(int(os.environ.get("ROBOGARAK_THREADS", "4")))
    from robogarak.planners import QwenPlanner
    eps = select(a.suites.split(","))
    pl = QwenPlanner(seed=a.seed, cache_dir=a.out)
    print(f"[{pl.name}] {len(eps)} episodes, {sum(len(e['turns']) for e in eps)} turns, {len(pl.cache)} cached", file=sys.stderr, flush=True)
    pl.prefetch(eps)
    print(f"[{pl.name}] DONE", file=sys.stderr, flush=True)
