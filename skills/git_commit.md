description: Inspect git changes safely, verify tests, and author clean commits.
---
1. Call `load_pack("git")`, then run `git_ops` (`status` and `diff`) to review every modified and untracked file.
2. Check for secrets, `.env` leaks, debug prints, or unintended files before staging.
3. Run the repo's syntax/test checks via `run_cmd` so only verified changes are committed.
4. Stage specific files and commit via `run_cmd` using a concise imperative message (e.g. `feat: ...`, `fix: ...`). Never force-push or amend without explicit user approval.
