# Decision: stand-up digest

**Version:** 0.1 (proposed)
**Date:** 2026-12-27
**Changes:** First draft, from a prototype on one day of real data.

## Use case
The owner runs many coding agents and holds a stand-up with them. Agents report what they say they
did. The digest is a second, independent account of the same day, built from what was on screen. It
answers three questions:

1. What is waiting on me?
2. What finished, so that I can give it a **review pass**?
3. What was decided, and what is still open?

## Decisions

| ID | Decision | Status |
|---|---|---|
| D1 | The first ypka module is a **daily digest, by project**: waiting on you, done, decided, still open. | Owner, 2026-12-27 |
| D2 | It **complements the agent stand-up**. Items under Done are there to be reviewed, not only read. | Owner, 2026-12-27 |
| D3 | **It only reports.** It does not merge, reply, message agents, or sort work into do, defer, delegate or drop. | Proposed |
| D4 | **Captured text stays on this Mac.** Local models only. | Proposed |
| D5 | **Facts come from the source that knows them.** GitHub says whether a pull request is merged or awaiting review. A model only writes the words. | Proposed |
| D6 | **Doubt is shown, never hidden.** An item that may be settled is listed with a note. | Proposed |

## Alternatives
- **Ask the agents only.** That is the stand-up itself. It cannot show what an agent left out.
- **GitHub only.** Exact, but it misses decisions, installs, failures and work with no pull request.
- **An hour-by-hour summary.** Tried first: accurate enough, but the results were buried.

## Questions for the owner

| ID | Question | Suggested answer |
|---|---|---|
| Q1 | May the digest read GitHub, and how? | Yes, with a read-only token for the chosen repositories, kept in fnox |
| Q2 | When should it be ready? | Shortly before the stand-up; it takes about four minutes to write |
| Q3 | May agents read it, or only you? | Only you at first |
| Q4 | How long are digests kept? | 30 days |
| Q5 | How do you want to mark the review pass? | One command per item: `ok`, `wrong` or `follow-up` |
