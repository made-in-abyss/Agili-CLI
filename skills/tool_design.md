description: Add or extend tools in tool.py without bloating active schemas.
---
1. Inspect `tool.py` via `py_inspect` (`outline`) before writing anything new.
2. Prefer adding an `action` to an existing grouped tool or placing niche tools in a non-core `pack` over adding a narrow core schema.
3. Register via `@tool` with a one-line description, return compact error strings, validate inputs, and clip large outputs.
4. Run `py_inspect` (`check`) and a `dispatch()` smoke test via `run_cmd` (confirm schema JSON stays lean) before finishing.