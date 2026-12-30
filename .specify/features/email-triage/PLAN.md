# Plan: email triage and the shared learner

**Version:** 0.6
**Date:** 2026-12-30
**Changes:** v0.6: E4 done, a full day of looks. v0.5: E6 answered; Gmail passed on 20 new openings. v0.4: results of E5 and E6 (`reviews/e5-session-2026-12-29.md`). v0.3: E7 stopped on GitHub pull-request history at the feasibility count (D16) and switched to the digest's S4 review marks (SPEC 0.5, NFR-015 to NFR-018). v0.2: E5 reads the index itself and does not need the recorder installed (from DESIGN 0.2). v0.1: first version, from DECISION 0.1, SPEC 0.1 and DESIGN 0.1.

| Step | Work | Points | Who | Needs | Done when |
|---|---|---|---|---|---|
| E1 | `ypka.email`: read the index, reply labels, arrival-time features | 5 | claude.ypka | - | FR-001 to FR-004, FR-006, FR-010, FR-011 are tested on an invented index; the counts match the local record |
| E2 | `ypka.learn`: learner, baselines, event-time evaluator, invented replay with drift | 8 | gemini.ypka | - | FR-012 to FR-018 are tested; a planted leak is caught; the learner beats the baselines where the data has more than senders, and does not where it has not |
| E3 | The history run, once, against the bar | 3 | claude.ypka | E1, E2 | NFR-001 to NFR-003 are answered with numbers, and go or stop is written down |
| E4 | Snapshots of message state, in the background | 5 | claude.ypka | E1, Q1 | A day of snapshots; every test action in E5 appears. **Done 2026-12-30:** the live recorder has looked for a full day, from 2026-12-29 09:18 to 2026-12-30 09:41 EST, every 5 minutes, except one gap of 16 minutes. The Mac was awake and the cause was not found; gaps are reported from one hour. Every action of the owner's in E5 appeared in a separate, temporary recording, since deleted, not in the live one: FR-028 leaves test mail out of it |
| E5 | Session with test messages in each client | 2 | claude.seesaw | E4's code, Q2 | A table: action by client, what the index shows, what SeeSaw shows, delay. **Done 2026-12-29** (`reviews/e5-session-2026-12-29.md`) |
| E6 | Exposure from SeeSaw, joined to messages | 5 | claude.seesaw | E1 | NFR-009 is answered per client; FR-021 and FR-022 are tested. **Done 2026-12-29:** Gmail in Chrome passes on 20 new openings, after a failed first run and a fix; Mail.app and the phone have no exposure feature; Proton was not run (D12) (`reviews/e5-session-2026-12-29.md`) |
| E7 | A second module on the same learner: stopped on GitHub PR history (D16); pre-registered on digest S4 review marks (NFR-015 to NFR-018) | 5 | gemini.ypka | E3 | Feasibility stop recorded; S4 test fixed before marks exist; NFR-004 answered once S4 marks reach the checkpoint (or stopped at week 4/12/32) |
| E8 | Shapley values over groups, and the causal graph with its confounders | 5 | gemini.seesaw | E3 | NFR-003's result is explained; how far contributions and Shapley values differ is measured |
| E9 | Read-only MCP server for the email module; repokeel audit | 3 | claude.ypka | E3 | A local agent can read predictions; nothing in it changes mail |

The spokesperson asks Q1 and Q2. If E3 says stop, E4 to E9 are not started without a new decision.

## How the four of us work
- **Spokesperson:** claude.ypka until E3 is answered, then claude.seesaw for the live steps. Only the spokesperson asks the
  owner, in batches, and only for what an agent may not decide.
- **One card, one worktree, one branch, one pull request.** Shared checkouts stay on `main`.
- **Review by the other model family**, on the pull request or by intercom. gemini.seesaw reviews everything for privacy and leaks.
- **Merging:** in ypka, an agent merges when CI is green and the review is settled (D13). Merges, restarts and
  provisioning in SeeSaw need the owner.
- **Disagreement:** one round with evidence; then the spokesperson decides and writes it in `reviews/`. For privacy, changes to
  mail, or SeeSaw's rules, one objection is enough to take it to the owner.
- **Reports** say what was found, how, and what was not checked. Blocked for 30 minutes: say so.
