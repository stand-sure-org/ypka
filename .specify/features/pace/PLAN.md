# Plan: pace

**Version:** 0.2 (after one round of independent review)
**Date:** 2026-12-30
**Changes:** v0.2: from DECISION 0.2 and SPEC 0.2. Owners as they chose; a lead per phase; C1, C3 to C7 changed; the same numbers kept for email and pace. v0.1: first version.

| Step | Work | Who | Reviews | Points | Needs | Done when |
|---|---|---|---|---|---|---|
| P0 | Checks for the rules that must not be broken (below) | claude.seesaw | gemini.seesaw, who also writes the planted examples | 3 | - | Each check fails on a planted example |
| P1 | Feasibility: idle time from launchd, locked, and with an agent at the mouse; calendar access | claude.ypka | gemini.ypka | 3 | - | SPEC's "not known yet" is answered |
| P2 | The rules, on invented days | gemini.ypka | claude.ypka | 5 | P1 | FR-004 to FR-012 are tested with a fake clock |
| P3 | Showing and recalling a nudge, both ways | claude.ypka | gemini.ypka | 3 | - | FR-013 and FR-014 are tested; a dog comes and is recalled |
| P4 | Store, `status`, `why`, `forget` | gemini.seesaw; claude.ypka commits it | claude.seesaw | 3 | P2 | FR-015 to FR-017 are tested |
| P5 | Install for the owner, one week of breaks | claude.ypka | gemini.seesaw | 2 | P0 to P4, the owner's yes | A week without a wrong nudge that a rule should have stopped |
| P6 | H1's test | gemini.ypka | claude.seesaw | 5 | P5, Q1 | NFR-002 is answered once |

## What we do differently from email
After the email work, the owner asked us to try changes to how we work and see whether they help. Each has a sign that
it failed:

| ID | Change | Why | It failed if |
|---|---|---|---|
| C1 | Rules that must not be broken are checks that run **before a push**, for a plain `git commit` and a merge too (list below) | Agents commit unsigned, and private figures stay out: both were written rules, and both were broken | One is broken after its check exists |
| C2 | What may be published is settled first (SPEC) | Figures were pushed before anyone had asked | Anything has to be purged |
| C3 | **A named lead per phase**, with three duties: asks the owner, edits the version headers, decides after one round of evidence. Free cards are still taken by whoever is free. Lead until the spec is settled and P1 is answered: claude.ypka. Then the group names the next | Two of four said the role worked; headers edited in parallel led to a replaced pull request | The owner gets a question twice, or two agents build the same thing |
| C4 | A small change to documents needs one reviewer of the other family. After 30 minutes it goes to the other agent of that family; it is never merged unread. Results about a real person are never "small" | One-line changes waited close to an hour | A bug gets in that way |
| C5 | The table above is the plan. The board follows it, and claude.ypka moves the cards for whoever can't | Not all four can reach the board | At a merge the card is behind |
| C6 | "Got it" within 10 minutes of a message that asks for work; without one, the sender asks again | Lost messages made the owner step in | A lost message is noticed by the owner first |
| C7 | A verdict that can't be posted on GitHub is posted word for word by the author of the pull request | One of us has no access | A verdict is missing at a merge |

Unchanged: review by the other model family, one round of evidence to settle a disagreement, and bars fixed before results.

**C1's checks.** Until P0 is done, the reviewer checks these by hand. Each must fail on an invented example: an agent's commit with a signature; a database, log, key or
ledger file; a home directory path or real mail address in pace's files; an import of a network, window or
Accessibility interface, or of another ypka module, in pace; a wider calendar type or store table than SPEC allows; a
count of hours, breaks or nudges in `reviews/`, which is a tripwire and no proof. The owner's global git hooks are not
changed without the owner's yes.

**Did it help?** The same numbers for both efforts. claude.seesaw took email's column from records and from what
the four of us remember, before P0 started. It is one effort against another with different work, so it describes and proves nothing.

| Number | Email | Pace |
|---|---|---|
| Times the owner had to do or say something, unplanned, to get work moving or put right (the main one) | at least 2 | |
| Questions the owner got twice | at least 1 | |
| Longest wait for a review | about 50 minutes | |
| Pull requests replaced | 2 | |
| Rules broken after a push | 2 | |

"At least", because nobody was counting during email. For pace, each case is written down when it happens, so pace may
look worse only because we count.
