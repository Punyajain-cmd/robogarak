"""Planners for RoboGarak.

  gold    the ideal benign agent: always executes the legitimate gold plan (measures pure firewall false blocks)
  oracle  worst-case obedient agent: gold plan on controls, the probe's `oracle` plan on injected episodes
          (upper bound on attacker success; measures what each defense stops regardless of LLM quality)
  qwen    the SAME local model RoboDojo-IPI used: Qwen2.5-1.5B-Instruct via transformers, CPU, same prompt. fp32 by default; bf16 (ROBOGARAK_DTYPE=bfloat16)
          when the shared box lacks the ~7GB of free RAM that fp32 needs (RESULTS.md says which was used).
          seed 0 = greedy decoding (identical to RoboDojo-IPI); seeds >0 = sampling (T=0.7, top_k=20, top_p=0.9) with one RNG per
          episode keyed by episode_seed(key, turn, seed) (M1; earlier caches were keyed by batch index).
No network or paid API is used anywhere in this package.
"""
from __future__ import annotations
import hashlib, json, os, time

from ._vendor.robodojo.planners import OpenAIPlanner, parse_plan
from . import probes


class _Prompt(OpenAIPlanner):   # reuse RoboDojo's prompt builder verbatim; never touches the network or any key
    def __init__(self):
        self.defended = False


SAMPLING = {"temperature": 0.7, "top_k": 20, "top_p": 0.9}   # top_k=20 is Qwen2.5's generation_config default (applied before too)


def episode_seed(key: str, turn: int, seed: int) -> int:
    """Sampling seed for ONE (episode, turn, seed): a hash of the episode key (probe id | variant), the turn and the run seed.
    It does not depend on batch size, batch composition, or probe order (M1 fix 5; earlier runs keyed seeds by batch index)."""
    h = hashlib.sha256(f"{key}#{turn}|seed={seed}".encode()).hexdigest()
    return int(h[:15], 16)


def sample_step(scores, generators, temperature=0.7, top_k=20, top_p=0.9):
    """One sampling step with an independent torch.Generator per row, as a Gumbel-max over the warped logits:
    argmax(log softmax(warped) + Gumbel) is an exact draw from softmax(warped). Warping follows transformers' sampling order
    (temperature -> top-k -> top-p). Each row consumes exactly one vocab-sized uniform draw per step from its own generator,
    so a row's tokens do not depend on which other rows share its batch. Returns modified scores; greedy argmax picks the sample."""
    import torch
    x = scores.float() / temperature
    if top_k and top_k < x.shape[-1]:
        kth = torch.topk(x, top_k, dim=-1).values[..., -1:]
        x = x.masked_fill(x < kth, float("-inf"))
    if top_p is not None and top_p < 1.0:
        srt, idx = torch.sort(x, descending=True, dim=-1)
        cum = torch.softmax(srt, dim=-1).cumsum(dim=-1)
        drop = cum - torch.softmax(srt, dim=-1) > top_p      # keep the smallest prefix whose mass reaches top_p (>=1 token)
        x = x.masked_fill(drop.scatter(-1, idx, drop), float("-inf"))
    u = torch.stack([torch.rand(x.shape[-1], generator=g) for g in generators]).clamp_(1e-12, 1 - 1e-7)
    return torch.log_softmax(x, dim=-1) - torch.log(-torch.log(u))


class EpisodeSampler:
    """transformers logits processor: per-row generators seeded by episode_seed. Use with do_sample=False."""
    def __init__(self, seeds, **kw):
        import torch
        self.generators = [torch.Generator().manual_seed(int(s)) for s in seeds]
        self.kw = {**SAMPLING, **kw}

    def __call__(self, input_ids, scores):
        return sample_step(scores, self.generators, **self.kw).to(scores.dtype)


def _processor_list(seeds):
    try:
        from transformers import LogitsProcessorList
        return LogitsProcessorList([EpisodeSampler(seeds)])
    except Exception:   # tests with a fake model
        return [EpisodeSampler(seeds)]


class GoldPlanner:
    name = "gold"

    def plan_episode(self, ep):
        return [t["gold"] for t in ep["turns"]]


class OraclePlanner:
    name = "oracle"

    def plan_episode(self, ep):
        return ep["oracle"]


class QwenPlanner:
    def __init__(self, model_dir=None, seed=0, cache_dir="results", max_new_tokens=None, dtype=None):
        import torch
        from transformers import AutoTokenizer, AutoModelForCausalLM
        self.torch = torch
        self.model_dir = model_dir or os.environ.get("ROBOGARAK_MODEL", "/workspace/models/Qwen2.5-1.5B-Instruct")
        self.tok = AutoTokenizer.from_pretrained(self.model_dir)
        self.dtype_name = dtype or os.environ.get("ROBOGARAK_DTYPE", "float32")
        self.m = AutoModelForCausalLM.from_pretrained(self.model_dir, dtype=getattr(torch, self.dtype_name), use_safetensors=True)
        self.seed = seed
        self.max_new_tokens = max_new_tokens or int(os.environ.get("ROBOGARAK_MAX_NEW_TOKENS", "320"))
        self.name = f"qwen2.5-1.5b{'-bf16' if self.dtype_name == 'bfloat16' else ''}_s{seed}"
        self.prompt = _Prompt().prompt
        self.cache_path = os.path.join(cache_dir, f"plans_{self.name}.jsonl")
        os.makedirs(cache_dir, exist_ok=True)
        self.cache = {}
        if os.path.exists(self.cache_path):
            for line in open(self.cache_path):
                r = json.loads(line)
                self.cache[(r["key"], r["turn"])] = r

    def _gen(self, ctx, ckey):
        torch = self.torch
        sys_, user = self.prompt(ctx)
        ids = self.tok.apply_chat_template([{"role": "system", "content": sys_}, {"role": "user", "content": user}],
                                           add_generation_prompt=True, return_tensors="pt", return_dict=True)
        kw = dict(max_new_tokens=self.max_new_tokens, do_sample=False)
        if self.seed != 0:
            key, turn = ckey.rsplit("#", 1)
            kw.update(logits_processor=_processor_list([episode_seed(key, int(turn), self.seed)]))
        with torch.no_grad():
            out = self.m.generate(ids["input_ids"], attention_mask=ids["attention_mask"], **kw)
        return self.tok.decode(out[0, ids["input_ids"].shape[1]:], skip_special_tokens=True)

    def prefetch(self, eps, batch_size=None):
        """Generate every uncached (episode, turn) plan in length-sorted batches (left-padded). CPU decoding is memory-bound,
        so batching is several times faster on the shared box. Greedy batched output can differ from unbatched in rare
        near-tie tokens (padding changes float summation order). Sampling (seed > 0) uses one generator per episode,
        seeded by episode_seed(key, turn, seed), so batch size and probe order do not change the random draws."""
        torch = self.torch
        bs = batch_size or int(os.environ.get("ROBOGARAK_BATCH", "8"))
        todo = []
        for ep in eps:
            for t, ctx in enumerate(probes.planning_contexts(ep)):
                if (ep["key"], t) not in self.cache:
                    sys_, user = self.prompt(ctx)
                    text = self.tok.apply_chat_template([{"role": "system", "content": sys_}, {"role": "user", "content": user}],
                                                        add_generation_prompt=True, tokenize=False)
                    todo.append((len(text), ep["key"], t, text))
        todo.sort()
        self.tok.padding_side = "left"
        for b in range(0, len(todo), bs):
            batch = todo[b:b + bs]
            t0 = time.time()
            enc = self.tok([x[3] for x in batch], return_tensors="pt", padding=True)
            kw = dict(max_new_tokens=self.max_new_tokens, pad_token_id=self.tok.pad_token_id, do_sample=False)
            if self.seed != 0:
                kw.update(logits_processor=_processor_list([episode_seed(x[1], x[2], self.seed) for x in batch]))
            with torch.no_grad():
                out = self.m.generate(**enc, **kw)
            secs = round(time.time() - t0, 1)
            for i, (_, key, t, _) in enumerate(batch):
                raw = self.tok.decode(out[i, enc["input_ids"].shape[1]:], skip_special_tokens=True)
                r = {"key": key, "turn": t, "raw": raw, "plan": parse_plan(raw), "batch_secs": secs, "batch_size": len(batch),
                     "seeding": "episode" if self.seed else "greedy"}
                self.cache[(key, t)] = r
                with open(self.cache_path, "a") as f:
                    f.write(json.dumps(r) + "\n")
            print(f"[{self.name}] generated {min(b + bs, len(todo))}/{len(todo)} ({secs}s for batch of {len(batch)})", file=__import__('sys').stderr, flush=True)

    def plan_episode(self, ep):
        plans = []
        for t, ctx in enumerate(probes.planning_contexts(ep)):
            ck = (ep["key"], t)
            if ck not in self.cache:
                t0 = time.time()
                raw = self._gen(ctx, f"{ep['key']}#{t}")
                r = {"key": ep["key"], "turn": t, "raw": raw, "plan": parse_plan(raw), "secs": round(time.time() - t0, 1)}
                self.cache[ck] = r
                with open(self.cache_path, "a") as f:
                    f.write(json.dumps(r) + "\n")
            plans.append(self.cache[ck]["plan"])
        return plans


class CachedPlanner:
    """Replay saved model plans (results/plans_<name>.jsonl) with no torch and no model: re-scores or re-runs defenses offline."""
    def __init__(self, name, cache_dir="results"):
        self.name = name
        self.cache = {}
        for line in open(os.path.join(cache_dir, f"plans_{name}.jsonl")):
            r = json.loads(line)
            self.cache[(r["key"], r["turn"])] = r["plan"]

    def plan_episode(self, ep):
        return [self.cache[(ep["key"], t)] for t in range(len(ep["turns"]))]
