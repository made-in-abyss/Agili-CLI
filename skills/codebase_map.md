description: Map an unfamiliar folder or repo quickly with minimal context usage.
---
1. List top-level entries with `fs_ops` (`list`), then locate entrypoints and config keys via `search_text` (use `ext` filter when possible).
2. Run `py_inspect` (`outline` and `imports`) on key `.py` files before reading full source with `read_file`.
3. Save architecture notes (entrypoints, config paths, invariants) in `scratchpad` so they survive compaction.
4. Summarize with file paths and line ranges; never paste entire files back into chat.