Your Personal Knowledge Assistant (ypka)
pronunciation "Yippee-ki-yay"

## Modules

**digest** (in build): a daily page of what is waiting on you, what was done, decided and is still open.
See [the design](.specify/features/standup-digest/DESIGN.md).

```
uv sync --group dev
uv run pytest
fnox exec -- uv run ypka digest           # collect, then write the page (needs SeeSaw's consumer password)
uv run ypka digest review                 # mark the items in the browser, until ctrl-c
uv run ypka digest status                 # counts only
```

Once per clone, run `python3 scripts/push_checks.py install`. It stops a push that would publish private files,
or code in the pace module that reads more than its spec allows.

To have it run by itself on a Mac, with a page at 07:00 or when the Mac next wakes: `deploy/app.sh digest install <commit>`,
which needs pyxis and a signing identity. It starts every hour, since SeeSaw keeps its
memos for 24 hours only, and tells you when two runs in a row fail. A Focus hides that
notification, so you may put a program of your own named `tell` in `~/Library/Application Support/ypka/digest/`: it gets
the text as its argument, and an exit code other than 0 brings the notification back. The log is `~/Library/Logs/ypka-digest.log`.

`collect` and `page` run each half alone. The page needs [Ollama](https://ollama.com) with two local models,
and `~/Library/Application Support/ypka/digest/config.toml`:

```toml
projects = ["my-project", "another"]
# writer = "qwen3-coder:30b"
# checker = "gemma4:latest"

# Optional: ask GitHub for names and states, for open pull requests that await you, and for failing
# checks and serious alerts
# repositories = ["my-org/my-project"]
# ignore_authors = ["dependabot[bot]"]

# Optional: let an agent read the pages. Only for an agent whose model runs on this computer
# agents = "local"
```

Under each pull request that waits on you, the page says what it changes (in a local model's words, not checked)
and where its checks and reviews stand.

An agent then starts `ypka digest serve`, an MCP server on stdin and stdout that can only read.

**email** (planned): learns from the state of your mailbox which messages need you. It only reads.
See [the decision](.specify/features/email-triage/DECISION.md).

**pace** (first trial): reminds you to take a break when you have worked for 50 minutes, and again at 90. It knows only
how long ago the keyboard or mouse was used and whether the screen is locked. Nothing leaves your Mac.
See [the specification](.specify/features/pace/SPEC.md). It can't see your calendar yet, so it may nudge you in a meeting.

```
uv run python -m ypka.pace run                  # look once a minute, until ctrl-c
uv run python -m ypka.pace status               # also: why, pause --minutes 30, off, resume
uv run python -m ypka.pace forget               # delete all it has saved, but the settings
```

It shows its nudges through [NudgeHound](https://github.com/stand-sure-org/nudgehound) if you have it, otherwise as
macOS notifications. If NudgeHound is installed but not running, no nudge comes.
To have it run by itself: `deploy/app.sh pace install <commit>`, which needs pyxis and a signing identity, as for the digest.

**github**: says what GitHub knows about pull requests and issues, and what needs attention there, over
MCP (`python -m ypka.github`). It only reads. Give it a
[fine-grained token](https://github.com/settings/personal-access-tokens) of its own as `YPKA_GITHUB_TOKEN`, with
read-only access to Pull requests and Issues, and for what needs attention also to Actions, Dependabot alerts,
Code scanning alerts and Secret scanning alerts. Nothing more. Without the last four, the page says what it
could not read. Such a token covers one owner; for another owner, add `YPKA_GITHUB_TOKEN_<OWNER>` (capitals, `-` written as `_`).

## License

[Apache 2.0](LICENSE). The license covers the code, not the name or logo: see [TRADEMARK.md](TRADEMARK.md).
