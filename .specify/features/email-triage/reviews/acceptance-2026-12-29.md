# The history run, 2026-12-29

Run once, by the rules in SPEC 0.3, at commit `44b37d24`. The digest of the settings was posted on pull request #21 before
the run, and the run printed the same one.

| Bar | Result | Figures |
|---|---|---|
| NFR-001, learns more than a sender table | **Passed** | Log loss 5.7% below the better baseline, which was the sender table. 95% interval 3.0% to 8.2% |
| NFR-002, useful when it speaks | **Failed** | Precision 0.72, recall 0.28; at least 0.70 and 0.30 were needed. No threshold met the bar in tuning either. Sender table, at its own threshold: precision 0.55, recall 0.88 |
| NFR-003, both kinds of features matter (H2) | **Passed** | Log loss 6.4% worse without sender and domain, 2.9% worse without all the others |

## What it means
- There is something to learn beyond who wrote, but it is a small gain: just above the 5% that was asked.
- H2 holds in the weak sense tested here: the other features add something to the sender. It says nothing about causes (D10).
- The learner is **not good enough to show suggestions**. Recall missed by little; the bar is not moved after the fact.
- The gain is uneven over the years, and is **not shown for the most recent ones**. Success on old mail may not carry over, as DESIGN section 7 warned.

## Decision: go, for learning only
- Go: snapshots of message state (E4, after Q1), the session with test messages (E5, after Q2), exposure (E6, whose real run needs that session), the second module (E7), Shapley values (E8).
- Not yet: E9's server, or anything that shows a prediction to the owner. That needs a learner that passes NFR-002 on live labels.
- **Condition (claude.seesaw):** the run shows that the learner beat a sender table over this history, not that it does so today. Before
  any live label is scored, SPEC gets a live checkpoint with its own stop rule: how many labels of each outcome, the same 5% and interval, and what stops if it fails.
- This history is used up. A change to the learner is judged on live labels or on the second module's data, not on this run again.

## Known limits
- A forward can count as a reply. Of two messages in a row, only the one answered counts.
- Mail marked "answered" with no reply found is left out.
- "Replied" is one action. Nothing here says anything about archive, delete or flag.
- A reply is learned when it is sent, "no reply" only after 7 days, so recent rates run a little high for the learner and the baselines alike.
- Found after the run: a few copies of the owner's own mail were read as received mail (SPEC FR-028). They are under 1% of the mail and of the replies, so the result stands. It was not run again.
