# Decision: stand-up digest

**Version:** 0.10 (a daily run)
**Date:** 2026-12-29
**Changes:** v0.10: D19, which replaces the answer to Q2. v0.9: D17 and D18 are the owner's; the verdict on the review page. v0.8: D17 and D18. v0.7: D15 says what "serious" means. v0.6: D11 is the owner's. v0.5: D14 to D16. v0.4: the first page with GitHub on it was accepted, so D12 is the owner's; D13. v0.3: the owner's verdict on the first page, D10 to D12. v0.2: answers to Q1-Q5, D7 to D9, new Q6. v0.1: first draft, from a prototype on one day of real data.

## Use case
The owner runs many coding agents. They will hold a stand-up of their own (agents only; part of the
cygnus/roci system, not built yet) and report what they say they did. The digest is a second, independent account of the same day, built from what was on screen. It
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
| D7 | **Separate modules.** GitHub is its own module, and public. Not every ypka module will be public. | Owner, 2026-12-27 |
| D8 | **Modules talk over MCP.** A stand-up module may be public if it talks to an MCP server and not to a private API. So the digest offers its items over MCP, and the stand-up side reads them there. | Proposed, from the owner's condition |
| D9 | **The review pass is marked in a UI.** | Owner, 2026-12-27 |
| D10 | **The next reader is a local agent.** So the order is S3 (GitHub), then the read-only MCP part of S5, then S4 (UI). | Owner, 2026-12-28 |
| D11 | **That agent only prepares work.** The owner approves anything that leaves the Mac or changes something. | Owner, 2026-12-28 |
| D12 | **A pull request awaits the owner when it is open and not a draft**, in a repository the owner listed, and its author is not on the owner's ignore list. GitHub's own "review requested" is not used: the owner's agents do not set it, so that list was empty when checked on 2026-12-28. | Owner, 2026-12-28, on the first page that used it |
| D13 | **Dependabot's pull requests do not wait for the owner.** An agent should handle them eventually; that is a design of its own. | Owner, 2026-12-28 |
| D14 | **Pending work stays on the pages until something settles it**, and is never dropped without a word. | Proposed, 2026-12-28 |
| D15 | **The page also names what needs attention on GitHub:** failing checks on the main branch, secret alerts, and serious Dependabot and code scanning alerts. Serious means critical or high; for code scanning that is the security level, or "error" where a tool gives no level. Not issues yet, and not discussions. | Owner, 2026-12-28 |
| D16 | **The first agent is a small one of ypka's own**, on a local Ollama model that Claude picks. | Owner, 2026-12-28 |
| D17 | **A mark on pending work acts on it.** `ok` or `wrong` ends it, `follow-up` keeps it until the next mark. An item without a mark is carried over as before (D14). | Owner, 2026-12-29 |
| D18 | **Something missed is counted, not described**, since words would be text that outlives the page (Q4). | Owner, 2026-12-29 |
| D19 | **The digest runs by itself**, with a page at 07:00 or when the Mac next wakes, without waiting for the stand-up. A missed day is lost for good. | Owner, 2026-12-29 |

**The first real page (2026-12-28).** The owner found it good, and enough for a local agent to work from. The first page with GitHub's facts, later that day, was correct and complete.

**The first review pass (2026-12-29).** The owner used the review page on real pages and found it good.

## Alternatives
- **Ask the agents only.** That is the stand-up itself. It cannot show what an agent left out.
- **GitHub only.** Exact, but it misses decisions, installs, failures and work with no pull request.
- **An hour-by-hour summary.** Tried first: accurate enough, but the results were buried.

## Questions for the owner

| ID | Question | Answer (owner, 2026-12-27) |
|---|---|---|
| Q1 | May the digest read GitHub? | Yes. Through a GitHub module, which is public (D7) |
| Q2 | When should it be ready? | No fixed time: stand-ups are for agents only, are not built yet, and will be part of the cygnus/roci system. Until then the owner runs it by hand. Since 2026-12-29: at 07:00 (D19) |
| Q3 | May agents read it, or only you? | No opinion. Default: only the owner until the stand-up exists, because of Q6. Since then: a local agent too (D10) |
| Q4 | How long are digests kept? | Asked what this is about. It is about **privacy**: a digest outlives the captured text it came from, which is gone in 24 hours. Storage is tiny, and it uses no model context unless an agent reads it. Ten digests are needed to judge quality. Default: 30 days for pages and their items; marks are kept longer, as ids and verdicts without text |
| Q5 | How do you want to mark the review pass? | In a UI (D9) |
| Q6 | May the stand-up agents see digest text if they run on a cloud model? | **Open.** It would send words derived from the screen off this Mac, which D4 rules out. Needed before the stand-up module, not before S1 to S5 |
