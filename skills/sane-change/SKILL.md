---
name: sane-change
description: Use when a change could affect existing users, stored data, shared code or automation. Trace the effects and prove the result.
---

# Change a shared workflow safely

## Before editing

1. State the outcome in one sentence. Pick a check that will fail if the change is missing.
2. Read the current diff and the closest project instructions. Follow the real entry point into its implementation. Look for callers in scripts, tests, docs and scheduled jobs.
3. For each affected user or caller, record the current behavior, what must stay true, the smallest proof and how to undo the change. Check defaults, permissions, state, side effects and failure behavior. Mark unknowns.
4. Try a minimal reproduction in an isolated project. Use synthetic data for secrets, money or messages. Never reuse a real delivery request as a test.

## Make and prove the change

- Change one cause at a time. Preserve other edits and existing checks.
- Exercise the real entry point with a fresh project, an existing project and a failure. Repeat it to catch accidental overwrites or duplicate work.
- For a speed claim, compare the same input, environment and output. Count failed attempts separately. Separate elapsed time and CPU from model fees.
- Save the smallest useful proof. Summarize what passed, what remains uncertain and how to recover. For interrupted work, record the last verified step before resuming.

For example, when changing an installer, check what a new user gets, whether a second run changes anything and whether a custom settings file survives. A zero exit status alone cannot prove those outcomes.
