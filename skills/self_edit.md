description: Safely edit the agent's own source files without breaking runtime.
---
1. Map the target file first with `py_inspect` (`outline`) and call `load_pack("git")` then `git_ops` (`status`) before editing.
2. Read only the slice you are modifying via `read_file`.
3. Prefer one batched `edit_file` (`edits` list) over multiple sequential edits.
4. Check any `[SYNTAX ERROR]` line in the edit response, then verify with `py_inspect` (`check`) and a quick `run_cmd` import/smoke test.
5. If a self-edit breaks behavior, inspect `git_ops` (`diff`) or revert via `git_ops` (`restore`) instead of layering blind patches.