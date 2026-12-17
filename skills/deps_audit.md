description: Audit Python project dependencies against actual imports and environment.
---
1. Read `requirements.txt` or `pyproject.toml` via `read_file`.
2. Check actual module imports across `.py` files using `py_inspect` (`imports`).
3. Verify installed versions in the active environment via `run_cmd` (`python -m pip list`) if needed.
4. Flag missing packages, unused dependencies, and overly broad or broken pins with exact file evidence.
