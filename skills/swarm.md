description: Rate complexity first and delegate 1 independent task via spawn_agent.
---
Before starting multi-part work, quickly rate complexity and independence:
- **Simple / single focus** (<= 5 tool calls, shared file edits, or tightly coupled steps): keep it inline. Do NOT spawn.
- **Split-worthy** (2 distinct goals, large noisy scan/audit that would bloat parent context, or independent research + implementation): delegate **1 focused task** to `spawn_agent`.

Rules (hard limit: 1 active sub-agent + 1 parent = 2 LLMs max):
1. One agent per independent task. Never ask a sub-agent to edit the same file you are modifying.
2. Write a **self-contained** brief: the minion cannot see parent history. Include exact file paths, goal, constraints, and expected output format (concise summary/evidence only).
3. Pick `model` intentionally when useful (e.g. `nvidia/nemotron-3.5-lightning-30b-a3b` for fast scanning/tests; omit to inherit the active model). Keep `max_steps` tight (`8-12`).
4. Sub-agents return **only their final message** — integrate it, verify critical claims before trusting them, and keep the user response concise.
5. Watch RPM: only spawn when it saves context or cleanly separates flow; if rate-limited (`429`), finish inline instead.
