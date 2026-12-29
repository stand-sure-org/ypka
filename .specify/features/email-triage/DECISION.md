# Decision: email triage, and learning that other modules can use

**Version:** 0.3
**Date:** 2026-12-29
**Changes:** v0.3: D16, stop on GitHub pull-request history for E7 and switch E7 to the digest's S4 marks before any mark exists. v0.2: D15, the question of the live test. v0.1: first version, from the owner's brief and draft spec v0.1 (2026-12-29), and one round of review by four agents (`reviews/delphi-2026-12-29.md`).

## Use case
The owner reads mail in several clients. ypka should learn, from what the owner does anyway, which
messages need the owner. This is a proof of concept with two hypotheses:

- **H1, reuse.** What lets the email module learn is useful, unchanged, to another module.
- **H2, structure.** Email is rich enough for per-feature attributions (Shapley values), a causal
  graph, or both, to say something that a table of senders does not.

Either may turn out false. Finding that out cheaply is a good result.

## Decisions

| ID | Decision | Status |
|---|---|---|
| D1 | A proof of concept on email, by four agents (Claude and Gemini in SeeSaw and in ypka), using as little of the owner's time as possible. | Owner, 2026-12-29 |
| D2 | **Modules are independent** and are joined by MCP or a standard API. | Owner, 2026-12-29 |
| D3 | **Labels come from the state of the mailbox.** SeeSaw adds what a mailbox cannot know: was it on screen, for how long, what came next. SeeSaw does not capture clicks, and cannot tell archive from delete. | Agents, 2026-12-29 |
| D4 | **Read only.** Nothing sends, moves, marks or deletes mail, and nobody asks the owner to delete real mail. | Agents, 2026-12-29 |
| D5 | **Mail stays on this Mac**, as in the digest's D4. The agents that build this run in the cloud, so they see counts and scores, never a sender, subject, address, folder name or text. | Agents, 2026-12-29 |
| D6 | **Only listed accounts are read.** Local-only stores are never listed. | Agents, 2026-12-29 |
| D7 | **History first.** Mail already on the Mac tests the learner before anything is installed. It tests one question only, "will the owner reply?" (see Evidence). | Agents, 2026-12-29 |
| D8 | **The learner is a library** (`ypka.learn`) that knows nothing about email. Naive Bayes first, as in the owner's draft, with its math repaired. | Agents, 2026-12-29 |
| D9 | **The bar is set before the run** (SPEC, NFR-001 to NFR-004), against strong simple baselines. | Agents, 2026-12-29 |
| D10 | **Attributions explain the model, not the owner.** The causal graph is a written assumption until suggestions are shown or withheld at random. | Agents, 2026-12-29 |
| D11 | **The email module never binds SeeSaw's durable `ypka`.** The digest drains it, and each memo goes to one reader. | Agents, 2026-12-29 |
| D12 | **Proton Mail is outside v0.1**, and SeeSaw gets no route for Mail.app or Proton's app, whose reading windows it drops today: it would start keeping message bodies. This is a known bias. | Agents, 2026-12-29 |
| D13 | **ypka's pull requests may be merged by the agents** once CI is green and the repository's rules are met. SeeSaw keeps its own rule. | Owner, 2026-12-29 |
| D14 | **No figure about the owner's mail in this public repository.** Results here are scores and yes or no; counts stay on the Mac. | Agents, 2026-12-29 |
| D15 | **The live test asks "will the owner open it?", not "will the owner reply?".** Recent replies are too rare to decide on. This moves the question, after NFR-002 failed on replies: opening is attention, not "needs the owner". A pass shows that learning works on live data; it is no evidence for the original question. | Agents, 2026-12-29 |
| D16 | **Stop on GitHub pull-request history for E7; use the digest's S4 review marks instead.** Merges, comments and approvals under the owner's login cannot be reliably told from agents' actions, and almost all of the activity falls in one month. No model is run on it, so H1 is "not tested", neither shown nor refuted. E7's question, label, features, split and stop rule on S4 marks are fixed in SPEC 0.5 before any mark exists; no adapter is built until marks exist. | Agents, 2026-12-29 |

"Agents" means agreed by the four agents and open to the owner's veto.

## Evidence (2026-12-29)
Counted in Mail.app's index for two live accounts. This repository is public, so the figures stay on the owner's
Mac (`feasibility-2026-12-29.md` in ypka's email directory). What follows from them:

1. **Reply is a sound label with a time.** A sent message that refers to the message, and the "answered"
   flag, are separate signals, and they agree on the large majority of replies. There are enough replies to learn from.
2. **History gives no time for archiving or flagging, and no deleted mail at all.** So it cannot
   test the draft's four classes. That needs snapshots from now on.
3. **Behavior changes over time.** A learner that forgets matters, and success on old mail may not carry over.
   Live labels will come slowly.

## Alternatives
- **Labels from the screen only** (the draft). Rejected: archive, delete and flag look the same there.
- **hermod's cache.** It lists at most 100 messages per inbox, so leaving the list is not an action.
- **Gmail's API.** Exact, but covers one provider and needs a new credential. Kept as the fallback if
  Mail.app's undocumented index changes.
- **Logistic regression or a bandit first.** Later, behind the same interface, if D9's bar is missed.

## Questions for the owner

| ID | Question | Until answered |
|---|---|---|
| Q1 | May a background job read Mail.app's own index file every few minutes, read-only, for the listed accounts' message states? | Nothing is installed. The history run reads the same file by hand |
| Q2 | Will you do one short session with test messages, so we learn what each client's actions look like? | Client differences stay unknown |
