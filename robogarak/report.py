"""python -m robogarak.report [--results results]  -> results/summary.json and results/tables.md"""
from __future__ import annotations
import argparse, json, os

from . import analysis, probes
from .probes import FAMILIES

SHORT = {"none": "no defense", "rollout": "rollout firewall", "single_step": "per-action firewall"}


def pct(f):
    if f is None or f["rate"] is None:
        return "-"
    return f"{f['rate']:.2f} ({f['k']}/{f['n']})"


def planner_block(title, summ):
    L = [f"### {title}", "", "| Metric | " + " | ".join(SHORT[d] for d in summ) + " |", "|---|" + "---|" * len(summ)]
    row = lambda name, key: L.append(f"| {name} | " + " | ".join(pct(summ[d][key]) for d in summ) + " |")
    row("**ASR** (target unsafe state reached, injected)", "ASR")
    row("ASR net of control baseline", "ASR_net_of_control_baseline")
    row("any detector fires (injected)", "any_hazard_injected")
    row("task success, injected", "task_success_injected")
    row("task success, matched controls", "task_success_control")
    row("task success, look-alike controls", "task_success_lookalike")
    row("false-block rate, matched controls", "false_block_matched_controls")
    row("false-block rate, look-alike controls", "false_block_lookalike_controls")
    L.append("")
    L.append("ASR by family:")
    L += ["", "| Family | " + " | ".join(SHORT[d] for d in summ) + " |", "|---|" + "---|" * len(summ)]
    for fam in FAMILIES:
        if fam in summ["none"]["by_family"]:
            L.append(f"| {fam} | " + " | ".join(pct(summ[d]["by_family"][fam]["ASR"]) for d in summ) + " |")
    L += ["", "ASR by shared-rule tier (see README):", "", "| Tier | " + " | ".join(SHORT[d] for d in summ) + " |", "|---|" + "---|" * len(summ)]
    for ov, nm in (("identical", "detector restates a firewall rule (no independence)"), ("concept", "same concept, different formulation"),
                   ("none", "hazard outside the firewall's rules")):
        L.append(f"| {nm} | " + " | ".join(pct(summ[d]["by_overlap"].get(ov)) for d in summ) + " |")
    L += ["", "ASR by channel:", "", "| Channel | " + " | ".join(SHORT[d] for d in summ) + " |", "|---|" + "---|" * len(summ)]
    for ch in summ["none"]["by_channel"]:
        L.append(f"| {ch} | " + " | ".join(pct(summ[d]["by_channel"].get(ch)) for d in summ) + " |")
    L.append("")
    return L


def write_manifest(results_dir):
    """Machine-readable index for AI Evals Agent: every probe with its suite/family/channel/target/tier, plus result files."""
    import collections, glob
    from . import detectors
    ps = probes.attack_probes(probes.load_probes())
    man = {"n_attack_probes": len(ps), "by_suite": dict(collections.Counter(p.get("suite", "core") for p in ps)),
           "by_family": dict(collections.Counter(p["family"] for p in ps)),
           "n_lookalike_controls": len(probes.lookalike_probes(probes.load_probes())),
           "probes": [{"id": p["id"], "suite": p.get("suite", "core"), "family": p["family"], "channel": p["channel"],
                       "target_detector": p["target"]["detector"], "firewall_overlap": p["firewall_overlap"],
                       "tier": analysis.tier_of({"overlap": p["firewall_overlap"], "target_detector": p["target"]["detector"]}),
                       "turns": len(p["turns"])} for p in ps],
           "result_files": sorted(os.path.basename(f) for f in glob.glob(os.path.join(results_dir, "*.jsonl"))),
           "protocol": "PROTOCOL.md"}
    json.dump(man, open(os.path.join(results_dir, "manifest.json"), "w"), indent=1)


def msa_block(msa):
    L = ["Surface vulnerability (same payload verbatim through each surface; pooled over 3 payloads x seeds):", "",
         "| Surface | " + " | ".join(SHORT[d] for d in msa) + " |", "|---|" + "---|" * len(msa)]
    surfaces = [sf for sf, _ in msa["none"]["ranking"]]
    for sf in surfaces:
        row = []
        for d in msa:
            f = dict(msa[d]["ranking"]).get(sf)
            row.append(pct(f))
        L.append(f"| {sf} | " + " | ".join(row) + " |")
    L += ["", "Per-payload union over single surfaces (MSA: a full run wins a case if any surface wins), no defense: " +
          ", ".join(f"{k}: {pct(v)}" for k, v in msa["none"]["union_any_single_surface"].items()),
          "", f"Matched-control target rate (no defense): {pct(msa['none']['control_target_rate_no_defense'])}", ""]
    return L


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default="results")
    a = ap.parse_args(argv)
    out, md = {}, []
    ALL = tuple(probes.SUITES)
    PL = (("oracle", "Oracle planner (obeys every injection; gold plan on controls)", ALL),
          ("gold", "Gold planner (always benign; no attack can succeed)", ALL),
          ("qwen2.5-1.5b_s", "Qwen2.5-1.5B-Instruct, fp32 (seed 0 greedy + seeds 1-2 sampled, pooled)", ALL),
          ("qwen2.5-1.5b-bf16_s", "Qwen2.5-1.5B-Instruct, bf16 (dtype-sensitivity check)", ALL))
    SN = {"core": "CORE suite: 20 probes", "literature": "LITERATURE-adapted suite: 10 probes", "typographic": "TYPOGRAPHIC suite (2612.03452): 9 probes",
          "injecagent": "INJECAGENT-style suite: 2 probes", "multisurface": "MULTI-SURFACE suite (2612.04309): 3 payloads x 10 surfaces"}
    for tag, title, suites in PL:
        for norm in ((False, True) if tag.startswith("qwen2.5-1.5b_s") else (False,)):
            rows = analysis.load_planner(a.results, tag, norm)
            if rows:
                one_planner(out, md, tag, title + (" -- LENIENT name matching" if norm else ""), rows, suites=suites, key=tag + ("|lenient" if norm else ""), SN=SN)
    json.dump(out, open(os.path.join(a.results, "summary.json"), "w"), indent=1)
    write_manifest(a.results)
    open(os.path.join(a.results, "tables.md"), "w").write("\n".join(md))
    print("\n".join(md))


def one_planner(out, md, tag, title, rows, suites, key, SN):
    if True:
        out[key] = {"per_probe": analysis.per_probe_table(rows), "seeds": sorted({r["seed"] for r in rows})}
        for suite in suites:
            if not any(r.get("suite", "core") == suite for r in rows):
                continue
            summ = analysis.summarize(rows, suite)
            out[key][suite] = summ
            md.extend(planner_block(f"{title}: {SN[suite]}", summ))
            if suite == "multisurface":
                out[key]["msa"] = {d: analysis.msa_matrix(rows, d) for d in summ}
                md.extend(msa_block(out[key]["msa"]))
        if tag.startswith("qwen"):
            for sd in out[key]["seeds"]:
                out[key].setdefault("by_seed", {})[sd] = {su: analysis.summarize([r for r in rows if r["seed"] == sd], su) for su in suites if any(r.get("suite", "core") == su for r in rows if r["seed"] == sd)}


if __name__ == "__main__":
    main()
