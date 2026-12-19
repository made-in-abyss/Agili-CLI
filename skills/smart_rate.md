description: Optimize tool chains to minimize API requests per minute (RPM).
---
Every LLM round-trip costs 1 API request; multiple parallel tool calls in ONE response still cost only 1 request.

1. **Fan out in parallel:** Emit all independent read-only calls (`read_file`, `search_text`, `py_inspect`, `fs_ops` list/info, `skill` load, `mcp` tools/schema/resources) in the same turn instead of 1 per turn.
2. **Batch mutations:** Combine multiple edits in one `edit_file(edits=[...])` call and chain dependent shell checks with `&&` in a single `run_cmd` call.
3. **Locate before reading:** Use `search_text` or `py_inspect(outline)` before reading full large files to avoid extra slice turns and early compaction calls.
4. **Never repeat work:** Do not re-read unchanged files, re-run identical searches, or poll in a loop. Reuse results already in context and store durable facts in `scratchpad`.
5. **Finish cleanly:** Once you have enough evidence to act or answer, do it in the next turn — skip redundant "double-check" round-trips unless an edit was made.
6. **Guard swarm usage:** Do not call `spawn_agent` for small tasks; extra agents multiply RPM.
