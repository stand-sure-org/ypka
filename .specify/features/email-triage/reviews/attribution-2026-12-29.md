# Group Shapley Attributions, 2026-12-29

Run once on commit `462d7a26` (`python -m ypka.email.attribution`) using the frozen E3 `full` settings (settings digest `1456563a...`, matching the digest posted on PR #21). The replayed full-model log loss matched the recorded E3 history result. The value functions and limits were fixed before running in `attribution-design-2026-12-29.md`.

**Scope:** These figures describe the **whole 70% historical period**, not today. E3 (`acceptance-2026-12-29.md`) showed that the learner's gain is uneven over the years and is not shown for the most recent ones.

## Group attributions (percent)

| Group | Loss Shapley share | Mean `\|contribution\|` share | Mean `\|prob Shapley\|` share | Mean `\|loss Shapley\|` share | Fixed-settings LOO worsening | Alone reduction |
|---|---:|---:|---:|---:|---:|---:|
| `sender` | 31.8% | 28.5% | 29.8% | 29.8% | +0.5% | 25.4% |
| `domain` | 31.6% | 33.7% | 32.1% | 31.9% | +0.1% | 25.6% |
| `subject` | 20.6% | 21.3% | 20.1% | 20.0% | -1.1% | 18.1% |
| `thread` | 12.9% | 9.6% | 11.9% | 12.8% | +1.1% | 9.7% |
| `bulk` | 1.7% | 2.8% | 1.7% | 1.2% | +0.6% | 0.9% |
| `time` | 1.4% | 4.1% | 4.4% | 4.3% | -0.2% | 1.6% |

*(Fixed-settings leave-one-out worsening drops one group at the frozen 6-group settings; it is not NFR-003's two-group ablation, which re-tuned settings on the first 30%. Negative LOO worsening means dropping that group improved log loss at the frozen settings. "Alone reduction" is the relative log-loss drop of that single group over the prior-only rate at the same frozen settings.)*

## Contributions vs. exact Shapley agreement

| Comparison | Dataset share L1 distance | Per-message Spearman | Per-message top-group | Per-message sign | Per-message share L1 |
|---|---:|---:|---:|---:|---:|
| `\|contributions\|` vs. prob Shapley | 0.04 | 1.00 | 1.00 | 1.00 | 0.01 |
| `\|contributions\|` vs. loss Shapley | 0.07 | 1.00 | 1.00 | 1.00 | 0.01 |

## What it means

1. **Per-message agreement of `1.00` is not an empirical finding — it is math.** This learner puts an additive sum of group terms through a strictly monotone link (sigmoid for probability, negative log-sigmoid for log loss), so coalition Shapley must preserve the groups' per-message rank order and sign. Only share magnitudes can shift via link curvature, and those shifts are tiny (per-message share L1 distance `0.01`; dataset share L1 distance `0.04` against probability Shapley and `0.07` against net log-loss Shapley). **Plain reading for H2:** for this additive Naive Bayes learner, per-message Shapley values tell us nothing that its built-in `contributions` do not already say. Shapley values would become genuinely distinct only for a learner with feature interactions.
2. **Dataset-level 64-subset Shapley explains NFR-003's overlap and double-counting:**
   - **`sender` (31.8%) and `domain` (31.6%) stand in for each other.** Each delivers ~25.5% reduction alone and nearly a third of Shapley credit, yet dropping only one barely worsens full-model loss (+0.5% and +0.1%) because the other covers for it. Dropping both together in NFR-003 cost 6.4%.
   - **`thread` (12.9% Shapley, +1.1% LOO worsening) is the largest signal not replaceable by another group.** Despite having a smaller `|contribution|` share (9.6%) than `subject` (21.3%), it causes the largest single-group drop when removed because prior thread state is not already captured by the sender.
   - **`subject` earns a fifth of Shapley credit (20.6%, 18.1% alone), yet dropping it at frozen settings makes log loss 1.1% *better* (`-1.1%` worsening).** It carries real signal in isolation, but when added to the full 6-group model under one global temperature it overlaps with the sender/domain/thread signal and over-counts. **This is not a reason to drop `subject` now:** this history is used up, and no feature or learner change may be chosen from it. At most, it is a hypothesis to pre-register if tested on fresh data.
   - **`bulk` (1.7% Shapley, +0.6% LOO) adds a small distinct calibration adjustment; `time` (1.4% Shapley, 4.1% `|contribution|`, `-0.2%` LOO) is louder in contributions than in actual loss reduction**, explaining most of the 0.07 dataset share distance between `|contributions|` and net log-loss Shapley.

## Causal interpretation (D10)

None of the figures above is a causal effect. As documented in `attribution-design-2026-12-29.md`, arrival features are confounded by unobserved latent importance/urgency, daily workload, and client/device; `thread` also reflects prior selection by the owner. The causal graph remains an assumption. Identifying a causal effect (`suggestion -> action`) requires a future randomized show-or-withhold experiment by thread, only after a learner clears NFR-002 and NFR-014 on live labels and the owner agrees.
