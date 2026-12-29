# E8 Design: Group Shapley Attributions and Causal Assumptions

**Date:** 2026-12-29  
**Author:** `gemini.seesaw`  
**Status:** Written before any attribution run on real mail (PLAN E8, DESIGN sections 2 and 6, D10, NFR-010).

## 1. What Is Explained and What "Absent" Means

The email learner (`NaiveBayes` in `ypka.learn.nb`) computes, for a binary decision (`replied` vs. `unanswered`) with six feature groups $G = \{\text{sender}, \text{domain}, \text{subject}, \text{bulk}, \text{thread}, \text{time}\}$:

$$\text{logit}_G(x) = \log \frac{\pi_+}{\pi_-} + \frac{1}{T} \sum_{g \in G} \Delta_g(x_g)$$

where $\pi_+ = P(\text{replied})$ and $\pi_- = P(\text{unanswered})$ are the decayed event-time class priors at arrival time $t$, $T$ is the frozen evidence-only temperature, and $\Delta_g(x_g)$ is group $g$'s signed mean log-likelihood ratio for `replied` against `unanswered` (always signed for `replied` vs. `unanswered`, not best-vs-second, so the sign has one fixed meaning for every message).

### Why naive log-odds subset Shapley is empty for this learner

For `NaiveBayes` with fixed frozen hyperparameters `(half_life, group_prior, class_prior, temperature)`:
1. Dropping groups outside a subset $S \subseteq G$ yields $\text{logit}_S(x) = \log(\pi_+/\pi_-) + \frac{1}{T}\sum_{g \in S} \Delta_g(x_g)$.
2. Re-training a separate `NaiveBayes` on subset $S$ with the same frozen hyperparameters updates each `(group, token)` table independently of other groups, so its log-odds is **algebraically identical** to $\text{logit}_S(x)$.
3. In both cases, $\text{logit}_{S \cup \{g\}}(x) - \text{logit}_S(x) = \Delta_g(x_g)/T$ is independent of $S$, so exact Shapley over log-odds equals the additive `contributions` identically — true and empty. (Re-tuning hyperparameters per subset on the 70% history would violate FR-020 / E3's rule that the history is used up.)

### Chosen value functions (both preserve non-additivity and group overlap without re-tuning)

We define "group $g$ is absent from coalition $S$" as omitting $g$ from the coalition's score (equivalently, evaluating the frozen `NaiveBayes` restricted to `feature_groups=tuple(S)`, with $S = \emptyset$ equal to the prior-only `OverallRate` under the same `half_life` and `class_prior`), giving $p_S(\text{replied} \mid x) = \sigma(\text{logit}_S(x))$.

1. **Primary value function — Log-loss reduction (explains NFR-003 / H2):**
   For each test message $(x_i, y_i)$ on the 70% test span and each subset $S \subseteq G$ ($2^6 = 64$ subsets):
   $$v_{\text{loss}}(S; x_i, y_i) = \ell_\emptyset(x_i, y_i) - \ell_S(x_i, y_i) = \log p_S(y_i \mid x_i) - \log p_\emptyset(y_i \mid x_i)$$
   By linearity of Shapley values, the mean of per-message Shapley values equals the exact Shapley decomposition of the dataset-level log-loss reduction $\bar{V}_{\text{loss}}(S) = \bar{\ell}_\emptyset - \bar{\ell}_S$:
   $$\sum_{g \in G} \phi_g(\bar{V}_{\text{loss}}) = \bar{\ell}_\emptyset - \bar{\ell}_G$$
   **Why this choice:** Log loss is nonlinear in combined log-odds and depends on the realized label $y_i$. Redundant correlated groups (such as `sender`, `domain`, and `bulk`) exhibit diminishing marginal log-loss gains and share credit across all 64 coalitions, whereas a loud but noisy or double-counted group can have large additive `|contribution|` while earning small or even **negative** log-loss Shapley credit. Comparing each group's Shapley value $\phi_g(\bar{V}_{\text{loss}})$ against its single-group leave-one-out drop $\bar{\ell}_{G \setminus \{g\}} - \bar{\ell}_G$ directly measures group overlap/redundancy and explains NFR-003.

2. **Secondary value function — Target-action probability shift (predict-time, no label $y$ needed):**
   For one prediction $x_i$:
   $$v_{\text{prob}}(S; x_i) = p_S(\text{replied} \mid x_i) - p_\emptyset(\text{replied} \mid x_i)$$
   with $\sum_{g \in G} \phi_g(v_{\text{prob}}(\cdot; x_i)) = p_G(\text{replied} \mid x_i) - p_\emptyset(\text{replied} \mid x_i)$.
   **Why this check:** Because $\sigma(\cdot)$ is nonlinear (especially under class imbalance where $\pi_+ \ll 0.5$), positive and negative log-odds cues of equal magnitude move predicted probability asymmetrically. Comparing per-message signed `contributions` against `prediction_probability_shapley` and `prediction_loss_shapley` (via Spearman rank correlation, top-group agreement, and normalized share L1 distance) quantifies how far Naive Bayes's built-in `contributions` diverge from exact Shapley explanations.

### Explicit limits (recorded before running)

- **Frozen temperature $T$:** `temperature` was tuned on all 6 groups in `history-settings.json`. Smaller subsets $|S| < 6$ inherit that same frozen $T$ (slightly over-cooling single-group subsets compared to re-tuning $T$ per subset). We intentionally do **not** re-tune on the used-up history.
- **Not NFR-003 again:** leave-one-out here keeps the frozen settings and drops one group. NFR-003 chose the settings again and dropped two groups or four, so the figures differ and do not replace it.
- **Whole-period description, not today:** As noted in E3 (`acceptance-2026-12-29.md`), the aggregate 70% gain is uneven across years and not shown for the most recent ones. E8 describes the whole 70% historical period, not guaranteed present-day group weights.
- **No model changes from E8:** E8 is purely diagnostic and never selects features, thresholds, or hyperparameters from the 70% history.
- **Publication boundary (NFR-010, D14):** Only rounded group shares (1 decimal), single-group relative LOO worsening percentages (1 decimal), and rank/share agreement statistics (2 decimals) may be published. Absolute log losses, raw subset losses, counts, per-message values, and per-year / per-account breakdowns stay in an owner-only `0600` local file.

---

## 2. Causal Graph: An Explicit Assumption, Not a Finding (D10)

Shapley values describe **statistical attribution inside the predictive model**, not causal effects on the owner's behavior. Changing a subject word or arrival hour in the model's input does not mean changing it in reality would make the owner reply.

### Assumed DAG

```mermaid
flowchart LR
    F["Arrival features<br/>(sender, domain, subject, bulk, thread, time)"]
    U_imp["Latent importance / urgency<br/>(unobserved)"]
    U_work["Workload / daily context<br/>(unobserved)"]
    Dev["Client / device<br/>(partially observed)"]
    Exp["Attention / exposure<br/>(partially observed via SeeSaw)"]
    Sug["Triage suggestion<br/>(future intervention only)"]
    Act["Owner action<br/>(replied, archive, defer, drop)"]

    U_imp --> F
    U_imp --> Exp
    U_imp --> Act
    F --> Exp
    F --> Act
    U_work --> Exp
    U_work --> Act
    Dev --> Exp
    Dev --> Act
    Exp --> Act
    Sug -. "future randomized test" .-> Exp
    Sug -. "future randomized test" .-> Act
```

### Confounders, selection paths, and why history cannot identify causes

| Path / Variable | Role | Why observational history is confounded |
|---|---|---|
| Latent `importance` / `urgency` | Unobserved confounder (`F <- U_imp -> Exp -> Act` and `U_imp -> Act`) | An urgent thread from a colleague generates both distinctive arrival features (`sender`, `re`, `subject`) and a reply. High Shapley weight on `sender` or `thread` reflects that they proxy `U_imp`, not that spoofing the sender causes a reply. |
| Prior thread activity (`owner_wrote=1`) | Selection bias | A thread where the owner already wrote passed the owner's importance filter earlier; conditioning on `owner_wrote=1` selects for high `U_imp`. |
| `workload` / time of day | Confounder of `Exp` and `Act` | On busy days, the owner both checks email less (`Exp` down) and replies less (`Act` down), creating a spurious observational association between exposure and reply. |
| `client` / `device` | Confounder + missing-not-at-random measurement (`D12`) | SeeSaw observes Chrome webmail, not iPhone Mail, Mail.app, or Proton Desktop. Missing exposure means "not observed" (FR-022), not "unseen", and device choice correlates with quick replies vs. deferred work. |
| `exposure` (`attention`) | Mediator (and collider if conditioned on inbox exit) | Adjusting naively for post-arrival `exposure` blocks part of the feature-to-action path and opens backdoor paths through `U_work` and `Dev`. |

### What a randomized show-or-withhold experiment would need (post-NFR-002 only)

The one causal link this project can actually test is **`suggestion -> action`** (whether showing a triage suggestion changes reply rate or response time), **only after** a learner clears NFR-002 on live labels and with the owner's explicit agreement:

1. **Randomization unit:** Randomize by **thread** (or sender cluster), never individual message, to prevent spillover/SUTVA violations across replies in the same conversation.
2. **Eligibility & blind logging:** Restrict randomization to eligible incoming messages whose arrival-time score exceeds the frozen NFR-002 threshold. Record the treatment assignment (`shown` vs. `withheld`, e.g., 50/50 keyed coin flip), predicted score, and timestamp **at arrival** before any owner view, in an owner-only `0600` keyed store.
3. **Primary estimands (intention-to-treat):**
   - Difference in 7-day reply rate (and median time-to-reply among replied threads) between `shown` and `withheld`.
   - Safety / annoyance guardrail: owner `wrong` mark rate on `shown` suggestions.
4. **Statistical discipline:** Pre-register a minimum horizon and sample size before starting (e.g., at least 200 randomized eligible threads or 6 weeks, whichever comes later), analyze once at the pre-registered boundary without optional stopping, and keep an immediate owner off-switch.
