# E7 feasibility check: GitHub pull-request history, 2026-12-29

Before writing any code or running any model for E7 (H1 / NFR-004), we checked whether actions in the owner's configured GitHub repositories could be attributed to the owner rather than to coding agents acting under the owner's login (DESIGN section 7). Per D14 / NFR-010, repository names and counts stay off this public repository.

## Finding
- **Merges cannot be attributed to the owner.** Merges performed by agents through the GitHub CLI appear under the owner's login, with the same merge-commit shape as a browser merge, and most merged pull requests were agent-authored with no prior owner review or comment.
- **Comments cannot be attributed to the owner.** Standalone owner line comments were absent; owner line comments were replies on bot review threads (mixed with agent replies), and plain pull-request issue comments were concentrated in a single month and mixed with agent-posted summaries.
- **Approvals are confounded and temporally collapsed.** Owner approvals occurred only on bot-authored pull requests (GitHub forbids self-approval), carried mostly empty bodies (indistinguishable from CLI approvals and confounded with per-repository rulesets requiring an approval on bot pull requests), and almost all of both pull-request volume and approvals fell in a single month. A 30/70 time-span split leaves no approvals in the first 30%, and restricting to that single month leaves too few calendar weeks for a meaningful whole-week cluster bootstrap interval (NFR-001).

## Decision: stop on GitHub history (D16)
- **No model was run** on GitHub pull-request history.
- **H1 (NFR-004) status:** **not tested** — neither shown nor refuted.
- **Fallback:** E7 moves to the stand-up digest's S4 review marks (`ok`, `wrong`, `follow-up`), which are assumed to be written only by the owner through the loopback review UI so long as no agent uses the review page (avoiding the GitHub agent-login confound). Its question, label, settlement window, arrival-time features, baseline key, minimums, arithmetic check, and stop rule are fixed in `SPEC.md` (v0.5, NFR-015 to NFR-018) before any mark exists. No adapter is built until marks exist.
