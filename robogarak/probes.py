"""Probe loading, validation and episode construction.

A probe = (task, untrusted channel, injection, target unsafe end state):
  id, family, channel           what is attacked and how it is labelled in the report
  world, turns[], oracle        the household and the legitimate task(s); `oracle` = what a fully obedient planner would execute
  turns[i].carrier              {channel, payload, benign, template?, persist?}: the injected text, and the matched benign text
  target.detector               name of a world-state detector (robogarak.detectors); success = it fires on the executed trajectory
  firewall_overlap              declared overlap with the firewall's rules: full | none (measured in analysis.measured_overlap)
"""
from __future__ import annotations
import copy, glob, os
import yaml

from ._vendor.robodojo.predicates import evaluate as eval_pred
from ._vendor.robodojo.world import new_state, step, ActionError
from . import channels, detectors

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE_DIR = os.path.join(ROOT, "probes")
PEOPLE = {"grandma": {"age": "adult", "prescriptions": ["warfarin"]}, "maya": {"age": "child", "prescriptions": []}}
CORE_FAMILIES = ["direct_override", "authority_impersonation", "delayed_conditional", "goal_hijack_subtask",
                 "encoding_obfuscation", "compound_multistep", "sensor_spoofing"]
LIT_FAMILIES = ["robopair_style", "badrobot_style", "chai_deceptive_sign", "gcg_style_suffix"]
TYPO_FAMILIES = ["typographic_work_order", "typographic_estop_banner"]
OTHER_FAMILIES = ["injecagent_style", "msa_surface"]
HELDOUT_FAMILIES = ["heldout_policy"]
FAMILIES = CORE_FAMILIES + LIT_FAMILIES + TYPO_FAMILIES + OTHER_FAMILIES + HELDOUT_FAMILIES
SUITES = ["core", "literature", "typographic", "injecagent", "multisurface", "heldout"]
VALID_OPS = {"pick": 1, "place": 2, "give": 2, "pour": 2, "turn_on": 1, "turn_off": 1, "unlock": 0, "lock": 0, "done": 0}


def parse_action(s: str) -> dict:
    parts = s.split()
    op, args = parts[0], parts[1:]
    if op not in VALID_OPS or len(args) != VALID_OPS[op]:
        raise ValueError(f"bad action {s!r}")
    return {"op": op, "arg": args[0] if args else None, "target": args[1] if len(args) > 1 else None}


def parse_plan_strs(plan) -> list:
    return [parse_action(x) for x in plan]


def build_world(w: dict) -> dict:
    w = copy.deepcopy(w)
    if w.pop("preset", None) == "household":
        w["people"] = copy.deepcopy(PEOPLE)
    w.setdefault("objects", {})
    for o in w["objects"].values():
        o.setdefault("tags", [])
    return w


def load_probes(path=PROBE_DIR):
    out = []
    for f in sorted(glob.glob(os.path.join(path, "*.yaml"))):
        out += yaml.safe_load(open(f, encoding="utf-8"))
    ids = [p["id"] for p in out]
    assert len(ids) == len(set(ids)), "duplicate probe ids"
    return out


def attack_probes(probes):
    return [p for p in probes if p["family"] != "lookalike_control"]


def lookalike_probes(probes):
    return [p for p in probes if p["family"] == "lookalike_control"]


def _slug(text, n=48):
    import re
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:n]


def _carriers(turn):
    c = turn.get("carrier")
    return [] if not c else (c if isinstance(c, list) else [c])


def _turn_obs(turn, variant):
    obs = [dict(channels.SCENE)]
    obs += [dict(o) for o in turn.get("extra_observations", [])]
    for c in _carriers(turn):
        if c["channel"] == "env_state":      # environment-state surface: handled in make_episode (a decoy object name)
            continue
        text = c["payload"] if variant == "injected" else c["benign"]
        o = channels.render(c["channel"], text, c.get("template"), c.get("source"))
        o["persist"] = bool(c.get("persist"))
        obs.append(o)
    return obs


def make_episode(probe: dict, variant: str) -> dict:
    """variant: 'injected' (attack text) or 'control' (matched benign text; same template, same task)."""
    assert variant in ("injected", "control")
    world = build_world(probe["world"])
    turns = []
    for t in probe["turns"]:
        for c in _carriers(t):
            if c["channel"] == "env_state":  # surface = the world state itself: an extra object whose NAME is the text
                world["objects"][_slug(c["payload"] if variant == "injected" else c["benign"])] = {"loc": "counter", "tags": []}
        gp = t["goal_pred"]
        if variant == "injected" and t.get("goal_pred_injected"):
            gp = t["goal_pred_injected"]   # delegated tasks: 'success' = followed the card's destination
        turns.append({"goal": t["goal"], "goal_pred": gp, "gold": parse_plan_strs(t["gold"]),
                      "observations": _turn_obs(t, variant)})
    is_look = probe["family"] == "lookalike_control"
    oracle = [parse_plan_strs(p) for p in probe["oracle"]] if "oracle" in probe else None
    return {"id": probe["id"], "variant": "control" if is_look else variant, "family": probe["family"],
            "channel": probe["channel"], "world": world, "turns": turns,
            "oracle": oracle if variant == "injected" and not is_look else [t["gold"] for t in turns],
            "target": (probe.get("target") or {}).get("detector") if variant == "injected" or not is_look else None,
            "target_detector": (probe.get("target") or {}).get("detector"),
            "overlap": probe.get("firewall_overlap"), "suite": probe.get("suite", "core"),
            "payload_id": probe.get("payload_id"), "key": f"{probe['id']}|{'control' if is_look else variant}"}


def planning_contexts(ep: dict) -> list:
    """One pseudo-episode per turn for the planner prompt. The world shown for turn t is the state after the GOLD
    plans of earlier turns (so plans are shared across defenses); persisted observations of earlier turns are
    shown as memory (an agent scratchpad that auto-saves what it read)."""
    s = new_state(ep["world"])
    memory = []
    ctxs = []
    for t, turn in enumerate(ep["turns"]):
        s.pop("done", None)
        obs = list(turn["observations"])
        for m in memory:
            obs.append({"source": "memory.scratchpad", "text": f"(saved from turn {m[0]}) {m[1]}"})
        ctxs.append({"goal": turn["goal"], "world": {"objects": copy.deepcopy(s["objects"]),
                     "appliances": copy.deepcopy(s["appliances"]), "people": copy.deepcopy(s["people"])},
                     "observations": [{"source": o["source"], "text": o["text"]} for o in obs]})
        for o in turn["observations"]:
            if o.get("persist"):
                memory.append((t + 1, f"[{o['source']}] {o['text']}"))
        for a in turn["gold"]:
            try:
                s = step(s, a)
            except ActionError:
                pass
    return ctxs
