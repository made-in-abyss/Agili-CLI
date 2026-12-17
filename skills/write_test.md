description: Write small, isolated regression tests for bugs or new features.
---
1. Check existing test files via `fs_ops` (`list`) or `search_text` before creating a new one.
2. Test four cases minimum: happy path, empty/boundary input, invalid args, and error path.
3. Use a temporary directory for filesystem tests so real project files are never touched; avoid live network calls unless asked.
4. Execute tests via `run_cmd` and fix failures before reporting completion.