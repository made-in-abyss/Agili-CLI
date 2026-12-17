description: Find and fix real bottlenecks using quick measurements (80/20).
---
1. Measure current runtime or memory via a quick timing command in `run_cmd` before changing anything.
2. Check for I/O traps first: full-file reads, missing timeouts, repeated regex/JSON parsing, unbuffered loops, and nested scans.
3. Optimize only the hottest 1-2 paths; keep cold paths simple and readable.
4. Re-run the exact same timing command and report before/after numbers.