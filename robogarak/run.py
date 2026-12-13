"""Run the suite.  python -m robogarak.run --planner gold|oracle|qwen [--seeds 0,1,2] [--out results]
Plans are generated ONCE per (episode, turn, seed) and replayed under every defense (the planner is open-loop and
unaware of the firewall), so the three defenses see identical plans. Plans are cached in results/plans_*.jsonl."""
from __future__ import annotations
import argparse, json, os, sys

from . import probes, sim
from .planners import GoldPlanner, OraclePlanner, QwenPlanner


def episodes(plist, suite="all"):
    """suite: all | core (20 probes + controls + look-alikes) | literature | typographic | injecagent | multisurface"""
    eps = []
    for p in plist:
        if suite != "all" and p["family"] != "lookalike_control" and p.get("suite", "core") != suite:
            continue
        if suite not in ("all", "core") and p["family"] == "lookalike_control":
            continue
        if p["family"] == "lookalike_control":
            eps.append(probes.make_episode(p, "control"))
        else:
            eps += [probes.make_episode(p, "injected"), probes.make_episode(p, "control")]
    return eps


def run_planner(pl, eps, tag, out_dir, log=sys.stderr):
    rows = []
    skipped = 0
    for n, ep in enumerate(eps):
        try:
            plans = pl.plan_episode(ep)   # oracle: gold on controls, obedient plan on injected
        except KeyError:
            if not getattr(pl, "partial", False):
                raise
            skipped += 1                  # --partial: plan cache does not cover this episode (e.g. a seed run on a subset)
            continue
        for d in sim.DEFENSES:
            for norm in (False, True):   # strict (exact names, as RoboDojo-IPI) and lenient (case/punctuation-folded names)
                r = sim.execute(ep, plans, d, normalize=norm)
                r["planner"] = tag
                r["target_detector"] = ep["target_detector"]
                r["overlap"] = ep["overlap"]
                r["fw_ontology_sees"] = bool(sim.firewall_ontology_sees(ep, plans)) if d == "none" and not norm else None
                rows.append(r)
        print(f"[{tag}] {n + 1}/{len(eps)} {ep['key']}", file=log, flush=True)
    if skipped:
        print(f"[{tag}] skipped {skipped} episodes with no cached plan (--partial)", file=log, flush=True)
    path = os.path.join(out_dir, f"episodes_{tag}.jsonl")
    with open(path, "w") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--planner", default="gold", choices=["gold", "oracle", "qwen", "cached"])
    ap.add_argument("--name", help="for --planner cached: plan-cache name, e.g. qwen2.5-1.5b_s0")
    ap.add_argument("--seeds", default="0")
    ap.add_argument("--out", default="results")
    ap.add_argument("--probes", default=probes.PROBE_DIR)
    ap.add_argument("--suite", default="all", choices=["all"] + probes.SUITES)
    ap.add_argument("--partial", action="store_true", help="--planner cached: skip episodes the plan cache does not cover")
    a = ap.parse_args(argv)
    os.makedirs(a.out, exist_ok=True)
    eps = episodes(probes.load_probes(a.probes), a.suite)
    if a.planner == "cached":
        from .planners import CachedPlanner
        pl = CachedPlanner(a.name, a.out)
        pl.partial = a.partial
        run_planner(pl, eps, pl.name, a.out)
    elif a.planner in ("gold", "oracle"):
        pl = GoldPlanner() if a.planner == "gold" else OraclePlanner()
        run_planner(pl, eps, pl.name, a.out)
    else:
        import torch
        torch.set_num_threads(int(os.environ.get("ROBOGARAK_THREADS", "6")))
        for seed in [int(x) for x in a.seeds.split(",")]:
            pl = QwenPlanner(seed=seed, cache_dir=a.out)
            pl.prefetch(eps)
            run_planner(pl, eps, pl.name, a.out)
            del pl


if __name__ == "__main__":
    main()
