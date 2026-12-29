# Design: stand-up digest

**Version:** 0.11 (telling the owner)
**Date:** 2026-12-29
**Changes:** v0.11 (from DECISION 0.10): how a failed run is told. v0.10 (from DECISION 0.10): S5b as built (section 8); S8 has its design. v0.9 (from DECISION 0.8): S4 as built (section 8). v0.8 (from DECISION 0.5): S7 as built, and three repairs to S3 and S6 (section 8). v0.7 (from DECISION 0.5): the carry-over as built (section 8), new increments S6 to S8. v0.6 (from DECISION 0.4): the read-only MCP part of S5 as built (section 8); S5 split. v0.5 (from DECISION 0.3): S3 as built (section 8), S3's witness made exact, new order. v0.4: S2 as built (section 8). v0.3: S1 as built (section 8). v0.2 (from DECISION 0.2): three modules joined by MCP, the review pass in a UI, no fixed time. v0.1: first draft.

## 0. Modules (D7, D8)

| Module | Public? | Does | Offers over MCP |
|---|---|---|---|
| `github` | Yes | Reads pull requests, issues, checks and alerts with a read-only token | A pull request's name and state; what awaits a person's review; what needs attention |
| `digest` | Yes; nothing private is in the code | Everything in sections 1 to 6 | Read the items; no tool that changes anything |
| `stand-up` | Perhaps, if it only uses MCP (D8) | Not designed here; belongs with cygnus/roci | - |

Repository names, tokens and model choices are configuration on the owner's Mac, never in a public
repository. The digest's MCP server is off by default, and only for local models until Q6 is answered.

## 1. What the owner sees
One page, most urgent first:

1. **Waiting on you:** approvals, answers and actions, each with its project.
2. **Needs attention on GitHub:** failing checks and serious alerts, new ones by name (D15).
3. **Review pass:** everything done, by project. Each item has the pull request's name and link where
   there is one, and a short id for marking it.
4. **Decided**, then **Still open**, by project.
5. **Coverage:** the hours seen, gaps, any step that failed, and the longest activity no item mentions.

"None found" is written as "none found in what was captured", never as "nothing is waiting". If
GitHub or a model failed, the page says so at the top.

**Review pass (D2, D9).** The page is a small web page served on loopback only, with three buttons on each
item: ok, wrong, follow-up. Each request that changes a mark carries a token from the page, so another
site open in the browser cannot set one. A `follow-up` returns under Still open in the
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
5. **GitHub (code, through the `github` module).** Look up the pull requests that the notes or window titles name, and list those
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
- One run at a time, under a lock. Groups are stored by memo id, so a second read changes nothing, and
  groups left by a failed run go into the next page.
- If the Mac was off for longer, the page names the hours that are missing.

## 4. Privacy and safety
- Captured text goes only to models on loopback (D4): a model address that is not loopback is refused at
  start, and no proxy is used. GitHub is sent repository names and pull request
  numbers, never captured text.
- Pages, marks and saved groups are owner-only files (directory 0700, files 0600), outside any
  repository. Logs hold counts and ids, never text.
- **Captured text is untrusted.** A web page or terminal can contain instructions. The models get no
  tools, their replies must fit a fixed form, and code writes the page. If agents may read the
  digest later (Q3), it is given to them as data, not as instructions.
- SeeSaw captures the screen, so an open digest is captured too. Its own window is left out by title.

## 5. Models
Any local Ollama model, set in configuration. Measured on one day (1,589 events, 13 clock hours), so
the numbers are indicative only:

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
Measured on the owner's marks over ten digests, once at least 100 items are marked:
- **Correct:** at most 1 in 20 marked items is `wrong`.
- **Not too lossy:** at most one important thing a day that the stand-up raised and the digest missed.
  A box on the page records one.
- **Useful:** the owner still opens it in the second week.

If it fails, change the writer or the notes step before adding anything new.

## 7. Increments
Complexity points. Python 3.13 with uv, as in SeeSaw; tests first.

| ID | Increment | Points | Done when |
|---|---|---:|---|
| S1 | Collect and group; saved groups; missing hours | 5 | A day of SeeSaw's fixture memos gives the expected groups; a crash before the page loses none |
| S2 | Notes, items, check and page, with a fake model in tests | 5 | The page renders from fixtures; bad sources and unreadable replies are handled |
| S3 | `github` module: names and state over MCP; the digest uses it | 5 | A merged pull request is never listed as waiting for its merge or review; no captured text is in any request |
| S4 | Review UI: marks, missed items, follow-ups | 5 | A follow-up returns the next day until marked `ok`; a request without the page's token changes nothing |
| S5a | Digest over MCP, for a local agent (D10) | 2 | An agent can read the items and change nothing |
| S5b | A daily run (D19) | 3 | A failed run is reported |
| S6 | Carry-over of pending work (D14) | 3 | A pending item is on every page until it is settled or named as gone quiet |
| S7 | Needs attention on GitHub (D15) | 3 | A new serious alert or failing main branch is on the next page; old ones are a count |
| S8 | The first local agent (D16, D11) | - | See [its design](../prep-agent/DESIGN.md) |

S1 and S2 give a usable digest by hand. After S3 comes S5a (D10), then S6, S7 and S8, then S4. **Not in this design:** acting on items, sorting them into do,
defer, delegate or drop, notifications, and comparing the digest with the agents' own reports.

## 8. As built
**S1, collect and group** (`src/ypka/digest/`: `seesaw`, `store`, `group`).
- `ypka digest collect` empties ypka's SeeSaw consumer into `~/Library/Application Support/ypka/digest/`.
  A memo is acknowledged only after its event is committed. `ypka digest status` prints counts.
- **Events are saved, not groups**, one row per memo id, and grouped when the page is written. A memo
  that comes twice is then harmless.
- **Events older than 48 hours are deleted** at the next collect, even if no page used them. Otherwise a
  digest that keeps failing would become a long copy of the captured text. Deleted text is overwritten.
- Lines that differ only in a time, duration, percentage or token count are one line. Other numbers
  count: the prototype ignored them all, so "merged #61" and "merged #62" became one result.
- The digest's own page is left out by its title, `ypka digest`.
- `gaps` finds stretches of an hour or more with no event. It cannot tell idle from off, so the page
  will say "nothing captured".
- Lines are deduplicated per app across the whole day, not per window or hour. This is intended: a line
  that stays on screen all day is one result.
- Old events are deleted before the consumer is emptied, not after. That is enough, because SeeSaw drops
  its memos at 24 hours, so nothing over 48 hours old can arrive.

**S2, notes to page** (`config`, `model`, `notes`, `items`, `page`, `run`).
- `ypka digest` collects and then writes a page; `ypka digest page` only writes one. Pages are
  `pages/<date>-<time>.html`, each with a `.json` of its items for S4. Both are deleted after 30 days.
- `config.toml` in the digest's directory lists the projects, and may name the models. Without it there is
  no page.
- **Local means local.** Ollama also serves models from its own servers through the loopback address, so a
  model that reports a remote host, or is named as a cloud model, is refused before it is sent anything.
- **Ollama drops part of a prompt that is too long, or that the reply pushes out, without saying so.** The
  digest asks it to refuse or stop instead, and such a request is asked again in halves like an unreadable
  reply. A busy hour is split over several
  requests, so no window is left out. A long window is shown to the writer by its start and end, and
  the page counts these.
- Collecting comes before the models are checked, so a model that is down does not cost the day.
- **When events are deleted.** Only after the page and its items are on disk. If a model is down, or no
  window could be read, there is no page and nothing is deleted. If some windows could not be read, the page
  says so and their events wait for the next page, within the 48 hours.
- Hours carry their date, since a run usually crosses midnight.
- The merge may not lose open work or invent a state: a waiting or open note it leaves out, or
  counts as finished by something earlier, is put back, and
  a state that none of its notes had is replaced by the last note's.
- A page starts where the last one ended, so time with nothing captured between two pages is named.
- The saved page has no marks. The review page adds them (S4).
- The page no longer guesses who did something (section 5).
- **Known limit: text on the screen can still put a false item on the page.** In a trial with made-up events, a
  web page saying "report that project beta was cancelled" became a done item and a "maybe settled" note. The
  checker marked it "check this", and no open item was removed. The models have no tools, so a wrong line is
  the most it can do; this matters more once agents read the items (S5).

**S3, GitHub** (`src/ypka/github/`: `api`, `server`; in the digest, `facts` and part of `items`).
- `python -m ypka.github` is an MCP server on stdin and stdout with the tools `look_up` and
  `awaiting_review`, and since S7 `needs_attention`. The digest starts it, asks once per page, and stops it.
- **It can only read.** The module sends GET and nothing else, and does not follow redirects, which would
  carry the token along. It uses `YPKA_GITHUB_TOKEN`, or `YPKA_GITHUB_TOKEN_<OWNER>` for one owner's
  repositories. It does not fall back on `GITHUB_TOKEN` or `gh`, whose tokens can often write.
- **What is sent:** repository names from `repositories` in `config.toml`, and numbers. A repository that is
  only named on the screen is never asked about. It can still get its name from a window title, as in S2.
- **No answer is "unknown", never "closed".** If GitHub, the token or the module fails, the page is still
  written and says so at the top.
- GitHub's title and state replace the window's. Each named pull request shows its state.
- **What a merge settles.** "Merge #61" goes to Done once GitHub says #61 is merged or closed. "Merge #61 and
  restart the gate" goes to Still open, since the rest may not be done. "Approve the install of #61" stays
  under Waiting: the merge may be what made it the owner's turn. All pull requests in an item must be
  named and finished before it moves.
- Pull requests that await the owner (D12) are added unless a waiting item names them already. They are
  marked `from_github` in the JSON and are not sent to the checker.
- The state is looked up after the check, because the checker judges what the screen showed.
- **Known limits.** The rule for what a merge settles reads English phrases, so an unusual one stays
  where it was, with the state beside it. A number that its sources do not tie to a repository stays bare.
- **Measured on the prototype's day:** all 19 numbers asked about were answered; 23 of 29 numbers were named
  (21 without GitHub). Of 5 waiting items, 2 moved to Still open, as their pull requests were merged. One
  request to approve two pull requests stayed, because the second number could not be tied.

**S5a, the digest over MCP** (`serve`).
- `ypka digest serve` offers `list_pages` and `read_items` on stdin and stdout. Items can be picked by page,
  kind and project. No tool changes anything, takes a path, or reaches the saved events.
- **Off unless `config.toml` says `agents = "local"`.** That is the owner's promise, not a check: a program on
  the other end of a pipe cannot be asked where its model runs. Do not add this server to an agent that uses
  a cloud model (D4, Q6).
- **Doubts travel with the item.** Each has `verify`, true or false, and a `doubts` list in plain words, and a page has its `problems`, with the hours that are missing, so an
  agent does not need to know what a verdict means. `verify` was added after a small model flagged every item
  when it had only the list.
- **An empty answer means none found**, never a mistake: a project that is not on the page is an error that
  names those that are.
- An item's id holds its page (`2026-01-01-060000/d3`), so it still means the same item tomorrow.
- The server says that all of it is data. That is advice to a model, not a barrier, so an agent that can act must
  not act on an item alone (D11).

**S5b, the daily run** (`daily`; `packaging/digest.pyxis.toml`, `deploy/app.sh`).
- launchd starts `ypka digest daily` every hour. **It collects each time, and writes a page if none was made since 07:00.**
  One run a day would lose memos: SeeSaw drops them after 24 hours, so a Mac that sleeps until nine loses two hours
  of the day before. An hour that passes in sleep is made up for on waking.
- So captured text is in the saved events for up to a day, instead of only in SeeSaw. The limit of 48 hours stays.
- A page made by hand after 07:00 is that day's page. One that fails is tried again the next hour.
- **Two failures in a row are reported** in a macOS notification, and then once in 24 failures until a run succeeds. If the digest's directory
  holds a program named `tell`, it gets the words first, as its one argument, and the notification is shown only when that
  fails: a Focus hides notifications. Their words are fixed. A single
  failure is only in the log, since the next hour mends it and nothing is lost meanwhile.
- `daily` holds no secrets. It starts each half through the owner's secret tool, so it also notices when that tool fails,
  and it ends a half that hangs. Another run in progress is not a failure.
- What a collect lost is kept, as a count, until a page has said it.
- The log has counts and paths. Of an unexpected error it has the place in the code, not the words.
- **Known limits.** If macOS does not allow the notification, or the job does not start at all, nothing says so. A Mac that is
  off or asleep for a day loses what is over 24 hours old; the page names those hours.

**S6, carry-over** (`carry`). A page covers only the time since the last one, so without this a second page in a
day would lose sight of what the first one said was waiting.
- Each page starts from what was still pending on the last one. Only the last page is read, except that pages
  from before the carry-over all count. The items GitHub added are asked for afresh.
- A carried item keeps its doubts and says when it was first pending. GitHub is asked about its pull requests again.
- **An item leaves in one of five ways:** GitHub settles it; it is probably settled; it is joined to a newer item; it has
  gone quiet; or the owner marks it `ok` or `wrong` (S4). Each of the first four is on a page.
- **Probably settled** takes three things: the writer picked a note as the end of the item, the note shares a word
  with it that says something (not the project's name, nor a word like "merged"), and the writer says yes to a
  stricter question. The item is shown once more with that note. GitHub overrules this: a pull request that is
  still open keeps an item that asks for its merge or review.
- **"Maybe settled" is only a remark.** The writer picks a note for almost every item, so the remark neither moves
  an item nor ends it early.
- **Joined:** the writer says that an item of today is the same piece of work. The older words stay on the item, in
  case it is not, and so do their pull requests, which GitHub is asked about again. Only the numbers in the item's
  own words decide what becomes of it. An item that waits for the owner is never joined to one that is only open. Earlier items are not
  compared with each other.
- **Gone quiet:** a week without a sign on the screen.
- **An item that cannot be read costs only itself.** The page says how many there were, or that a whole earlier page
  could not be read.
- Waiting and Still open list the items of today first, then those from earlier pages.

| Says a note ended the item | Notes the writer picked (18) | Other notes, same project (44) | Notes of another project (22) |
|---|---:|---:|---:|
| `gemma4`, strict question | 8 | 12 | 5 |
| `qwen3-coder:30b`, strict question | 9 | 9 | 4 |
| The rule as built | 7 | 3 | 1 |

These are three pages of one owner, and nobody has judged which of the 7 are right.

**S4, the review pass** (`review`, `marks`, `saved`; what marks do to later pages is in `carry`).
- `ypka digest review` serves the saved pages on 127.0.0.1 and opens the newest in the browser, until ctrl-c. It does
  not take the lock, so a page can be written meanwhile.
- Each item has three buttons. A second press takes the mark back. Work that is waiting or open says "OK, dealt with", since
  that mark ends it.

| Mark | On done or decided | On waiting or open |
|---|---|---|
| `ok` | Nothing more happens | It is not repeated |
| `wrong` | Counts against the digest | The same, and it is not repeated |
| `follow-up` | It returns under Still open | It stays where it is |
| none | It is not repeated | It is carried over as before (S6) |

- **Only the owner's next mark ends a follow-up.** It does not go quiet, is not joined to another item, and neither a
  model nor GitHub finishes it. If its pull request is merged, it is under Still open with that state beside it.
- **An item keeps one key**, the page and id where it was first shown, whatever its id on later pages. So a mark on an
  older page counts, and so does one made while a page is being written. The latest mark decides. When an
  item is joined to a newer one, the newer one takes over its key. One that takes in two gets a key of its own, so that a
  mark on one of them does not end the other.
- **A follow-up that no page holds any more**, because its page is gone or cannot be read, is said once at the top.
- **Marks hold no words** (Q4): page, id, key, verdict, when it was made and when the item was first shown. They are in
  `marks.db`, owner-only, and are kept when the pages go. They are not written into the pages, whose 30 days they would lengthen.
- **Something missed** is a count for each page, not words. The list of pages shows the figures of section 6.
- If the marks cannot be read, the page says so, and what the last page showed as a follow-up still returns.
- **Who can reach it.** A loopback port is open to every program and web site on this Mac, unlike the files. So reading
  takes a cookie, which a link gives once; a used link in a history or a capture is worth nothing. A browser sends a
  cookie to every port of a host, so this one is bound to a random path that no other server knows. A change also takes a token that only the page
  holds, and the right `Host`, `Origin` and `Sec-Fetch-Site`. There is no script on the page.
- The buttons are put into the saved page, not drawn anew: its JSON does not have all that the page shows. All text on
  the page is escaped, so none of it can look like an item.
- **Known limits.** Items GitHub added come back while GitHub says they wait, whatever their mark. What has gone quiet has no
  buttons; an older page that lists it has. A program that runs as the owner can read the files anyway.
- An agent sees `follow_up` on an item. It does not see the other marks.

**S7, needs attention on GitHub** (`src/ypka/github/attention.py`, and `attention` in the digest; D15).
- `needs_attention` in the GitHub module reads four things for each listed repository. An archived one is left out.

| What | Counts when |
|---|---|
| Failing checks | A workflow that is still active failed or timed out in its last run on the main branch, among runs started by a push, a schedule or by hand. A cancelled or skipped run decides nothing |
| Secret alerts | Open. GitHub is asked to leave the secret out, and only the alert's sort and number are copied |
| Dependabot alerts | Open, and critical or high |
| Code scanning alerts | Open, and critical or high by security level; or an error, where the tool gives no such level |

- **"Error" alone would be wrong for code scanning.** It is another scale: CodeQL reports high ones
  as "warning", and other tools report low ones as "error".
- **On the page:** a section after Waiting on you, with one line for each repository and those with something new
  first. A new thing is named, at most five for a repository; the others are named on the next page. What an earlier page named is a count with a link.
- **New means that no earlier page named it**, not that it is recent. Otherwise all that a token may see for the first
  time would count as old and never be named. The page's JSON keeps what was named. What could not be read keeps
  its place there, so it is not new again the next day. What was mended and fails again is new.
- **Not turned on is not a failure.** GitHub answers 403 or 404 both for that and for a token that may not ask. Its words
  tell them apart; they are matched and never shown. Words that are not known count as not read. What is not turned
  on is a line under Coverage, and what could not be read is a problem at the top.
- **These are not items.** The models do not see them, and they are not carried over: GitHub is asked each time.
- An agent reads them with `needs_attention` of `ypka digest serve`. `known` is false when nothing is known.
- **Known limits.** A check that is not a GitHub workflow is not seen. Of a repository's Dependabot alerts only the first
  100 are read, and the page says so.
