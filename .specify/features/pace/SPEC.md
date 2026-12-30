# Spec: pace

**Version:** 0.1 (draft for review by the group)
**Date:** 2026-12-30
**Changes:** v0.1: first version, from DECISION 0.1. Breaks only (D5).

## What it reads

| ID | Requirement | Source |
|---|---|---|
| FR-001 | Read the seconds since the last input, once a minute. Read no key, pointer position, window or app. | D3, D4 |
| FR-002 | Read the calendar as busy or free spans only. A title, place, guest or note is never read into the store or a log. A calendar can be left out by name in the settings. | D3, D4 |
| FR-003 | Without calendar access, work from input alone and say so in `status`. | D8 |

## When it nudges

| ID | Requirement | Source |
|---|---|---|
| FR-004 | A **break** is 5 minutes or more without input. A sleeping or locked Mac counts as a break. | D7 |
| FR-005 | Time without input inside a busy span is neither work nor a break: the person may be talking or watching. | D3 |
| FR-006 | **Active time** is the time since the last break ended, less what FR-005 leaves out. | D7 |
| FR-007 | Suggest a break at 50 minutes of active time, and more firmly at 90. | D5 |
| FR-008 | Hold a nudge while a busy span runs and for 5 minutes after it. | D3 |
| FR-009 | Drop a nudge once a break has started, and recall it if it is on screen. | D7 |
| FR-010 | At most 6 nudges a day, none in quiet hours, none while paused. | D5 |
| FR-011 | Every number above is a setting with that default. | D2 |
| FR-012 | `why` says in one sentence which rule caused the last nudge, or what holds the next one. | D6 |

## How it nudges

| ID | Requirement | Source |
|---|---|---|
| FR-013 | One interface, `show` and `recall`, with two implementations: a macOS notification, and NudgeHound's drop folder. | D8 |
| FR-014 | A nudge that cannot be shown is recorded as not shown and is not counted as ignored. | D7 |

## What it keeps

| ID | Requirement | Source |
|---|---|---|
| FR-015 | For each decision: time, rule, shown or held back, and when the next break began. Nothing else. | D4, D7 |
| FR-016 | The store and log are readable by the owner only, are deleted after 90 days, and go at once with `forget`. | D3 |
| FR-017 | The module opens no network connection. A test proves it. | D3 |

## Bars, fixed before any result

| ID | Requirement | Source |
|---|---|---|
| NFR-001 | **Outcome:** a break begins within 10 minutes of the decision. Nudged and held-back moments are scored alike. | D7 |
| NFR-002 | **H1:** needs Q1. At the 50-minute rule, one nudge in three is held back at random. H1 passes if the share followed by a break is at least 10 points higher when nudged, with a 95% interval (resampling whole days) above zero. Scored once, after 6 weeks. | Q1 |
| NFR-003 | **H2:** is not started unless H1 passes. Its bar is written before the learner sees an outcome. | D6 |
| NFR-004 | **Annoyance:** if the owner pauses or turns it off on 3 days of any 7, stop and ask. | D5 |
| NFR-005 | A stranger can install it on a Mac without any other ypka service. One person who is not the owner tries. | D2, D8 |

## Not known yet
- Whether idle time works from launchd and with the screen locked.
- Whether an agent that drives the mouse or keyboard looks like a person.
- Which way to read the calendar asks for the least access.
