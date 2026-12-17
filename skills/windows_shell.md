description: Run Windows shell and PowerShell commands reliably via run_cmd without quoting traps.
---
1. On Windows, `run_cmd` uses `cmd.exe` (`shell=True`) with `PYTHONIOENCODING=utf-8` and `stdin=DEVNULL`.
2. Never invoke interactive prompts or pagers (`less`, `more`, `git log` without `-n` or `--no-pager`); pass non-interactive flags.
3. Avoid POSIX-only commands (`grep`, `head`, `tail`, `rm -rf`); use Python one-liners, `search_text`, or `fs_ops` instead.
4. For multi-line Python snippets in `run_cmd`, prefer `python -c` with simple quotes or a temporary script in the workspace rather than fragile shell escaping.
