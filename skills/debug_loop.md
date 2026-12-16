description: Systematic root-cause debugging for failing scripts.
---
1. Reproduce the failure or inspect the exact traceback.
2. Read only the relevant slice of the failing file.
3. Form one falsifiable hypothesis before proposing an edit.
4. After editing with `edit_file`, re-run via `run_cmd` to verify.
