# Decision: pace, a module that knows when to nudge

**Version:** 0.4 (the calendar, by way of a file)
**Date:** 2026-12-30
**Changes:** v0.4: D19. v0.3: Q1 to Q3 answered, as D16 to D18; D11 follows D17. v0.2: D13 to D15, D8 and D9 made exact, Q1 changed to one in two, Q3 added (`reviews/delphi-2026-12-30.md`). v0.1: first version, from the owner's brief of 2026-12-30.

## Use case
Someone who works at a Mac forgets to take breaks, to eat, and to stop. Pace notices from how the Mac is used and
says so at a good moment. It decides *when*; something else, such as [NudgeHound](https://github.com/stand-sure-org/nudgehound),
shows the nudge.

Two hypotheses, either of which may be false:

- **H1, timing.** Nudges timed by active use lead to more breaks than no nudge at the same kind of moment.
- **H2, learning.** ypka's learner (`ypka.learn`) picks better moments than the fixed rules. This is also the reuse
  test that email's E7 is still waiting for.

## Decisions

| ID | Decision | Status |
|---|---|---|
| D1 | A module on time management, nudges and self-care, built by a four-agent group. | Owner, 2026-12-30 |
| D2 | **For the owner first, installable by others.** ypka is open source, and a public launch may follow once there are enough modules. | Owner, 2026-12-30 |
| D3 | **It may read how long ago the keyboard or mouse was last used, and when the calendar is busy.** Both stay on this Mac. | Owner, 2026-12-30 |
| D4 | **Never which keys, which apps, or what a meeting is about.** Only seconds since the last input, and busy or free. | Agents, proposed |
| D5 | **Breaks first.** A week of use, then the day's total, then meals. Pomodoro, a morning plan, a weekly review and chores come later, if wanted. | Agents, proposed |
| D6 | **Rules before learning.** The first version has no model. Learning is tried only on outcomes it recorded. | Agents, proposed |
| D7 | **Success is a break, not a click.** Closing a nudge says nothing about whether the person got up. | Agents, proposed |
| D8 | **It stands alone.** No other service is needed, SeeSaw included. A macOS notification is the default; NudgeHound is used when present. | Agents, proposed |
| D9 | **No personal figures in this public repository:** no hours, breaks, meals or counts of a real person, as in the email module's decisions. What may be published is listed in SPEC, under "What may be published". | Agents, proposed |
| D10 | **Habits, not health.** It makes no medical claim and gives no medical advice. | Agents, proposed |
| D11 | **Two reminders for one thing are a bug.** An older job of the owner's stops when its replacement starts, and only with the owner's yes. | Agents, proposed |
| D12 | **No nudge about email** while email's live test runs: it would change what the test measures. | Agents, proposed |
| D13 | **Score by what was decided, not by what was seen.** NudgeHound does not say through its folder whether a nudge appeared. Comparing "chose to nudge" with "chose to hold back" is fair without knowing. | Agents, proposed |
| D14 | **Keep little, and not for long.** Even without content, a log of breaks shows when someone works, sleeps and is away. | Agents, proposed |
| D15 | **One dog per nudge.** NudgeHound's habit of coming back is turned off for pace's nudges. | Agents, proposed |
| D16 | **One nudge in two may be held back at random** while H1 is tested, for up to 12 weeks. | Owner, 2026-12-30 (Q1) |
| D17 | **Pace may replace any of the older reminders.** None is protected and none has to go; D11 says when. | Owner, 2026-12-30 (Q2) |
| D18 | **It may read, as a yes or no, whether something keeps the display awake.** Never by which app. A tool that keeps a Mac awake can make this "yes" all day, so it never decides anything alone, and it is dropped if P1 finds that it tells us nothing. | Owner, 2026-12-30 (Q3); the limits are the agents' |
| D19 | **Pace gets no calendar permission.** A small script on a schedule reads the calendar by a way that already works, and writes busy times to a file; pace reads the file. | Owner's proposal, 2026-12-30; the file's contents and limits are the agents' |

"Proposed" means open to the group now and to the owner's veto always.

## Evidence (2026-12-30)
1. macOS gives the seconds since the last input, by kind of input, without a permission prompt in the shell it was
   tried from. With nobody at the Mac all of them climbed together. Not tried: from launchd, with the screen
   locked, or while an agent drives the mouse, which may look like a person.
2. NudgeHound accepts a nudge by a file in a folder. It knows whether a nudge was clicked or timed out, but its
   documented interface does not tell the caller.

## Alternatives
- **A fixed timer (Pomodoro) as the default.** Rejected: it interrupts good work and ignores breaks already taken.
- **Put the rules in NudgeHound.** Rejected: it is a messenger on purpose, and its rules could not use ypka's learner.
- **Let a language model decide each time.** Rejected: slow, costly, and nobody could say why it nudged.

## Questions for the owner
All three were answered on 2026-12-30: D16, D17 and D18. The owner said yes to installing it for one week (P5) on the same day.

| ID | Question | Until it was answered |
|---|---|---|
| Q1 | May pace hold back some nudges at random, one in two, so that H1 can be tested? It would take up to 12 weeks | None is held back, and H1 is not tested |
| Q2 | Which older reminders should stop when pace replaces them? | They keep running and pace does not cover their subject |
| Q3 | May pace also read a yes or no from macOS for "something keeps the display awake"? It may tell a video or a call from an empty chair. The name of the app is not read. | It is not read or tried |
