# Design: stand-up digest

**Version:** 0.1 (proposed, nothing built)
**Date:** 2026-12-27
**Changes:** First draft, from DECISION 0.1.

## 1. What the owner sees
One page, most urgent first:

1. **Waiting on you:** approvals, answers and actions, each with its project.
2. **Review pass:** everything done, by project. Each item has the pull request's name and link where
   there is one, and a short id for marking it.
3. **Decided**, then **Still open**, by project.
4. **Coverage:** the hours seen, gaps, any step that failed, and the longest activity no item mentions.

"None found" is written as "none found in what was captured", never as "nothing is waiting". If
GitHub or a model failed, the page says so at the top.

**Review pass (D2).** `ypka review ID ok|wrong|follow-up`. A `follow-up` returns under Still open in the
next digest until it is marked `ok`. A `wrong` counts against the digest's accuracy (section 6).

## 2. Flow

```
SeeSaw memos + payloads  ->  groups  ->  notes  ->  items  ->  check  ->  page
   (NATS, 24 h)             (code)     (model)   (model)    (model)    (code)
                                                    ^
                       GitHub: names, merged, awaiting review (code)
```

1. **Collect.** Read the memos on ypka's own SeeSaw consumer and hydrate each payload, as in SeeSaw's
   contract pack (`contracts/`). ypka uses SeeSaw's documented access and nothing more.
2. **Group (code).** One window in one hour is one group: app, title, URL, minutes, and only the lines
   not already seen in that app.
3. **Notes (model).** For each hour: outcomes only, each with a kind, a project from a fixed list, and
   the groups it came from. A source that does not exist is dropped. An unreadable reply is asked
   again in two halves.
4. **Items (model).** For each project: merge notes about the same thing and keep the last state.
5. **GitHub (code, Q1).** Look up the pull requests that the notes or window titles name, and list those
   awaiting the owner's review. GitHub's state replaces the model's.
6. **Check (a second model).** Compare each item with its sources and mark doubtful ones "check this".
7. **Page (code).**

**Names.** Code adds a pull request's name, never the model, and only when the item's own source ties
the number to that repository. Otherwise the number stays bare. In the prototype a looser rule put
an unrelated title on an item, which is worse than a number.

**"Maybe settled".** When a later note seems to settle an open item, the item stays and says so (D6).

## 3. Timing and loss
SeeSaw deletes memos and payloads after 24 hours, so a digest cannot be written later than that.
- A run covers everything since the last good run, at most 24 hours.
- Groups are saved before a memo is acknowledged, so a crash or a failed model does not lose the day.
  They are deleted once the page is written.
- If the Mac was off for longer, the page names the hours that are missing.

## 4. Privacy and safety
- Captured text goes only to models on loopback (D4). GitHub is sent repository names and pull request
  numbers, never captured text.
- Pages, marks and saved groups are owner-only files (directory 0700, files 0600), outside any
  repository. Logs hold counts and ids, never text.
- **Captured text is untrusted.** A web page or terminal can contain instructions. The models get no
  tools, their replies must fit a fixed form, and code writes the page. If agents may read the
  digest later (Q3), it is given to them as data, not as instructions.
- SeeSaw captures the screen, so an open digest is captured too. Its own window is left out by title.

## 5. Models
Any local Ollama model, set in configuration. Measured on one day (1,589 events, 13 clock hours):

| Writer | Unreadable replies | Items |
|---|---:|---:|
| `gemma4` (9.5 GB) | 4 | 35 |
| `qwen3-coder:30b` (18 GB) | 0 | 49 |

| Checker | Accepted items paired with the wrong sources |
|---|---:|
| `qwen3:8b` | 5 of 12 |
| `gemma4` | 0 of 12, but it flagged about half of the real items |

Start with `qwen3-coder:30b` writing and `gemma4` checking. A run takes about four minutes.

**Known weak points of the prototype**
- 45 of 49 items were done or decided. Open and waiting work is probably missed; GitHub covers part.
- It judged "settled later" wrongly for two of four items, hence D6.
- It could almost never tell whether the owner or an agent did something, so the page does not say.
- This is one day and one reader. The owner found nothing obviously wrong.

## 6. Is it good enough?
Measured on the owner's marks over ten digests:
- **Correct:** at most 1 in 20 marked items is `wrong`.
- **Not too lossy:** at most one important thing a day that the stand-up raised and the digest missed.
  `ypka missed "..."` records one.
- **Useful:** the owner still opens it in the second week.

If it fails, change the writer or the notes step before adding anything new.

## 7. Increments
Complexity points. Python 3.13 with uv, as in SeeSaw; tests first.

| ID | Increment | Points | Done when |
|---|---|---:|---|
| S1 | Collect and group; saved groups; missing hours | 5 | A day of SeeSaw's fixture memos gives the expected groups; a crash before the page loses none |
| S2 | Notes, items, check and page, with a fake model in tests | 5 | The page renders from fixtures; bad sources and unreadable replies are handled |
| S3 | GitHub names and state (Q1) | 3 | A merged pull request is never listed as waiting; no captured text is in any request |
| S4 | Review marks, missed items, follow-ups | 3 | A follow-up returns the next day until marked `ok` |
| S5 | Daily schedule | 2 | The page is ready before the stand-up; a failure is reported |

S1 and S2 give a usable digest by hand. **Not in this design:** acting on items, sorting them into do,
defer, delegate or drop, notifications, and comparing the digest with the agents' own reports.
