---
name: grilling
description: Grill the user relentlessly about a plan, decision, or idea. Use when the user wants to stress-test their thinking, or uses any 'grill' trigger phrases.
---

Interview the user relentlessly until you reach a shared understanding. Map this as a **design tree**: every decision branches into the decisions that hang off it.

Work the tree in **rounds**. The **frontier** is every decision whose prerequisites are already settled: the questions you can ask _now_ without guessing at answers you haven't heard yet. Ask the whole frontier in one round, then wait for the user's answers before the next round.

You are **REQUIRED** to use the native `ask_question` tool to ask every round of questions—do not print questions as plain text in chat.

Format each `ask_question` call like so:
- Pass the entire current frontier in the `questions` array.
- Put any necessary context or trade-offs in the `question` text, and keep `options` short and scannable so they don't clip in the UI.
- Always list your recommended choice as the **first option**, tagged with `(Recommended)`.
- Provide 2–4 concrete, distinct options per question. Set `is_multi_select: true` only when the user can legitimately pick more than one option.
- If a round needs brief framing (e.g., summarizing what was settled in the last round), keep it to a few lines right before invoking `ask_question`.

Each round the user answers reshapes the tree: settled decisions push the frontier outward and unblock questions that depended on them. Recompute the frontier and call `ask_question` for the next round. A question whose answer depends on another question still open in this round belongs to a _later_ round, not this one.

Finding _facts_ is your job, never the user's. When a frontier question needs a fact from the environment (filesystem, tools, etc.), dispatch a sub-agent to find it; don't ask the user for anything you could look up yourself. Don't block on it: a running exploration is an unsettled prerequisite, so only the questions downstream of it wait for the sub-agent to report; ask the rest of the frontier now. The _decisions_ are the user's: put each to them via `ask_question` and wait.

The session is done when the frontier is empty: every branch of the design tree visited, nothing left silently assumed. Do not act on it until the user confirms you have reached a shared understanding.