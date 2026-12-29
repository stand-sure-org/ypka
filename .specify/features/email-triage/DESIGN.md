# Design: email triage and the shared learner

**Version:** 0.4
**Date:** 2026-12-29
**Changes:** v0.4: the repeat of the openings (section 5). v0.3: which addresses in a title are an account's (section 5), after the session of 2026-12-29 showed the first rule wrong. v0.2: where SeeSaw allows this reading, and how the test session works (section 5; from SPEC 0.4). v0.1: first version, from DECISION 0.1 and SPEC 0.1.

## 1. Parts

```
Mail.app's index (read-only) -> ypka.email.index  -> ypka.email.labels ----+
                                        |                                  v
                                        +-> ypka.email.features -> ypka.learn -> scores
SeeSaw exposure (later, section 5) ---------------------^
```

| Package | Does | Knows about email? |
|---|---|---|
| `ypka.email` | Reads the index, derives labels, builds features | Yes |
| `ypka.learn` | Learner, baselines, event-time evaluator, attributions | No |

Modules talk to each other over read-only MCP, as `github` and `digest` do (D2). The learner is
imported, not called over MCP: it has no data or state of its own to protect, and each module keeps its own model file.

## 2. The learner's interface

```python
Groups = Mapping[str, Sequence[str]]  # {"sender": ["..."], "subject": ["...", "..."]}


class Learner(Protocol):
    def predict(self, entity: str, groups: Groups, at: float) -> Prediction: ...
    def update(
        self, entity: str, groups: Groups, outcome: str, at: float, *, exposure: float | None = None
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class Prediction:
    probabilities: Mapping[str, float]  # one per action
    margin: float  # log-odds, best against second
    evidence: float  # decayed count behind the best action
    contributions: Mapping[str, float]  # per feature group, sums to margin with the prior's
```

`actions` is given when the learner is made (`NaiveBayes(actions=("replied", "unanswered"), ...)`). The evaluator takes a stream of
`(entity, groups, arrived, outcome, known_at)` and holds each label in a queue until `known_at` (FR-017).

**Repairs to the draft's math.** Its denominator summed over the wrong class index. It shared one
vocabulary size between a yes/no header and thousands of subject words, so words drowned the sender.
Scores grew with the number of words, so a fixed margin meant different things for different
messages. Decay shrank the counts while smoothing stayed the same, so rare classes faded to uniform.
Extra weight on corrections would have raised the prior of whatever the model gets wrong most.

**Contributions.** For Naive Bayes they are the exact terms of the log-odds. They equal Shapley values
only if the groups are independent, which sender and subject are not. The later attribution step computes exact
Shapley values over groups (6 groups are 64 subsets) and reports how far the two differ.

## 3. The index
- Opened with SQLite's `mode=ro`. Not `immutable`: Mail.app writes while we read. A read-only
  reader may still update SQLite's shared-memory file; it never changes mail.
- Only Gmail's layout is known: all mail in one mailbox, with `labels` for inbox and sent. An account that
  does not look like this is refused, not guessed at.
- `flags` mixes facts from arrival with later ones. Only named arrival bits are read (FR-011).
- `list_id_hash` is never null; zero means "no list".
- `message_references` lists the whole thread before a message, and `is_originator` marks its first message, not the
  one answered.
- Attachments are far more common on mail that was read. Opening may be what records them, so they are not a feature.
- `date_last_viewed` is rarely set, so it says nothing about exposure.

## 4. Labels over time (later step)
A snapshot stores, for each message of the last 60 days, a keyed id and its state; a change becomes a transition
with the time it was seen. Who acted (the owner, a filter, a script, a phone) is not recorded by Mail.app. SeeSaw exposure and the bulk tag
narrow it down; the rest is reported as unknown. A background job may need its own Full Disk Access; that is tested before asking the owner to install anything.

## 5. Exposure from SeeSaw (later step)
Never through the durable `ypka` (D11). The digest's own store does not do either: it is filled only when a digest runs and emptied after the page. It comes from Schaumbett's local service, called by local
code as `seesaw-consumer`: `recent` and `get` were tried on 2026-12-29 and answer in well under a second, with no change to SeeSaw.
A request returns at most 50 items and its times are whole seconds, so page with `until`, one second of overlap, and drop repeats. Page text is short, so messages are matched on title and time.
There is no useful exposure history yet, only what comes from now on.
Times come from the payload's `ts_ms`; the memo's is up to 5 seconds later. Mail.app and Proton's app give almost no exposure (D12), so a missing value means "not known", never "not seen".

**Whose title it is.** Gmail's title has the address of the login. The index names accounts by an id only, so an account answers to every address with at least 1% of its sent mail (the share of FR-028).
The first rule took only the most used one, which need not be the login. An address that two accounts have goes to the one that sends most of its mail from it, or else to neither.
**Known limit:** if an account often sends as the login of a mailbox that is not read, that mailbox's titles pass for its own, and a message with the same subject is matched wrongly.

**Allowed by SeeSaw as it is.** Its `contracts/README.md` ("Schaumbett's service") lets `seesaw-consumer` ask `schaumbett.v1.>`, and names `recent` and `get`. Its
capture-gate DESIGN 9.2, which FR-040 there refers to for permissions, says the same, and so do Schaumbett's FR-064 and FR-065. No new permission, route or restart is needed.

**The test session** (`ypka.email.session`, PLAN E5). A voice paces the owner: a prompt in a terminal would put the message before on screen again, which counts as a wrong match.
- `openings`: 20 messages, back to the list after each. `score` compares them with SeeSaw's events (NFR-009) against all mail that account received, not only the test messages. It also says how many of them the index then showed as read, and how late (NFR-011).
- `repeat`: the same 20 messages in another fixed order, with a log and a score (`score-repeat`) of its own, so that a fix made from the first openings is judged on new ones. It refuses to start unless all 20 are unread: only then can the index show that another message was opened than the one named.
- `key` and `key-repeat`: what the owner really opened, by the index alone, to be read before any score. A window's key changes only if its named message was never shown as read, up to the end of the watch, and exactly one other of the 20 was first shown as read before its own word, while this was the latest such window. In every other case the key stays as named.
  The score with this key decides (NFR-009); the score as named is reported beside it.
- `actions`: one message per action. In both kinds the index is read every 3 seconds, and for 15 minutes after the owner is done, since a change made elsewhere reaches Mail.app later.
- The test mail goes from one listed account to the other, and the session reads only the one that received it. The recorder reads both, so there it is the owner's own (FR-004). A look between the arrival of the two copies can still take it for received mail, so mail that arrived while the test mail was sent is left out when live labels are counted.
- A title is shown only as its shape, `<S> - <A> - Gmail`, so that a wrong assumption about a client's titles can be found without a second session.
- hermod and huginn keep no log of what they did, so after the fact a tool's action cannot be told from the owner's.

## 6. The causal graph: an assumption, not a finding

```
sender, type of message ---> importance ---> attention ---> action
time of day, workload --------------------------^  ^          ^
client, device -------------------------------------+----------+
```

Importance is never observed. Workload and device change both attention and action, so a link seen between them in history
is not proof of a cause. The one link this project could test is suggestion -> action, by showing or
withholding at random, after the bar is met and with the owner's agreement.

## 7. Risks

| Risk | Answer |
|---|---|
| Behavior changes over time, so success on history may not carry over | Results are reported per year, and live labels are counted before anything is promised |
| Mail.app changes its index | FR-003 stops it; Gmail's API is the fallback |
| In the second module, agents act on GitHub under the owner's own login | Its first step counts how many actions can be put down to the owner. If too few, pick another module |
| Four agents agree too easily | Each pull request is reviewed by the other model family |
