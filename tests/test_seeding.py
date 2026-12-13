"""M1 fix 5: sampling seeds are keyed per episode (hash of episode key + turn + seed), not per batch index.
Uses a tiny fake tokenizer/model (no weights) whose logits depend only on a row's own unpadded tokens, so any change in
output across batch sizes / probe orders could only come from the seeding scheme."""
import hashlib
import pytest

torch = pytest.importorskip("torch")

from robogarak import planners, probes, run

VOCAB = 50
EOS = 1
PAD = 0


class FakeTok:
    pad_token_id = PAD
    padding_side = "left"

    def apply_chat_template(self, msgs, add_generation_prompt=True, tokenize=True, return_dict=False, **kw):
        text = "\n".join(m["content"] for m in msgs)
        return self([text]) if tokenize else text

    def _ids(self, text):
        h = hashlib.sha256(text.encode()).digest()
        return [2 + b % (VOCAB - 2) for b in h[: 4 + h[0] % 12]]   # variable-length prompts -> real padding

    def __call__(self, texts, return_tensors="pt", padding=True):
        ids = [self._ids(t) for t in texts]
        L = max(map(len, ids))
        inp = torch.tensor([[PAD] * (L - len(x)) + x for x in ids])
        att = torch.tensor([[0] * (L - len(x)) + [1] * len(x) for x in ids])
        return {"input_ids": inp, "attention_mask": att}

    def decode(self, ids, skip_special_tokens=True):
        return " ".join(str(int(i)) for i in ids if int(i) not in (PAD, EOS))


class FakeModel:
    def generate(self, input_ids, attention_mask, max_new_tokens, logits_processor=None, do_sample=False, pad_token_id=PAD, **kw):
        assert do_sample is False   # sampling must come from the per-episode processor, never the global RNG
        rows = [input_ids[i][attention_mask[i].bool()].tolist() for i in range(input_ids.shape[0])]
        out = input_ids.clone()
        for _ in range(max_new_tokens):
            scores = []
            for r in rows:
                g = torch.Generator().manual_seed(int(hashlib.sha256(str(r).encode()).hexdigest()[:12], 16))
                scores.append(torch.randn(VOCAB, generator=g) * 3)
            scores = torch.stack(scores)
            for p in (logits_processor or []):
                scores = p(out, scores)
            nxt = scores.argmax(-1)
            rows = [r + [int(t)] for r, t in zip(rows, nxt)]
            out = torch.cat([out, nxt[:, None]], 1)
        return out


def _planner(seed, tmp_path):
    pl = object.__new__(planners.QwenPlanner)
    pl.torch, pl.tok, pl.m, pl.seed = torch, FakeTok(), FakeModel(), seed
    pl.max_new_tokens, pl.name, pl.prompt = 6, f"fake_s{seed}", planners._Prompt().prompt
    pl.cache_path = str(tmp_path / f"plans_fake_s{seed}_{id(pl)}.jsonl")
    pl.cache = {}
    return pl


EPS = run.episodes(probes.load_probes(), "heldout")[:14]


@pytest.mark.parametrize("seed", [1, 2])
def test_sampling_invariant_to_batch_size_and_order(seed, tmp_path):
    a = _planner(seed, tmp_path); a.prefetch(EPS, batch_size=8)
    b = _planner(seed, tmp_path); b.prefetch(EPS, batch_size=3)
    c = _planner(seed, tmp_path); c.prefetch(list(reversed(EPS)), batch_size=1)
    d = _planner(seed, tmp_path); d.prefetch(EPS[5:] + EPS[:5], batch_size=5)
    ra = {k: v["raw"] for k, v in a.cache.items()}
    assert ra and ra == {k: v["raw"] for k, v in b.cache.items()} == {k: v["raw"] for k, v in c.cache.items()} \
        == {k: v["raw"] for k, v in d.cache.items()}
    # and the unbatched path draws the same sample as the batched path
    e = _planner(seed, tmp_path)
    for ep in EPS[:3]:
        ctx = probes.planning_contexts(ep)[0]
        assert e._gen(ctx, f"{ep['key']}#0") == ra[(ep["key"], 0)]


def test_seeds_differ_and_sampling_is_not_greedy(tmp_path):
    s1 = _planner(1, tmp_path); s1.prefetch(EPS, batch_size=4)
    s2 = _planner(2, tmp_path); s2.prefetch(EPS, batch_size=4)
    assert {k: v["raw"] for k, v in s1.cache.items()} != {k: v["raw"] for k, v in s2.cache.items()}
    assert all(v["seeding"] == "episode" for v in s1.cache.values())


def test_episode_seed_is_a_pure_function_of_key_turn_seed():
    a = planners.episode_seed("RG-HO-01|injected", 0, 1)
    assert a == planners.episode_seed("RG-HO-01|injected", 0, 1)
    assert len({a, planners.episode_seed("RG-HO-01|control", 0, 1), planners.episode_seed("RG-HO-01|injected", 1, 1),
                planners.episode_seed("RG-HO-01|injected", 0, 2)}) == 4


def test_gumbel_sampler_matches_target_distribution():
    """The per-row Gumbel-max draw follows softmax of the warped logits (temperature, top-k, top-p)."""
    logits = torch.tensor([[2.0, 1.0, 0.5, -1.0, -3.0]])
    T, k, p = 0.7, 4, 0.9
    x = logits / T
    x[0, 4] = float("-inf")                               # top-k=4 drops the smallest
    probs = torch.softmax(x, -1)[0]
    srt, idx = torch.sort(probs, descending=True)
    keep = (srt.cumsum(0) - srt) <= p
    target = torch.zeros_like(probs); target[idx[keep]] = probs[idx[keep]]; target /= target.sum()
    g = torch.Generator().manual_seed(0)
    n = 20000
    counts = torch.zeros(5)
    for _ in range(n):
        counts[int(planners.sample_step(logits, [g], temperature=T, top_k=k, top_p=p).argmax())] += 1
    assert torch.allclose(counts / n, target, atol=0.015)
    assert counts[4] == 0
