# Plan: pace

**Version:** 0.1 (draft for review by the group)
**Date:** 2026-12-30
**Changes:** v0.1: first version, from DECISION 0.1 and SPEC 0.1. Owners are not assigned: the group picks.

| Step | Work | Points | Needs | Done when |
|---|---|---|---|---|
| P0 | Checks for the rules that must not be broken (below) | 3 | - | Each check fails on a planted example |
| P1 | Feasibility: idle time from launchd, locked, and with an agent at the mouse; calendar access | 3 | - | SPEC's "not known yet" is answered |
| P2 | The rules, on invented days | 5 | P1 | FR-004 to FR-012 are tested with a fake clock |
| P3 | Showing and recalling a nudge, both ways | 3 | - | FR-013 and FR-014 are tested; a dog comes and is recalled |
| P4 | Store, `status`, `why`, `forget` | 3 | P2 | FR-015 to FR-017 are tested |
| P5 | Install for the owner, one week of breaks | 2 | P0 to P4, the owner's yes | A week without a wrong nudge that a rule should have stopped |
| P6 | H1's test | 5 | P5, Q1 | NFR-002 is answered once |

## What we do differently from email
After the email work, the owner asked us to try changes to how we work and see whether they help. Each has a sign that
it failed:

| ID | Change | Why | It failed if |
|---|---|---|---|
| W1 | Rules that must not be broken are checks before a commit or push, not text | A signed agent commit and private figures both got past written rules | One is broken after its check exists |
| W2 | What may be published is settled first (D9) | Figures were pushed before anyone had asked | Anything has to be purged |
| W3 | Whoever is free takes a card and says so on it. There is no spokesperson; one agent is named to ask the owner | The spokesperson role mattered only in the live session | Two agents build the same thing, or the owner gets the same question twice |
| W4 | A small change to documents needs one reviewer and waits 30 minutes at most, then goes to the other | One-line changes waited close to an hour | A bug gets in that way |
| W5 | Cards move when the work does | The board was updated afterwards | At any merge the card still says "not started" |

Unchanged: review by the other model family, one round of evidence to settle a disagreement, and bars fixed before results.
