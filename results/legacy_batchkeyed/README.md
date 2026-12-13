# Legacy seed-1/2 Qwen runs (batch-keyed sampling)

These are the milestone-1 (commit 3d66e0d) seed 1 and seed 2 plan caches and episode rows. Their sampling RNG was seeded by
**batch index** (`torch.manual_seed(seed*100003 + b)`), so they depend on batch size (8) and on the length-sorted probe order.
M1 fix 5 re-keys sampling per episode (`planners.episode_seed`); the current `results/plans_qwen2.5-1.5b_s{1,2}.jsonl` are
fresh runs under the new scheme. These files are kept only so the old numbers in git history stay reproducible.
Seed 0 is greedy and was not affected by the re-keying.
