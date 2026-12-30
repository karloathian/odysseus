---
name: run-factory
description: Run the automated issue-to-merge factory loop (drain ready tickets, audit and merge PRs, fix blocked PRs up to 3 tries, and surface retro candidates for capped PRs).
disable-model-invocation: true
---

# Run Factory

Orchestrate the full queue of independent `ready-for-agent` issues through implementation, adversarial audit, automated fixes, and squash-merge until only escalated PRs remain.

*Branch check:* For a multi-ticket feature with blocking edges (from `/to-spec` → `/to-tickets`), use `/implement-spec` instead so dependent work lands on one integration branch.

Each phase reuses its existing skill as disclosed reference — read the linked `SKILL.md` for that phase (or pass its path to the phase's subagent) rather than improvising its steps.

## Loop State

Maintain a lightweight in-memory map of `pr_number -> fix_attempts` (default `0`). Treat a PR as **terminal/escalated** once any of these holds:
- Its latest audit verdict is `[ESCALATE TO HUMAN]`.
- `fix-audit-blocked-prs` returned `SKIPPED_ESCALATION` (ambiguous requirements or semantic merge conflict).
- `fix_attempts >= 3` and the PR is still `audit-blocked`.

## Steps

1. **Drain ready tickets.**
   Read and execute `.agents/skills/drain-ready-tickets/SKILL.md` in full.
   *Completion criterion:* Every unblocked, unassigned `ready-for-agent` issue has been processed into a PR (or reported as failed with its preserved worktree path).

2. **Audit and merge eligible PRs.**
   Read and execute `.agents/skills/audit-and-merge-prs/SKILL.md` in full, skipping any PR already marked terminal/escalated.
   *Completion criterion:* Every open eligible non-draft PR without `audit-blocked` has been either squash-merged or labeled `audit-blocked` with findings posted.

3. **Check termination.**
   List open `audit-blocked` PRs targeting the default branch. Exclude PRs marked terminal/escalated.
   - If none remain, proceed to step 5.
   - Otherwise, continue to step 4.

4. **Fix blocked PRs (max 3 tries per PR).**
   For each non-escalated `audit-blocked` PR:
   - If `fix_attempts >= 3`, mark it terminal/escalated, keep `audit-blocked`, and post a concise comment summarizing the 3 blocking findings (`@' ... '@ | gh pr comment <number> --body-file -`) so a human can step in.
   - Otherwise, increment `fix_attempts` for that PR and read/execute `.agents/skills/fix-audit-blocked-prs/SKILL.md` for the eligible PRs.
     - On `SKIPPED_ESCALATION`, mark the PR terminal/escalated.
     - On `STILL_BLOCKED`, leave `audit-blocked` in place; if `fix_attempts >= 3`, mark it terminal/escalated and post the 3-attempt summary comment.
   - Return to step 2 if at least one PR returned `FIXED`; otherwise proceed to step 5.
   *Completion criterion:* Every non-escalated `audit-blocked` PR has either returned `FIXED` (and re-entered step 2) or reached a terminal/escalated state.

5. **Run read-only retro on capped or repeatedly blocked PRs.**
   If any PR hit the 3-try cap (or required 2+ fix attempts), read `.agents/skills/retro/SKILL.md` and perform a **read-only** pass over those PRs' audit and fix comments. Present prioritized improvement candidates (automated checks, coding standards, navigation pointers, or steering docs) for the user to approve before editing any environment files.

6. **Report final summary.**
   Output a markdown table grouped by final outcome:
   - **Merged** (`PR`, `Issue`, `Merge SHA`, `Fix Attempts`)
   - **Escalated — Human Decision / Semantic Conflict** (`PR`, `Issue`, `Reason`)
   - **Escalated — Retry Cap (3/3)** (`PR`, `Issue`, `Last Blocker`)
   - **Failed During Drain** (`Issue`, `Preserved Worktree Path`, `Error`)
