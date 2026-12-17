description: Audit code for secrets, injection vectors, path traversal, and unsafe defaults.
---
1. Scan target files with `search_text` for risky sinks (`shell=True`, `eval`, `exec`, `pickle`, `yaml.load`, SQL f-strings, hardcoded keys/tokens).
2. Read the surrounding context with `read_file` to separate real exploit paths from safe usage.
3. Check input validation, file path boundaries, HTTP timeouts, and permission defaults.
4. Report each verified finding as `[file:line] risk -> concrete fix`, without fabricating unverified vulnerabilities.
