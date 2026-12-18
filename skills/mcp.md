description: Discover, register, connect, and call external MCP server tools with minimal token overhead.
---
1. If the user provides a new MCP command or URL, register and connect it directly with `mcp(action="add", server="<short_name>", command="...", cmd_args=[...])` or `url="..."` (this saves to `mcp.json`, connects, and returns the tool list in one call).
2. Otherwise call `mcp(action="servers")` if the target server is not already in the system prompt index.
3. Call `mcp(action="tools", server="<name>")` for the compact `tool(params): description` menu (cached per session).
4. Only call `mcp(action="schema", server="<name>", name="<tool>")` when nested parameter shapes are unclear.
5. Call tools via `mcp(action="call", server="<name>", name="<tool>", args={...})` and batch independent read-only calls together.
6. For MCP resources, use `mcp(action="resources", server="<name>")` then `mcp(action="read_resource", server="<name>", uri="...")`.
