description: Verify external docs, APIs, or versions with minimal token waste.
---
1. Call `load_pack("web")` if `fetch_url` is not active; check local versions via `load_pack("util")` and `sys_info` when relevant.
2. Fetch targeted plain-text, raw, JSON, or doc URLs with `fetch_url`.
3. Extract only the exact signatures, flags, or facts needed and discard boilerplate immediately.
4. Store reusable reference snippets or URLs in `scratchpad`.