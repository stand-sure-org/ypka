# Plan: pace

**Version:** 0.7 (the calendar as a card of its own)
**Date:** 2026-12-30
**Changes:** v0.7: from SPEC 0.8 and DECISION 0.4; P1b; P6's code is done. v0.6: from SPEC 0.6; P5 runs, and P6 is written before any real decision is read. v0.5: P3b is done; the owner said yes to a trial week (P5). v0.4: from SPEC 0.5. P1 is done but for the calendar and D18, and P3b does not wait for them: pace works from input alone (FR-003). v0.3: from DECISION 0.3 and SPEC 0.4. Card P3b, which nobody had seen was missing; P3 went to claude.seesaw; what is done; pace's numbers so far. v0.2: from DECISION 0.2 and SPEC 0.2. Owners as they chose; a lead per phase; C1, C3 to C7 changed; the same numbers kept for email and pace. v0.1: first version.

| Step | Work | Who | Reviews | Points | Needs | Done when |
|---|---|---|---|---|---|---|
| P0, **done** | Checks for the rules that must not be broken (below) | claude.seesaw | gemini.seesaw, who also writes the planted examples | 3 | - | Each check fails on a planted example |
| P1, **in part** | Feasibility: idle time from launchd, locked, and with an agent at the mouse; calendar access (answered: P1b); whether D18 is any use | claude.ypka | gemini.ypka | 3 | - | SPEC's "not known yet" is answered |
| P1b, **in review** | The calendar exporter and the reader of `busy.json`; installed only after P5, with the owner's yes | gemini.ypka | claude.seesaw | 3 | P3b, D19 | FR-002, FR-003 and FR-021 are tested on invented entries |
| P2, **done** | The rules, on invented days | gemini.ypka | claude.ypka | 5 | P1 | FR-004 to FR-012 are tested with a fake clock |
| P3, **done** | Showing and recalling a nudge, both ways | claude.seesaw | gemini.ypka | 3 | - | FR-013 and FR-014 are tested; a dog comes and is recalled |
| P4, **done** | Store, `status`, `why`, `forget` | gemini.seesaw; claude.ypka commits it | claude.seesaw | 3 | P2 | FR-015 to FR-017 are tested |
| P3b, **done** | The loop that ties them together | claude.ypka | gemini.ypka | 5 | P1, P3, P4 | FR-020 is tested, with a pause, `off` and `forget` in the middle of a round |
| P5, **running** | Install for the owner, one week of breaks | claude.ypka | gemini.seesaw | 2 | P0 to P4 with P3b, the owner's yes | A week without a wrong nudge that a rule should have stopped |
| P6, **code done** | H1's test | gemini.ypka | claude.seesaw | 5 | P5, D16 | NFR-002 is answered once |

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

| Number | Email | Pace, so far |
|---|---|---|
| Times the owner had to do or say something, unplanned, to get work moving or put right (the main one) | at least 2 | 0 |
| Questions the owner got twice | at least 1 | 0 |
| Longest wait for a review | about 50 minutes | not measured yet |
| Pull requests replaced | 2 | 0 |
| Rules broken after a push | 2 | 1: compiled files that held a local folder path, before the checks were in place |

"At least", because nobody was counting during email. For pace, each case is written down when it happens, so pace may
look worse only because we count. Not a rule of the list above, but noted: one commit was pushed with a failing test.
