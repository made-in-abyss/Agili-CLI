description: Reliably invoke Windows .bat/.cmd stdio MCP wrapper scripts with cmd.exe /c.
---
1. Prefer registering and connecting stdio MCP servers via `mcp(action="add", server="<name>", command="cmd.exe", cmd_args=["/c", "cd /d <dir> && .\\server.bat"])` rather than running the script via `run_cmd` (`run_cmd` sets `stdin=DEVNULL` and immediately closes the MCP handshake).
2. When invoking a chained `.bat` wrapper manually via `run_cmd` (e.g. for `--help` or diagnostics), always wrap the entire inner command in double quotes as one argument:
   `cmd.exe /c "cd /d <dir> && .\server.bat <args>"`
3. Leaving `cmd.exe /c` unquoted drops the `&&` chain and breaks relative `.\` paths.
4. Check file existence with `fs_ops` before treating a non-zero exit code from unknown flags or `--help` as a missing script.
