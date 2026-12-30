# Spec: pace

**Version:** 0.8 (the calendar, by way of a file)
**Date:** 2026-12-30
**Changes:** v0.8: from DECISION 0.4. A separate exporter reads the calendar and pace reads only its file of busy times (FR-002, FR-003, FR-021); `forget` and `off` cover that file (FR-016); the stored result does hold the time it was scored, which v0.7 denied (FR-016). v0.7: records of an H1 that nobody scores are deleted too (FR-016), and its result is stored (FR-015). v0.6: when H1 begins and ends, a minimum for a firm answer, and which decisions count, all before H1 is switched on and before any real decision was read (NFR-002). v0.5: a notification may stay until it is dismissed (FR-013); a nudge is stored before it is shown (FR-020); what happens at the third pause (NFR-004); two open points answered. v0.4: from DECISION 0.3. The 90-minute nudge also waits for input (FR-008); recall only where it is possible (FR-009, FR-013); both nudges have normal urgency (FR-013); "deleted", no longer "overwritten", what `forget` keeps, and at least 7 days of retention (FR-016); a folder of its own (FR-019); one look a minute (FR-020). v0.3, which also changed FR-005: what a locked screen, a gap between looks and a break that begins just before a nudge count as, all before any real use (FR-004, FR-008, FR-015, FR-018, NFR-001). v0.2: from DECISION 0.2. NFR-002 has a new design, because the first could not detect its own bar; retention is 14 days, not 90; meetings, pauses and caps are made exact; a list of what may be published (`reviews/delphi-2026-12-30.md`). v0.1: first version, from DECISION 0.1. Breaks only (D5).

## What it reads

| ID | Requirement | Source |
|---|---|---|
| FR-001 | Read the seconds since the last input, once a minute. Read no key, pointer position, window or app, and need neither Accessibility nor Input Monitoring. | D3, D4 |
| FR-002 | Read the calendar as busy or free spans only. The type the reader returns has a start and an end and no place for anything else; a test proves it. A calendar can be left out by name in the settings, and that name never reaches the store, a log or an error message. Pace opens only `busy.json` (FR-021), never the calendar or the exporter's source; a test proves it. | D3, D4, D19 |
| FR-003 | Without `busy.json`, or when it is broken or more than 15 minutes old, work from input alone and say so in `status`. | D8, D19 |
| FR-021 | The **exporter** is a process of its own, on its own schedule. It reads a source and writes `busy.json`, which holds the time of writing and a list of starts and ends, and nothing else. It leaves out all-day entries, entries of 24 hours or more, and calendars left out by name (upper and lower case count as the same). It keeps what overlaps the time from 1 hour ago to 24 hours ahead, whole and not cut, so that a long meeting stays busy from its start. Spans that overlap or touch become one, so a double booking does not show; the 24 hours count for a single entry, never for a joined span. The time of writing is never later than the source's own, so that two delays can't add up. One entry it can't read, a time without an offset, or a source that is not fresh means no export. No error or log names a path, a calendar or an entry. It writes nothing while pace is off, or in a folder that pace did not mark (FR-019). A source is a small part that can be exchanged; there is no default path to anyone's own files. Known limit: a source that does not say so can't tell a declined or "free" entry from a busy one. | D3, D4, D14, D19 |

## When it nudges

| ID | Requirement | Source |
|---|---|---|
| FR-004 | A **break** is 5 minutes or more without input. A locked or sleeping Mac is time without input, also inside a busy span, so it is a break after 5 minutes and not at once. A break starts at the last input, not at the minute it was noticed. Breaks are noticed in quiet hours and while paused too. | D7 |
| FR-005 | Time without input inside a busy span, on a Mac that is neither locked nor asleep, is neither work nor a break: the person may be talking or watching. Time with input inside it is work. | D3 |
| FR-006 | **Active time** is the time since the last break ended, less what FR-005 leaves out. It starts from zero after a pause or quiet hours. | D7 |
| FR-007 | Suggest a break at 50 minutes of active time, and more firmly at 90. The 90-minute nudge comes whether or not the first was held back. | D5 |
| FR-008 | Hold a nudge while a busy span runs, for 5 minutes after it, and when one starts within 15 minutes. A delayed nudge keeps its rule and is marked as delayed. No nudge, the one at 90 minutes included, comes in a minute without input: the chair may be empty. It waits for the next input. | D3 |
| FR-009 | Drop a nudge once a break has started, and recall it if it is on screen and can be recalled. A pause and `off` recall it too. | D7 |
| FR-010 | At most 6 decisions a day at 50 minutes, counted alike whether shown or held back, and at most 3 nudges at 90. None in quiet hours, none while paused. | D5 |
| FR-011 | Every number above is a setting with that default. | D2 |
| FR-012 | `why` says in one sentence which rule caused the last nudge, or what holds the next one. | D6 |
| FR-018 | A gap of more than 3 minutes between two looks that sleep does not explain, or a clock that went back, is **unknown**: neither work nor a break. Sleep is measured, never guessed from a gap. | D7 |
| FR-020 | Once a minute: read the signals, decide, show, store; once a day, delete what is too old. Each round loads the state again under the lock, and lets the lock go while a nudge is shown or recalled. A pause, `off` or `forget` that comes in between wins, and a nudge just shown is then recalled. A nudge is stored, as `failed`, before it is shown, so a crash in between can't nudge twice. | D7, D14 |

## How it nudges

| ID | Requirement | Source |
|---|---|---|
| FR-013 | One interface, `show` and `recall`, with two implementations: a macOS notification, and NudgeHound's drop folder. A dropped nudge says `"escalate": false` and carries a fixed text and a random id: no minutes, no calendar, no name. Both nudges have normal urgency, so that a snooze holds; the one at 90 minutes only has firmer words. A macOS notification can't be recalled from a script and may stay until it is dismissed. | D8 |
| FR-014 | A decision is `sent`, `held back` (at random) or `failed` (could not be handed over). `sent` does not claim that it was seen. | D13 |

## What it keeps

| ID | Requirement | Source |
|---|---|---|
| FR-015 | For each decision: time, rule, `sent`, `held back` or `failed`, delayed or not, active time in steps of 10 minutes, breaks so far that day, and when the next break began, or that this is unknown. Besides that: the dates it was paused or off, one row of current state that is overwritten, and, once H1 is scored, one row with the result that may be published. Nothing else, and no log of single minutes. | D4, D7, D14 |
| FR-016 | Store, log and settings are readable by the owner only (0600, in a 0700 directory that is not synced). Rows and logs are deleted after 14 days; while H1 is tested, 2 weeks after it is scored, but never later than 4 weeks after its 12 weeks are over, scored or not. If they go unscored, its answer is **not shown**; until then `status` says that it waits to be scored. The result is stored before the settings say that H1 is scored, and either of the two means that it is: it is shown again, never computed again. The stored result holds the time it was scored, which a repair after a crash needs, and that time is never published. It stays until `forget`. After a `forget` it says that the result was deleted. The setting can't go below 7 days, which NFR-004 needs. `forget` deletes at once all but the settings and whether it is off, the pause days of NFR-004 and `busy.json` included. `off` deletes `busy.json` too, and the daily cleaning deletes one more than a day old, in case the exporter has stopped. Pace also deletes the files that NudgeHound keeps of its nudges. "Deleted" is no promise about old disk blocks, and a backup may keep copies. | D3, D14 |
| FR-017 | The module opens no network socket and starts no network tool, loopback included. A test proves it. | D3 |
| FR-019 | Pace marks the folder it creates. No command reads, changes or deletes anything in another folder that is not empty. | D14 |

## Bars, fixed before any result

| ID | Requirement | Source |
|---|---|---|
| NFR-001 | **Outcome:** a break begins within 10 minutes of the decision. A break counts if it completes after the decision, even if its last input came just before: whether the person stays away is settled after the nudge. `sent` and `held back` are scored alike; `failed` counts as `sent` (D13). A decision is known 15 minutes after it. If an unknown gap (FR-018) falls in that time and no break was seen, its outcome is unknown and it is left out. The number left out on each side is compared, on this Mac only: if they differ much, the result is not trusted. | D7, D13 |
| NFR-002 | **H1:** needs D16. The 50-minute decisions of a day are taken in pairs, and one of each pair, at random, is held back. An unpaired last decision of a day is kept in scoring: the difference is the overall share for `sent` less that for `held back`. Scored once, at 180 known 50-minute decisions (30 days or more, by FR-010), or at 12 weeks; the first 180 count, in the order they were made. The time H1 is switched on is stored, and only decisions made in the 12 weeks from then count, whenever it is scored. **After those 12 weeks nothing is held back any more and H1 closes, whether or not anybody has scored it.** Nobody looks at the outcome before that one scoring. With fewer than 10 days that have a known decision, or fewer than 40 known decisions, or when it can't be computed, the answer is **not shown**. Otherwise: **shown** if the 95% interval of the difference (resampling whole days) is above zero; else **refuted** if all of it is below 10 points; else **not shown**. It can find a gain of about 20 points, not of 10. If the first week shows that 180 cannot be reached in 12 weeks, H1 is dropped before it starts. | D16 |
| NFR-003 | **H2:** is not started unless H1 is shown. Its bar and how long its data is kept are written before the learner sees an outcome. It must predict the gain from a nudge, not only a break that would have come anyway. With so few values kept (D14) and so few decisions a day, it may stay untested even if H1 is shown; then it is closed, and no more is kept for its sake. | D6, D14 |
| NFR-004 | **Annoyance:** if the owner pauses or turns it off on 3 days of any 7, stop and ask: on the third day pace turns itself off and says so. `resume` is the answer "go on". | D5 |
| NFR-005 | A stranger can install it on a Mac without any other ypka service. One person who is not the owner tries. | D2, D8 |

## What may be published
Only these, about a real person's use (D9): whether H1 is shown, refuted or not shown; the difference in points with its
interval; and whether NFR-004 stopped the module. Never counts, hours, dates, times of day or anything per day. The
program that writes a public result has no place for anything else, and a test proves it. No check can recognise every
personal figure in prose, so the reviewer still looks.

## Not known yet
- Whether "something keeps the display awake" tells a video from an empty chair (D18).
- ~~Which way to read the calendar asks for the least access.~~ Answered: none for pace itself (D19). The exporter reads what the owner already lets another tool write, or a service that gives out busy times only.

**Answered by P1 (2026-12-30).** Idle time and the lock can be read from launchd and with the screen locked. An agent
that moves the mouse can look like a person: macOS has two common ways to send such events, and only one of them is
told apart from real hardware. So a Mac that an agent works on may count as active time, and a nudge may come to an
empty chair. Pace can't rule this out.
