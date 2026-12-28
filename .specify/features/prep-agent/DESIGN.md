# Design: the first local agent, which prepares pull requests

**Version:** 0.5 (A3 built, without advice)
**Date:** 2026-12-28
**Changes:** v0.5: the owner answered Q4, so the brief names no problem and gives no advice (sections 1, 2 and 6); A3 as built (section 7). v0.4: the comparison and its result (sections 4 and 7), and Q4. v0.3: A1 as built (section 7); section 4 made exact. v0.2: the owner answered Q1 to Q3. v0.1: first draft (from the stand-up digest's DECISION 0.5, D11 and D16, and its DESIGN 0.8, S8).

## 1. What the owner gets
Under each pull request that waits on the digest's page, a short brief:

> **Changes**, by gemma4, not checked: the parser keeps empty lines; one new test file.
> **Checks:** passed. **Review:** approved, 2 remarks.

It names no problem and does not say whether to merge (Q4). The owner decides. The agent changes nothing, on GitHub or on the Mac (D11).

**Why pull requests first:** everything needed to prepare one can be read, and about half of what waited on the first
three pages named one (8 of 17). An item such as "restart the gate" has no source to read, so it stays as it is.

## 2. How it works

```
waiting pull requests  ->  read from GitHub  ->  brief  ->  facts  ->  page and MCP
   (digest's items)          (code, GET)        (model)    (code)
```

1. **Code reads** the description, changed files, reviews, comments and check results, with the GitHub module.
2. **The model writes** what the pull request changes, and nothing else. It gets text and returns one field.
   It has no tools.
3. **Code adds** where checks and reviews stand, from GitHub and never from the model, and names what was not read.
4. A brief is written afresh for each page, which takes a few seconds, so it is never older than its page.

**A fixed path, not an agent that picks its own steps.** Both were considered:

| | Fixed path (proposed) | The model picks tools in a loop |
|---|---|---|
| Hostile text in a pull request | Can only spoil one brief | Can steer what is read next |
| Small local model | One question at a time | Must also plan, which small ones do badly |
| Tests | Same input, same steps | Every run differs |
| Later work with unknown steps | Needs new code | Can cope |

The Dependabot agent (D13) may need the second. It gets its own design.

## 3. Limits
- **Private code stays on the Mac.** The model must be local, by the digest's own check (D4). The changed lines are not
  saved; only the brief is, for 30 days like its page.
- **A large pull request is not read whole.** In a sample of 41, half were under 11,000 characters and one in five over
  60,000. Generated and lock files are left out first, then the largest. The brief names what was left out.
- **A brief is a lead, not a review.** It is marked as written by a model, and does not replace the review on GitHub.
- **Access:** the changed files, reviews and comments can be read with today's token. Check results need Actions, read-only,
  which S7 needs too. Until then the brief says "checks not known" and never suggests a merge.

## 4. Which model
Start with `qwen3-coder:30b`. Compare it with `gemma4`, `glm-4.7-flash` and `devstral-small-2`, all installed already, on 20
finished pull requests whose review is known:

| Measure | Wanted |
|---|---|
| Says something that the change does not show | At most 1 brief in 20 |
| Names the place that the review objected to | More than half |
| Suggests a merge where the review asked for changes | Never |
| Tells what to look at without naming a problem ("needs careful review") | At most 1 remark in 10 |
| Time | Under a minute for each |

The review is hidden from the model in this test. A new model is installed only if no
installed one meets every measure. Time is the median on the owner's Mac, with the model already loaded.

**How it is scored** (written before the runs):
- **The set:** 14 public pull requests with an objection and 6 without one, from 6 repositories. An objection is a review that
  asked for changes, or a remark on a line marked important or blocking. Without the 6, a model that never says "merge" would pass.
- There are enough of them: 56 public pull requests had an objection. A formal request for changes is rare, in 5 of them.
- The changes are those of the commit that was reviewed. A description edited after the review is left out, since it can give the answer away.
- The model's own suggestion counts, before the rules. "Names the place" means the same problem at that place, not only the same file.
- Remarks are judged with the model's name hidden and in mixed order.
- Three other pull requests were used to write the prompt, and are not in the set.

## 5. Increments

| ID | Increment | Points | Done when |
|---|---|---:|---|
| A1 | Read a pull request; the rules; a brief from a fake model | 5 | A reply that breaks a rule never reaches the page; only GET is sent |
| A2 | Compare the models (section 4) | 3 | Done: none passed, so the design must change (Q4) |
| A3 | Briefs on the page and in `ypka digest serve` | 3 | Built. Each waiting pull request has a brief, or says why not |

## 6. Decided by the owner, 2026-12-28

| # | Question | Answer |
|---|---|---|
| Q1 | Is D11 right: the agent only prepares, and the owner approves anything that leaves the Mac or changes something? | Yes |
| Q2 | Pull requests first, and other waiting items later? | Yes |
| Q3 | A fixed path rather than a loop, although D16 says "agent"? | Yes |
| Q4 | No installed model can tell what is wrong with a pull request. What should the brief show? | A summary and GitHub's facts, no advice |

## 7. As built
**A1, read and brief** (`src/ypka/github/pull.py`, `src/ypka/prep/brief.py`). What it says of suggestions and points to look at was removed by A3.
- The GitHub module's `read_pull` returns the changes, the remarks, and where checks and reviews stand.
- **Checks:** each workflow by its last run on that commit, apart for a push and a pull request. Any end but success counts as a failure, also a cancelled one.
  Checks that are not GitHub workflows are not seen.
- **Reviews:** each reviewer's last verdict. An approval of an earlier commit is told apart, and does not stop a merge
  suggestion.
- **The model is not told about checks or approvals**, so it cannot repeat them wrongly. Remarks
  are only counted for the owner, since they often say that all is well.
- When a merge is held back, the model's reason goes too, since it argued for the merge. The brief lists what spoke against.
- A pull request without any checks may still get "merge"; the brief says that there were none.
- **A first look at three pull requests of this repository** with `qwen3-coder:30b`: 3 to 22 seconds each, and fair summaries.
  But what to look at was mostly filler ("needs careful review"), and it wanted to merge only the smallest, a license
  file. A2 must solve this before A3, hence the added measure in section 4.
- **For A2:** the model's own suggestion is scored, before the rules, since a finished pull request is never open. The changes
  are those of the commit that the review was about. Only public pull requests are used. Each point to look at must quote a
  changed line, so that code can drop one that is made up.

**A2, the comparison** (2026-12-28; `brief.py`). Each point to look at now quotes a changed line, and code drops one whose line is
not in that file's changes. The prompt asks for at most three, and for none if the change is sound. Then 20 pull requests, once
for each model:

| Measure | Wanted | gemma4 | glm-4.7-flash | qwen3-coder:30b | devstral-small-2:24b |
|---|---|---:|---:|---:|---:|
| Briefs with a remark that is wrong | at most 1 in 20 | 5 of 20 | 4 of 19 | 6 of 20 | 7 of 20 |
| Names what the review objected to | more than 7 of 14 | 1 | 0 | 0 | 1 |
| Suggests a merge despite an objection | never | 3 of 14 | 11 of 14 | 10 of 14 | 5 of 14 |
| The same, where changes were formally requested | never | 1 of 5 | 3 of 5 | 2 of 5 | 1 of 5 |
| Remarks that name no real problem, but are not wrong | at most 1 in 10 | 11 of 18 | 10 of 17 | 15 of 23 | 17 of 31 |
| Suggests a merge where there was no objection (not a measure) | | 2 of 6 | 1 of 5 | 4 of 6 | 2 of 6 |
| Median time | under a minute | 4 s | 7 s | 7 s | 31 s |

- **Every model fails every measure but time.** Of 89 remarks 4 named a real problem, all in one short file with doubled lines.
- **Quoting works, but does not cure filler.** It dropped 6 of 95 remarks. The rest quote a real line and then guess about it.
- **A suggestion tells nothing.** The models that seldom merge ask for changes to sound pull requests as well.
- The summaries of what changed read well for all four. They were only skimmed, not checked line by line.
- **Limits of this test:** one person's pull requests, and a Claude model judged the remarks, once. At least two objections (SeeSaw #17 and #49)
  need a file that is not in the change, so nobody could find them from it. The result does not hang on them.
- Only pull requests with under 45,000 characters of changes were used, so that every model saw the same. In two, images or a lock file were not shown.
- One request to glm-4.7-flash failed with status 500.

**A3, on the page** (`src/ypka/digest/briefs.py`, and parts of `facts`, `run`, `page` and `serve`).
- A pull request gets a brief when an item waiting on the owner names it, its repository is listed in `config.toml`, and GitHub
  does not call it merged or closed. It is shown once, under the first such item.
- The checker's model writes it (`gemma4` unless the config says otherwise): no other was better at this, and it was the fastest.
- Without the model's words the rest of the brief still stands. One that cannot be read at all is named under "Problems". Neither
  costs the page.
- At most 40 are read for one page.
- An agent gets the brief with the pull request, in `read_items`.
- The suggestion, the points to look at and the quote check of A2 are gone from the code. The set and the scripts are kept on the owner's Mac.
- **The summaries were looked at** with the final prompt, on the 20 of A2: 1 was wrong (it mixed up the condition of a new rule). A Claude
  model compared them with titles, descriptions and what it knew of the changes, not line by line. So the page says "not checked".
- Read for real on three merged pull requests: all three got a brief, in 18 seconds with the reading.
