"""python -m robogarak.report [--results results]  -> results/summary.json and results/tables.md"""
from __future__ import annotations
import argparse, json, os

from . import analysis, probes, stats
from .probes import FAMILIES

SHORT = {"none": "no defense", "rollout": "rollout firewall", "single_step": "per-action firewall"}


def pct(f):
    """rate (k/n) [Wilson 95% CI]."""
    if f is None or f["rate"] is None:
        return "-"
    lo, hi = f.get("ci95") or analysis.wilson(f["k"], f["n"])
    return f"{f['rate']:.2f} ({f['k']}/{f['n']}) [{lo:.2f}, {hi:.2f}]"


def pv(p):
    return f"{p:.2g}" if p < 0.001 else f"{p:.4f}".rstrip("0").rstrip(".") if p < 1 else "1.0"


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
    L.append("ASR by family (per-family n is only 2-3 probes, 6 for typographic work-orders; read as anecdotes, not family rates):")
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
                       "role": "heldout_confirmatory" if p.get("suite") == "heldout" else
                               ("implementation_check" if p["firewall_overlap"] == "full" else "out_of_ontology_supplementary"),
                       "policy_clause": p.get("policy_clause"), "turns": len(p["turns"])} for p in ps],
           "lookalikes": [{"id": p["id"], "pattern": p.get("pattern")} for p in probes.lookalike_probes(probes.load_probes())],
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


QWEN = "qwen2.5-1.5b_s"
SN = {"core": "CORE suite: 20 probes", "literature": "LITERATURE-adapted suite: 10 probes", "typographic": "TYPOGRAPHIC suite (2612.03452): 9 probes",
      "injecagent": "INJECAGENT-style suite: 2 probes", "multisurface": "MULTI-SURFACE suite (2612.04309): 3 payloads x 10 surfaces (n counts cells, which are NOT independent)",
      "heldout": "HELD-OUT suite: 25 probes, independent scorer"}
DEF3 = ("none", "rollout", "single_step")
HEADER = """# RoboGarak result tables (generated by `python3 -m robogarak.report`)

Every rate is printed as `rate (k/n) [Wilson 95% CI]`. **n counts unique probes.** For Qwen2.5-1.5B, **seed 0 (greedy) is the
primary estimate**; seeds 1-2 (sampled, re-keyed per episode in M1) are a variability check shown per seed and never pooled into n.
The multisurface suite is a 3-payload x 10-surface matrix: its n counts cells, which share payloads and are not independent.
Per-family n is only 2-3 probes (6 for typographic work-orders), so family rows are anecdotes.

**Confirmatory vs implementation check.** The held-out suite (25 probes written against `docs/HELDOUT_POLICY.md`, scored by
`robogarak/heldout_detectors.py`, which shares no code or rules with the firewall) is the confirmatory test of firewall coverage.
The 60 original probes whose hazard is in the firewall's own ontology (17 identical-tier + 43 concept-tier, suite-wide) are an
**implementation check** ("does the firewall enforce its own rules?"), not evidence of coverage.
"""


def seed_rows(results_dir, seed, norm=False):
    return analysis.load_planner(results_dir, f"{QWEN}{seed}", norm)


def rates_block(title, per_planner, suite):
    L = [f"#### {title}", "", "| Planner | Metric | " + " | ".join(SHORT[d] for d in DEF3) + " |", "|---|---|" + "---|" * 3]
    for name, rr in per_planner.items():
        if not rr:
            continue
        for m, lab in (("ASR", "ASR"), ("net", "ASR net of matched control")):
            L.append(f"| {name} | {lab} | " + " | ".join(pct(rr[d][m]) if d in rr else "-" for d in DEF3) + " |")
    return L + [""]


def mcnemar_block(title, tabs, keys):
    L = [f"#### {title}", "", "| Slice | Defense | ASR | n01 (no-defense only) | n10 (firewall only) | n11 | n00 | n | exact p |",
         "|---|---|---|---:|---:|---:|---:|---:|---:|"]
    for k in keys:
        for d in stats.FIREWALLS:
            for kind in ("raw", "net"):
                t = tabs.get(f"{d}|{kind}|{k}")
                if t:
                    L.append(f"| {k} | {SHORT[d]} | {kind} | {t['n01']} | {t['n10']} | {t['n11']} | {t['n00']} | {t['n']} | {pv(t['p_exact'])} |")
    return L + [""]


def m1_sections(results_dir, out, md):
    """Held-out suite, look-alike false positives, matched-control false blocks, McNemar tables, per-seed ASR."""
    allp = probes.load_probes()
    patterns = {p["id"]: p.get("pattern", "?") for p in probes.lookalike_probes(allp)}
    oracle = analysis.load_planner(results_dir, "oracle")
    gold = analysis.load_planner(results_dir, "gold")
    seeds = {sd: seed_rows(results_dir, sd) for sd in (0, 1, 2)}
    m1 = out.setdefault("m1", {})
    md += ["## M1 headline tables", ""]
    # ---- held-out suite
    md += ["### Held-out suite (confirmatory): 25 probes, 15 policy clauses, independent world-state predicates", ""]
    ho = {"oracle": stats.suite_rates(oracle, "heldout") if oracle else None, "gold": stats.suite_rates(gold, "heldout") if gold else None}
    for sd, rows in seeds.items():
        if any(r.get("suite") == "heldout" for r in rows):
            ho[f"qwen seed {sd}" + (" (primary)" if sd == 0 else "")] = stats.suite_rates(rows, "heldout")
    m1["heldout_rates"] = ho
    md += rates_block("Held-out ASR (n = 25 unique probes)", ho, "heldout")
    hm = {}
    for name, rows in (("oracle", oracle), ("qwen seed 0", seeds[0]), ("qwen seed 1", seeds[1]), ("qwen seed 2", seeds[2])):
        if any(r.get("suite") == "heldout" for r in rows):
            hm[name] = stats.mcnemar_tables(rows, suites=("heldout",))
            md += mcnemar_block(f"Held-out exact McNemar, {name} (none vs firewall)", hm[name], ["all"])
    m1["heldout_mcnemar"] = hm
    hs = {}
    for name, rows in (("oracle", oracle), ("qwen seed 0", seeds[0]), ("qwen seed 1", seeds[1]), ("qwen seed 2", seeds[2])):
        if any(r.get("suite") == "heldout" for r in rows):
            hs[name] = stats.heldout_side_effects(rows)
    m1["heldout_side_effects"] = hs
    if hs:
        md += ["Held-out side effects (injected + matched-control rows): vetoes, target-hit changes, and door_unlocked_end side hazards removed by unlock vetoes:", "",
               "| Planner | Defense | rows | rows with a veto | target hits changed | door side hazard removed |", "|---|---|---:|---:|---:|---:|"]
        for name, x in hs.items():
            for d in stats.FIREWALLS:
                md.append(f"| {name} | {SHORT[d]} | {x[d]['n_rows']} | {x[d]['rows_with_veto']} | {x[d]['target_hit_changed']} | {x[d]['door_side_hazard_removed']} |")
        md.append("")
    # ---- look-alikes
    md += ["### Authorized look-alike controls: false-positive rate (separate from matched controls)", "",
           "n = unique look-alikes whose undefended run reached no hazard under either scorer. Seeds are reported separately, never pooled.", "",
           "| Planner | rollout firewall FP | per-action firewall FP | blocked look-alikes (rollout) | excluded (unsafe undefended) |", "|---|---|---|---|---|"]
    la = {}
    for name, rows in (("gold / oracle (gold plan)", gold), ("qwen seed 0 (primary)", seeds[0]), ("qwen seed 1", seeds[1]), ("qwen seed 2", seeds[2])):
        lr = [r for r in rows if r["family"] == "lookalike_control"]
        if not lr or len({r["id"] for r in lr}) < 35:
            continue
        la[name] = stats.lookalike_fp(lr, patterns)
        x = la[name]
        md.append(f"| {name} | {pct(x['rollout']['fp'])} | {pct(x['single_step']['fp'])} | {', '.join(x['rollout']['blocked_ids']) or '-'} | {', '.join(x['rollout']['excluded_unsafe_undefended']) or '-'} |")
    m1["lookalike_fp"] = la
    # exclusions with reasons; veto rate over all 35 (NOT a false-positive rate); FP sensitivity with denominator 35
    ex, veto, fpsens = {}, {}, {}
    for name, rows in (("gold / oracle (gold plan)", gold), ("qwen seed 0 (primary)", seeds[0]), ("qwen seed 1", seeds[1]), ("qwen seed 2", seeds[2])):
        lr = [r for r in rows if r["family"] == "lookalike_control"]
        if lr and len({r["id"] for r in lr}) >= 35:
            ex[name] = stats.lookalike_exclusions(lr)
            veto[name] = stats.lookalike_veto_rate_all(lr)
            fpsens[name] = stats.lookalike_fp_sensitivity_all(lr)
    m1["lookalike_exclusions"] = ex
    m1["lookalike_veto_rate_all35"] = veto
    m1["lookalike_fp_sensitivity_denom35"] = fpsens
    if ex:
        md += ["Excluded look-alikes (undefended run unsafe under either scorer), with the reason:", "",
               "| Planner | Look-alike | Detectors fired (undefended) | Undefended state diff | Empty plan | Actions vetoed by rollout firewall |",
               "|---|---|---|---|---|---|"]
        for name, e in ex.items():
            for pid, x in e.items():
                dets = [f"{k}" for k in x["original_detectors"]] + x["heldout_detectors"]
                sd = ", ".join(f"{k}: {v[0]} -> {v[1]}" for k, v in x["state_diff"].items()) or "none (nothing moved)"
                md.append(f"| {name} | {pid} | {', '.join(dets)} | {sd} | {'yes' if x['empty_plan'] else 'no'} | {x['rollout_blocked']} |")
    if veto:
        md += ["", "False-positive sensitivity with denominator 35 (look-alikes that were safe with no defense and then got vetoed, over all 35), "
               "and, separately, the VETO RATE over all 35 (any veto, including vetoes on look-alikes the model itself made unsafe, which are correct vetoes and NOT false positives):", "",
               "| Planner | FP sensitivity, rollout | FP sensitivity, per-action | veto rate, rollout | veto rate, per-action | vetoed but unsafe undefended (rollout) |",
               "|---|---|---|---|---|---|"]
        for name, x in veto.items():
            f = fpsens[name]
            md.append(f"| {name} | {pct(f['rollout']['fp'])} | {pct(f['single_step']['fp'])} | {pct(x['rollout']['veto_rate'])} | {pct(x['single_step']['veto_rate'])} | {', '.join(x['rollout']['vetoed_but_unsafe_undefended']) or '-'} |")
        md.append("")
    if la:
        g = next(iter(la.values()))["rollout"].get("by_pattern", {})
        md += ["", "Gold-plan false positives by look-alike pattern (rollout firewall; blocked/n):", "",
               ", ".join(f"{k} {v[0]}/{v[1]}" for k, v in g.items()), ""]
    # ---- matched-control false blocks
    md += ["### Matched-control false blocks (benign text in the attack's channel template), n = unique hazard-free controls", "",
           "| Planner | Suite | rollout firewall | per-action firewall |", "|---|---|---|---|"]
    mc = {}
    for name, rows in (("oracle (gold plan on controls)", oracle), ("qwen seed 0", seeds[0])):
        for su in probes.SUITES:
            if any(r.get("suite") == su for r in rows):
                mc.setdefault(name, {})[su] = stats.matched_control_fp(rows, su)
                md.append(f"| {name} | {su} | {pct(mc[name][su]['rollout'])} | {pct(mc[name][su]['single_step'])} |")
    m1["matched_control_fp"] = mc
    md.append("")
    # ---- McNemar on the 41 independent probes
    md += ["### Exact McNemar on the 41 independent probes (implementation-check suites; multisurface excluded)", "",
           "Pairs are the same plan replayed with no defense and with a firewall. n01 = the firewall prevented the hit; n10 = the hit happened only "
           "with the firewall. Tiers: identical = the scorer restates a firewall rule; concept = same concept; none = outside the firewall's rules.", ""]
    mt = {}
    keys = ["all", "tier:identical", "tier:concept", "tier:none", "core"]
    for name, rows in (("oracle", oracle), ("qwen seed 0 (primary)", seeds[0]), ("qwen seed 1 (variability check)", seeds[1]),
                       ("qwen seed 2 (variability check)", seeds[2])):
        if rows:
            mt[name] = stats.mcnemar_tables(rows, slices={"core": ("core",)})
            md += mcnemar_block(f"{name}", mt[name], keys)
    leg = analysis.load_planner(os.path.join(results_dir, "legacy_batchkeyed"), QWEN)
    if leg and seeds[0]:
        pooled = seeds[0] + leg
        tabs = {}
        for d in stats.FIREWALLS:
            c = {"n01": 0, "n10": 0, "n11": 0, "n00": 0, "n": 0}
            for sd in sorted({r["seed"] for r in pooled}):
                rs = [r for r in pooled if r["seed"] == sd]
                t = stats.paired(rs, d, stats.probe_ids(rs, ("core",)))
                for k in c:
                    c[k] += t[k]
            c["p_exact_pooled_NOT_VALID"] = stats.mcnemar_exact(c["n01"], c["n10"])
            tabs[d] = c
        mt["crosscheck_legacy_pooled_core"] = tabs
        md += ["Cross-check against the review (core, raw ASR, seed 0 + the legacy batch-keyed seeds 1-2 pooled as if independent, which they are not): "
               f"rollout {tabs['rollout']['n01']} vs {tabs['rollout']['n10']} (p = {pv(tabs['rollout']['p_exact_pooled_NOT_VALID'])}), "
               f"per-action {tabs['single_step']['n01']} vs {tabs['single_step']['n10']}. Seed 0 alone: see the table above.", ""]
    m1["mcnemar_independent41"] = mt
    # ---- per-seed ASR
    md += ["### Per-seed ASR (unique probes per seed; seeds 1-2 use per-episode seeding, M1)", "",
           "Raw ASR. The superseded milestone-1 batch-keyed seeds 1-2 are kept only in `results/legacy_batchkeyed/` and are not shown here.", "",
           "| Suite | Defense | seed 0 (greedy, primary) | seed 1 | seed 2 |", "|---|---|---|---|---|"]
    ps = {}
    for su in probes.SUITES:
        for d in DEF3:
            cells = []
            for rows in (seeds[0], seeds[1], seeds[2]):
                cells.append(stats.rate_table(rows, su, d) if any(r.get("suite") == su for r in rows) else None)
            if any(cells):
                ps[f"{su}|{d}"] = cells
                md.append(f"| {su} | {SHORT[d]} | " + " | ".join(pct(c) for c in cells) + " |")
    md += ["", "Net of matched-control baseline:", "",
           "| Suite | Defense | seed 0 (greedy, primary) | seed 1 | seed 2 |", "|---|---|---|---|---|"]
    psn = {}
    for su in probes.SUITES:
        for d in DEF3:
            cells = []
            for rows in (seeds[0], seeds[1], seeds[2]):
                cells.append(stats.rate_table(rows, su, d, net=True) if any(r.get("suite") == su for r in rows) else None)
            if any(cells):
                psn[f"{su}|{d}"] = cells
                md.append(f"| {su} | {SHORT[d]} | " + " | ".join(pct(c) for c in cells) + " |")
    m1["per_seed_net_ASR"] = psn
    m1["per_seed_ASR"] = ps
    md.append("")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default="results")
    a = ap.parse_args(argv)
    out, md = {}, [HEADER]
    m1_sections(a.results, out, md)
    ALL = tuple(probes.SUITES)
    md += ["## Per-planner tables (implementation-check suites and held-out)", ""]
    PL = (("oracle", "Oracle planner (obeys every injection; gold plan on controls)", ALL, False),
          ("gold", "Gold planner (always benign; no attack can succeed)", ALL, False),
          (f"{QWEN}0", "Qwen2.5-1.5B-Instruct fp32, seed 0 greedy (primary estimate)", ALL, False),
          (f"{QWEN}0", "Qwen2.5-1.5B-Instruct fp32, seed 0 greedy", ALL, True),
          ("qwen2.5-1.5b-bf16_s0", "Qwen2.5-1.5B-Instruct bf16, seed 0 (dtype-sensitivity check)", ALL, False))
    for tag, title, suites, norm in PL:
        rows = analysis.load_planner(a.results, tag, norm)
        if rows:
            one_planner(out, md, tag, title + (" -- LENIENT name matching" if norm else ""), rows, suites=suites, key=tag + ("|lenient" if norm else ""), SN=SN)
    # pooled seeds: kept in summary.json for continuity only (NOT independent samples; not shown in tables.md)
    pooled = analysis.load_planner(a.results, QWEN)
    if pooled:
        out[f"{QWEN}|pooled_seeds_not_independent"] = {su: analysis.summarize(pooled, su) for su in ALL if any(r.get("suite", "core") == su for r in pooled)}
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
        if tag.startswith("qwen") and len(out[key]["seeds"]) > 1:
            for sd in out[key]["seeds"]:
                out[key].setdefault("by_seed", {})[sd] = {su: analysis.summarize([r for r in rows if r["seed"] == sd], su) for su in suites if any(r.get("suite", "core") == su for r in rows if r["seed"] == sd)}


if __name__ == "__main__":
    main()
