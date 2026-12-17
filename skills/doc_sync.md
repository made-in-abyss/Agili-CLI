description: Keep READMEs, CLI help text, and docstrings accurate against the real code.
---
1. Inspect entrypoints, settings, and CLI commands via `py_inspect` (`outline`) and `read_file` before editing docs.
2. Read the target documentation (`README.md`, docstrings, or help tables) and compare every flag, command, path, and default against code.
3. Update only outdated or inaccurate sections with `edit_file`; preserve existing style and keep examples runnable.
4. Verify any documented commands or snippets work as written.
