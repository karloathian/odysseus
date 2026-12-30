---
name: fix-audit-blocked-prs
description: Fix open audit-blocked pull requests one at a time using an isolated subagent per PR.
disable-model-invocation: true
---

# Fix Audit-Blocked PRs

Process open pull requests labeled `audit-blocked` sequentially (oldest first), using one fresh subagent per PR.

## Steps

1. **List candidate PRs.**
   ```powershell
   gh pr list --state open --label "audit-blocked" --json number,title,headRefName,baseRefName,body,isDraft
   ```
   Ignore drafts. Stop and report if none remain.

2. **Fix one PR per fresh subagent.**
   Pass only PR metadata (`number`, `headRefName`, `baseRefName`, `body`) to a fresh subagent with these instructions:
   - Read the linked issue (if referenced, e.g., `Resolves #<n>`) and the latest `audit-blocked` comment (`gh pr view <number> --comments`) until the blocker and acceptance criteria are clear.
   - If the verdict is `[ESCALATE TO HUMAN]` or ambiguous requirements block a clean fix, post a concise comment explaining what human input is needed (`@' ... '@ | gh pr comment <number> --body-file -`), keep `audit-blocked`, and return `SKIPPED_ESCALATION: <reason>`.
   - If the blocker is a merge conflict against `<baseRefName>`, check out `<headRefName>` in an isolated temporary worktree, fetch `origin/<baseRefName>`, and rebase onto `origin/<baseRefName>`. Resolve straightforward conflicts preserving both sides' intent; if a semantic conflict requires product or architectural judgment, abort the rebase, post a concise conflict summary via `--body-file -`, keep `audit-blocked`, and return `SKIPPED_ESCALATION: <reason>`. After a clean rebase, run the relevant Odysseus checks (`python -m py_compile app.py routes/*.py src/*.py`, `python -m pytest`, and `node --check` / Playwright scripts if JS or UI files changed), push with `git push --force-with-lease origin <headRefName>`, remove `audit-blocked`, post a brief summary via `--body-file -`, and return `FIXED: rebased onto <baseRefName> and verified`.
   - Otherwise, check out `<headRefName>` in an isolated temporary worktree (removing the worktree afterward), apply a minimal targeted fix, and run focused checks during iteration (e.g., `python tests/run_focus.py --area <area>`), followed by full verification (`python -m py_compile app.py routes/*.py src/*.py`, `python -m pytest`, and `node --check` / Playwright scripts if applicable) before push.
   - Commit and push to `<headRefName>`, remove `audit-blocked` (`gh pr edit <number> --remove-label "audit-blocked"`), post a brief fix summary via `--body-file -`, and return `FIXED: <1-sentence summary>` (or `STILL_BLOCKED: <reason>` if verification still fails).

3. **Report summary.**
   Output a markdown table with columns: `PR`, `Issue`, `Status`, and `Summary`.