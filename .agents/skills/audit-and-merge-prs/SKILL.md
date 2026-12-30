---
name: audit-and-merge-prs
description: Sweep open agent-created pull requests, run CI verification and an adversarial audit in an isolated subagent per PR, and auto-merge safe PRs while escalating risky ones to human review.
disable-model-invocation: true
---

# Audit and Merge PRs

Process open pull requests created by the agent pipeline, gate each one through deterministic checks and an adversarial audit in a fresh subagent context window, and squash-merge only PRs that pass without critical blockers.

## Steps

1. **Query open candidate PRs.**
   List open pull requests targeting the fork's integration branch (`custom/karloathian`) that are not drafts and do not already carry an `audit-blocked` label:
   ```powershell
   $base = "custom/karloathian"
   gh pr list --repo karloathian/odysseus --state open --base $base --json number,title,headRefName,body,isDraft,labels
   ```
Filter to PRs linked to a ticket (e.g., Resolves #<number> in the body or task/<number>-* branch name) and exclude drafts or PRs labeled audit-blocked or do-not-merge.
If no eligible PRs exist, report that to the user and stop.


Process one PR at a time (oldest first):

a. Verify branch hygiene & local checks:
Check that the PR has no merge conflicts (`mergeable == MERGEABLE`):

```powershell
gh pr view <pr-number> --json mergeable,headRefName
```
If the PR has merge conflicts, post a brief comment noting the conflict, add the `audit-blocked` label to the PR, ensure the linked issue retains `ready-for-human`, and move to the next PR.

Run Odysseus checks locally against the PR branch in a temporary worktree (removing the worktree afterward) instead of relying on GitHub-hosted Actions minutes:

```powershell
git fetch origin <head-ref-name>
git worktree add .worktrees/audit-<pr-number> origin/<head-ref-name>
Push-Location .worktrees/audit-<pr-number>
python -m py_compile app.py routes/*.py src/*.py
$pyExit = $LASTEXITCODE
python -m pytest
$checkExit = if ($pyExit -ne 0) { $pyExit } else { $LASTEXITCODE }
Pop-Location
git worktree remove .worktrees/audit-<pr-number>
```
*(If the PR touches `static/js/`, also run `node --check static/js/<file>.js` on each changed JS file; if it touches photo-editor or iOS layout UI, run the relevant Playwright script from `package.json`, e.g., `npm run test:photo-editor` or `npm run test:ios-layout`. For focused iteration, `python tests/run_focus.py --area <area>` can be used, but run full verification before merge.)*
If `$checkExit -ne 0`, post a brief comment with the failing command/output, add the `audit-blocked` label to the PR, ensure the linked issue retains `ready-for-human`, and move to the next PR.

b. Dispatch an adversarial auditor subagent:
Launch an pr-auditor subagent in a fresh context window so diff inspection does not pollute the orchestrator context. Instruct the subagent to:

Fetch the linked issue (gh issue view <issue-number> --json title,body,labels) to read the original acceptance criteria.

Fetch the full PR diff (gh pr diff <pr-number>) and changed file list.

Call the Skill tool with pr-adversarial-auditor and audit the PR diff against the ticket intent, repo invariants, edge cases, and rollback safety.

Return a structured verdict ([SAFE TO MERGE], [BLOCKED - REVISIONS NEEDED], or [ESCALATE TO HUMAN]) along with concise findings.

c. Act on the audit verdict:

If [SAFE TO MERGE]:
Squash-merge the PR and delete the remote branch:

```Bash
gh pr merge <pr-number> --squash --delete-branch
```
Clean up labels on the linked issue (`gh issue edit <issue-number> --remove-label "ready-for-human"`) and verify it closed cleanly.

Prune stale local and remote-tracking branches (and any leftover worktree metadata), then sync the local default branch so subsequent PR conflict checks reflect the updated base branch:

```powershell
git checkout $base; git pull --prune
git branch -D <head-ref-name> 2>$null
git worktree prune
```

Recursively close parent tickets/epics if this was their last open sub-issue:
1. Check whether `<current-issue>` has a parent issue via the GitHub API:
   ```Bash
   gh api repos/:owner/:repo/issues/<current-issue>/parent
   ```
   If it returns 404 or no parent, stop.
2. Fetch the parent's sub-issues:
   ```Bash
   gh api repos/:owner/:repo/issues/<parent-number>/sub_issues --paginate
   ```
   If every sub-issue has `state == "closed"` (and any body task-list checkboxes `- [ ]` are none remaining), close the parent with a brief comment, clean up its `ready-for-human` label if present, and note it in the summary:
   ```powershell
   gh issue close <parent-number> --comment "All sub-issues are now closed (last merged via PR #<pr-number>)."
   gh issue edit <parent-number> --remove-label "ready-for-human" 2>$null
   ```
3. Repeat from step 1 with `<current-issue> = <parent-number>` to walk up to grandparent epics until there is no parent or a parent still has open sub-issues.

If [BLOCKED - REVISIONS NEEDED] or [ESCALATE TO HUMAN]:
Do not merge. Post the auditor's findings as a PR comment so the context is preserved:

```Bash
gh pr comment <pr-number> --body "<audit-report>"
gh pr edit <pr-number> --add-label "audit-blocked"
```
Ensure the linked issue keeps ready-for-human so the human developer reviews the blocker.

Repeat until all eligible open PRs have been evaluated.

Report summary:
Output a markdown table listing each PR number, linked issue, audit verdict, action taken (Merged or Blocked), and a one-line summary of the key finding or merge SHA.