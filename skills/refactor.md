description: Clean up or restructure code without changing external behavior.
---
1. Locate duplication or coupling with `search_text` and `py_inspect` (`outline`).
2. Record a baseline output or test run via `run_cmd` before editing.
3. Refactor one seam at a time using `edit_file`; preserve public function names and return formats unless asked to change them.
4. Re-run the baseline check via `run_cmd` and remove dead imports or unused helpers.