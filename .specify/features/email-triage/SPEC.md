# Spec: email triage and the shared learner

**Version:** 0.5
**Date:** 2026-12-29
**Changes:** v0.5: E7 on the digest's S4 marks (NFR-015 to NFR-018), fixed before any mark exists, after GitHub pull-request history stopped at the feasibility count (D16). v0.4.1: FR-028, the owner's own mail that is not marked as sent, before any live label was scored. v0.4: the recorder (FR-025 to FR-027) and the live checkpoint with its stop rule (NFR-011 to NFR-013), before any live label was scored. v0.3: how the history run is done and how each bar is computed, fixed before any run (FR-023, FR-024, "How the bar is computed"; Round 5 review). v0.2: FR-020 scales only the feature evidence by temperature, not the overall rate, and excludes the trailing horizon window when scoring the tuning split (Round 4 review). v0.1: first version, from DECISION 0.1.

## Reading mail

| ID | Requirement | Source |
|---|---|---|
| FR-001 | Read Mail.app's index opened read-only. Never open it for writing, and never call a tool that changes mail. | D4 |
| FR-002 | Read only accounts on an allowlist. With no allowlist, read nothing. | D6 |
| FR-003 | Check the index's tables and columns at the start. If any needed one is missing, stop and say so. | D3 |
| FR-004 | Leave out the owner's sent mail, drafts, and spam as examples. A message in several mailboxes or accounts is read once, by its own id, at its earliest arrival. | D3 |

## Labels

| ID | Requirement | Source |
|---|---|---|
| FR-005 | Record what was seen: replied, flagged, left the inbox, trashed, still there; each with the time it was first seen. Classes are derived from this and can be derived again. | D3 |
| FR-006 | A reply is a sent message that refers to the message, and to none received later: a reply also names the thread before it. A message with the "answered" flag and no reply found is left out, since nobody knows when it was answered. | D3 |
| FR-007 | Derive one class per message at a fixed horizon: replied is `do`; else flagged is `defer`; else trashed is `drop`; else left the inbox after being read is `archive`. | D3 |
| FR-008 | A message with none of these is unlabeled, not `defer`. One that left the inbox unread is unlabeled too: a filter may have moved it. | D3 |
| FR-009 | Tag a change that hit many messages in the same snapshot as bulk, and report results with and without them. | FR-005 |
| FR-025 | The recorder looks every 5 minutes at the last 60 days of mail. It saves a change once, with the look before it and the look that saw it, since it happened in between. | FR-005 |
| FR-026 | A message's features are saved, keyed, at the first look and never again: trashed mail can vanish from the index, and with it what the learner would need. | FR-010, NFR-006 |
| FR-027 | A message that vanished keeps the marks it had. "Vanished" is not called "trashed" unless it was seen in the trash. | FR-005 |
| FR-028 | Mail from an address the owner sends from is never received mail, marked as sent or not. Mail.app can keep an unmarked copy of the owner's mail, already read, and mail between two listed accounts can arrive before its sent copy is indexed. An address counts as the owner's from 1% of the sent mail. | FR-004, NFR-011 |

## Features

| ID | Requirement | Source |
|---|---|---|
| FR-010 | Use only what was known when the message arrived: sender, sender's domain, subject words, mailing-list marks, hour and weekday, and what came earlier in the thread. | D8 |
| FR-011 | Changing any later fact (read, answered, flagged, deleted, forwarded, mailbox, a later message in the thread) leaves the features identical. A message that refers to this one is later, whatever its clock says. Tests prove both. | FR-010 |

## Learner (`ypka.learn`)

| ID | Requirement | Source |
|---|---|---|
| FR-012 | No import from, and no word of, any ypka module. Actions, feature groups and the baseline's key are parameters. | D8 |
| FR-013 | `predict(entity, groups, at)` and `update(entity, groups, outcome, at, exposure=None)` are separate, each with its own time. | D8 |
| FR-014 | A prediction has a probability per action, a margin, an amount of evidence, and a contribution per feature group. | D8, D10 |
| FR-015 | Naive Bayes with smoothing per feature group, a fixed total prior per group, the group's mean log-likelihood (so a long subject does not shout), explicit "absent" values, and decay by clock time for all counts alike. | D8 |
| FR-016 | Corrections weigh the same as observations. | D8 |

## Evaluation

| ID | Requirement | Source |
|---|---|---|
| FR-017 | Walk through messages in order of arrival: predict, and learn from a label only once it could have been known. A reply is known when it is sent; "no reply" only when the horizon has passed. | D9 |
| FR-018 | Baselines: the overall rate, and the rate per sender smoothed toward the overall rate. Both learn under FR-017. Each has its own decay and smoothing, chosen for itself under FR-020, so the learner is not compared with a weakened baseline. | D9 |
| FR-019 | History answers one question: replied within 7 days, or not, for messages at least 30 days old. It has no time for flagging or archiving, so those are never mixed with labels from snapshots. | D7 |
| FR-020 | Settings (decay, smoothing, one temperature on the evidence, not on the overall rate, and the threshold) are chosen on the first 30% of the time span, using only labels known by its end and scoring only arrivals before the trailing horizon window. The rest is run once, starting from what was learned in the first part. | D9 |
| FR-023 | The history run has two halves. `tune` sees only mail that arrived before the split and labels known by it, and writes its choices to a file. `test` takes only that file, with the same code and accounts. `tune` first rehearses all of `test` on the first part alone, and says only that it worked. | FR-020 |
| FR-024 | `test` runs once. It leaves a mark before the first score and refuses if there is one. What can be checked is checked before the mark: an earlier result, the settings, and that the number of examples, in all and in the first part, is within 1% of what `tune` saw. A refusal does not say which. After a crash, running it again is a decision written in `reviews/`. | D9 |

## Exposure

| ID | Requirement | Source |
|---|---|---|
| FR-021 | What the join with SeeSaw returns holds ids, times and counts only. A test proves its type has no place for a title or text. | D5 |
| FR-022 | On-screen time is an estimate from the next event, and is named so. Missing exposure means "not known". | D3 |

## The bar (set 2026-12-29, before any model saw real mail)

Measured on the last 70% of the time span, all listed accounts together; each is also reported alone.

| ID | Requirement | Source |
|---|---|---|
| NFR-001 | **Learns more than a sender table:** log loss at least 5% below the better baseline, with a 95% interval (resampling whole weeks) above zero. | D9 |
| NFR-002 | **Useful when it speaks:** some threshold, chosen on the first 30%, gives precision of at least 0.70 with recall of at least 0.30 on replies. The better baseline's figures and the area under each precision-recall curve are reported beside it, to tell a drifting threshold from no learning. | D9 |
| NFR-003 | **Attributions add something (H2):** removing the sender groups or all other groups each worsens log loss by at least 2%. If one group does all the work, a table is enough. Groups that overlap can fail this while NFR-001 passes; then H2 is reported as not shown, not as false. | D10 |
| NFR-004 | **Reuse (H1):** the second module passes NFR-001 on its own data with no change to `ypka.learn`. | D8 |
| NFR-009 | **Exposure per client:** of 20 known messages opened in the test session, at least 16 are matched to the right one and at most 1 to a wrong one. Otherwise that client has no exposure feature. | D3 |


**How the bar is computed** (fixed 2026-12-29, before any run; source: D9)
- **Span:** from the first to the last example's arrival, all accounts together, with one split time. It starts at the first of four weeks in a row with at least 5 examples each, so stray old dates cannot stretch it.
- **Enough to tune on:** the part of the first 30% that is scored has at least 12 weeks with mail, 30 replies and 30 messages without one. Otherwise there is no run.
- **Age:** the 30-day age limit counts from the moment `tune` ran.
- **NFR-001:** the better baseline is picked once, on the whole 70%. The improvement is relative to it; 5% is the point estimate, and the interval must be above zero. Here and below, the unrounded figure decides.
- **NFR-002:** judged on the 70% only. If no threshold meets the bar in tuning, the best fallback is used and the report says so. The same holds for the baseline.
- **NFR-003:** relative to the full learner, point estimates; settings are chosen again after a removal. Sender groups are sender and domain; mailing-list marks belong to the others.
- **Accounts and years** are slices of one learner's scores.
- **Forgetting:** half-lives of 14, 30, 90, 180 and 365 days, or none, are offered to the learner and to both baselines.
- **Known limit:** mail marked "answered" with no reply found is left out (FR-006), and that mark may be younger than the split. The index cannot tell. How many were left out is kept on the Mac.
- **Record:** the digest of the settings file and the commit are posted on the pull request before `test`, so that a second run or an edited file would show.
- **Published:** relative improvements, the interval, pass or fail, and rounded precision and recall. Precision and recall are withheld for the overall rate, and for any rule that says "reply" to half the mail or more, since its precision is close to the reply rate. Other figures can give away how often the owner replies, and stay on the Mac.

If NFR-001 fails, try one other learner behind the same interface, once, and report it as a second attempt on the same data. If that fails too, stop and report.
Accuracy is not used: always saying "no reply" would score well.

## The live checkpoint (set 2026-12-29, before any live label was scored)
The history run showed that the learner beat a sender table over years, not that it does so today. This settles that, once.

| ID | Requirement | Source |
|---|---|---|
| NFR-011 | **Question:** will the owner open this message within 7 days of its arrival? Only mail that arrived after the recorder's first look counts. "Opened" is known at the look that first saw it read, even if that was its first look; "not opened" 7 days after arrival, also when it vanished unread. Mail opened together with 9 or more others in one look is left out (FR-009). | D15, D9 |
| NFR-012 | **When and how:** scored once, 25 weeks after the first look. The first 8 weeks are for tuning, by FR-020, and need 30 scored messages of each outcome. The next 16 weeks are the test and need 100 of each. The last week lets the labels settle; there is no 30-day limit. If a number is missing, wait until week 32 and score then. Counting labels is allowed before; scoring is not. The bar is NFR-001, computed as for the history run in all else. | D9 |
| NFR-013 | **Stop rule:** if NFR-001 fails, or a number is still missing in week 32, email learning ends with a report. No second learner is tried on these labels. Either way the recorder is then removed and its store deleted, unless the owner decides otherwise. | D9, D1, D5 |
| NFR-014 | **Before any suggestion:** NFR-002's precision and recall are not enough for "opened", since a rule that flags everything could reach them if much is opened. The learner's precision must also be at least 5 points above the better baseline's when that flags the same number of messages, with a 95% interval (resampling whole weeks) above zero. And the owner agrees. | D9, D15 |

**Decided now, reported beside it:** the result with mail opened in bulk, and without mail already read at its first look, since a filter can mark mail read. Gaps
between looks of more than an hour are counted and reported: Mail.app or the Mac was asleep.

**To settle before scoring:** what "opened" means in each client, and whether a tool or another device sets it (E5). If a tool's opening cannot be told from
the owner's, NFR-011 is decided anew before anything is scored.

**Known limit:** 16 test weeks make a wide interval. A small real gain can fail; that is accepted.

## The second module (E7, set 2026-12-29, before any mark existed)
GitHub pull-request history stopped at the feasibility count (D16, `reviews/e7-feasibility-2026-12-29.md`), so H1 (NFR-004) is **not tested** yet. This fixes the fallback test on the stand-up digest's S4 review marks before any mark exists, with **no change to `ypka.learn`**. No adapter is built until marks exist.

| ID | Requirement | Source |
|---|---|---|
| NFR-015 | **Question, label and settlement:** among digest items marked by 7 days after first appearance, which stand as `not_ok` (`wrong` or `follow-up`) rather than `ok`? Each item is counted once by `key`, with `arrived` = first-page creation time (`shown_ms`) and features taken from the first page only. Because `Marks.set` replaces rows and `clear` deletes them, the label is the newest mark standing for `key` at settlement — on whichever page it was made (as `Marks.latest()` reads it) — saved once by the recorder, with `known_at` = the settlement look time; later edits or clears are ignored. Settlement must occur between day 7 and day 8 (`shown_ms + 7d` to `shown_ms + 8d`); if the Mac was asleep and the first look is after day 8, the item is left unlabeled and counted locally. Unmarked items at settlement are unlabeled, never called `ok`. | D16, D8, D9 |
| NFR-016 | **Features known at prediction time and baseline key:** only fields fixed when the first page is written (keyed HMAC `project`, `kind`, `source` including `from_github`/`has_earlier_words`, `checker` verdict and settlement flags, `refs` presence/PR state/brief check and review states, `time` weekday and hour bucket, and keyed HMAC `words` of the item's text). Changing any mark or later page leaves features identical (tested as in FR-011). Baseline key is `project` (`PerKeyRate(key_group="project")`). Because pages expire after 30 days, the future recorder must save keyed features only (owner-only 0600, no plaintext, NFR-006) before page expiry, start before $t_0$, and receive its own review and the owner's yes before running in the background. | D16, D8, NFR-006 |
| NFR-017 | **Split, minimums and one-shot run:** uses `ypka.learn.tune` and `ypka.learn.evaluate` separately, with the settings digest posted before `evaluate` runs once and no change to `ypka.learn`. Start $t_0$ is the first marked page after the recorder starts. Counting marks is allowed before scoring; scoring is not. Bar is NFR-001 (log loss at least 5% below the better of `OverallRate` and `PerKeyRate(key_group="project")`, with 95% whole-week cluster interval above zero). Exact windows and minimums are listed below. | D16, D9, NFR-004 |
| NFR-018 | **Stop rule and teardown:** stop early if (a) no item is marked within **4 weeks of the recorder's start**, (b) fewer than **15 total marks** exist by $t_0 + 4$ weeks, or (c) the tuning minimum is still unmet at $t_0 + 12$ weeks. Otherwise stop at $t_0 + 32$ weeks if the test minimum is still unmet. On any stop for insufficient marks, H1 is recorded as "not tested (insufficient marks)". If the run completes and NFR-001 fails, H1 is recorded as "not shown on this module", and as "refuted" only if the 95% interval's upper end is below 5% (no change to `ypka.learn` is allowed for NFR-004). Either way — after a completed run or on any stop — the recorder is removed and its store deleted, unless the owner decides otherwise (as in NFR-013). | D16, D9, D1 |

**Windows, minimums, and arithmetic check (all reachable before week 32):**
- **Tuning split:** `split_at` = $t_0 + 8$ weeks (`56` days). With settlement delay $\le 8$ days, FR-020's burn-in ($2 \times 8\text{d} = 16\text{d}$) and trailing horizon ($8\text{d}$) leave at least `32` scored days (`4.57` weeks, spanning 5 calendar weeks). Minimum in the scored tuning window: **15 scored items of each outcome** (`ok` and `not_ok`), and scored marks (both outcomes combined) in at least **4 distinct calendar weeks**. If week 8 is short, `split_at` moves once to the first week $w \in \{9, 10, 11, 12\}$ meeting this minimum (`60` scored days / `8.57` weeks at $w = 12$).
- **Test split:** spans the **16 weeks** after `split_at` (weeks $w$ to $w + 16$); moving `split_at` alone does not lengthen the test beyond 16 weeks. Minimum: **45 scored items of each outcome**, and scored marks (both outcomes combined) in at least **10 distinct calendar weeks**.
- **When scored:** once items from week $w + 16$ pass their 8-day settlement window (week $w + 18$: **week 26** normally, or up to **week 30** if $w = 12$). If the test minimum is still short then, do not peek at intermediate weeks: extend the test end to **week 30** (`18` to `22` test weeks total, settled by week $31 + 1\text{d} <$ **week 32**) and score **once at week 32** if the minimum is met, otherwise stop.
- **Rate check:** normal tuning needs $15 / 4.57 = 3.28$ rarer-class items/week (or $1.75$/week at $w = 12$); normal test needs $45 / 16 = 2.81$/week (or $2.05$–$2.50$/week across 18–22 weeks by week 30). Every minimum fits inside week 32.

**What these marks cannot show:**
- **Opening and selection bias:** marks are made only when the owner opens the digest page and clicks a verdict. Days or items the owner skips have no mark; scoring therefore reflects *reviewed* items, not all digest items.
- **Mixed label and not the same as attention:** `not_ok` joins two opposite verdicts — `wrong` (the digest erred) and `follow-up` (the item is right and still matters) — neither of which is the same as "needs attention" in the email sense. That split is reported locally alongside the run (never published, per D14). Passing NFR-001 tests whether `ypka.learn` transfers unchanged to a second ypka module's own verdicts (H1), not whether it predicts human attention in general.
- **Model drift:** screen-derived digest items are written and checked by local Ollama models; changing those models shifts item features and error rates over the 26–32 week window.

## Privacy

| ID | Requirement | Source |
|---|---|---|
| NFR-005 | Every script and log prints counts and scores only. Error messages from the database are not repeated, since they can quote values. | D5 |
| NFR-010 | What is published (repository, pull requests) holds scores and pass or fail, not counts of the owner's mail. | D14 |
| NFR-006 | Nothing stored holds a sender, subject or address in the clear: a feature is a keyed HMAC, with the key in an owner-only file. Files are 0600 and deleted rows are overwritten. | D5 |
| NFR-007 | Tests and examples use invented mail only. | D5 |
| NFR-008 | Mail is data. Nothing in a message is followed as an instruction. | D4 |

## Not in v0.1
Suggestions to the owner, any action on mail, bodies, Proton Mail, cloud models, bandits or other policy learning.
