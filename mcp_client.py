import atexit
import collections
import json
import os
import queue
import re
import shlex
import shutil
import subprocess
import threading
import typing

import requests
from requests.adapters import HTTPAdapter

from tool import _clip, _confirm

MCP_CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mcp.json")
_ENV_REF_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand_env_str(val: str) -> str:
    return _ENV_REF_RE.sub(lambda m: os.getenv(m.group(1), m.group(0)), val)


def _expand_dict(d: dict | None) -> dict[str, str]:
    if not isinstance(d, dict):
        return {}
    return {str(k): _expand_env_str(str(v)) for k, v in d.items()}


def _compact_param_sig(input_schema: dict | None) -> str:
    if not isinstance(input_schema, dict):
        return ""
    props = input_schema.get("properties")
    if not isinstance(props, dict) or not props:
        return ""
    req = set(input_schema.get("required") or [])
    parts = [k for k in props if k in req] + [f"?{k}" for k in props if k not in req]
    return ", ".join(parts[:8]) + (", ..." if len(parts) > 8 else "")


def _format_mcp_result(result: dict) -> str:
    is_err = bool(result.get("isError"))
    content = result.get("content")
    parts: list[str] = []
    if isinstance(content, list):
        for item in content:
            if not isinstance(item, dict):
                parts.append(str(item))
                continue
            itype = item.get("type", "")
            if itype == "text":
                parts.append(str(item.get("text", "")))
            elif itype == "image":
                mime = item.get("mimeType", "image")
                b64_len = len(item.get("data", ""))
                parts.append(f"[image: {mime}, {b64_len} b64 chars]")
            elif itype == "resource":
                res = item.get("resource") or {}
                uri = res.get("uri", "")
                txt = res.get("text")
                parts.append(f"[resource {uri}]\n{txt}" if txt is not None else f"[resource {uri}]")
            else:
                parts.append(json.dumps(item, ensure_ascii=False))
    elif content is not None:
        parts.append(json.dumps(content, ensure_ascii=False))
    elif "structuredContent" in result:
        parts.append(json.dumps(result["structuredContent"], ensure_ascii=False))
    else:
        parts.append(json.dumps(result, ensure_ascii=False))
    body = "\n".join(p for p in parts if p) or "(empty result)"
    return _clip(f"[MCP ERROR]\n{body}" if is_err else body)


class _BaseMCPClient:
    def __init__(self, name: str, timeout: float = 25.0):
        self.name = name
        self.timeout = timeout
        self._id_lock = threading.Lock()
        self._next_id = 1
        self.initialized = False
        self.server_info: dict = {}
        self.tools_cache: list[dict] | None = None
        self.tools_by_name: dict[str, dict] = {}

    def _alloc_id(self) -> int:
        with self._id_lock:
            rid = self._next_id
            self._next_id += 1
            return rid

    def request(self, method: str, params: dict | None = None, timeout: float | None = None) -> dict:
        raise NotImplementedError

    def notify(self, method: str, params: dict | None = None) -> None:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError

    def is_alive(self) -> bool:
        return self.initialized

    def initialize(self) -> dict:
        if self.initialized:
            return self.server_info
        res = self.request(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "AgiliCLI", "version": "1.0"},
            },
        )
        self.server_info = res if isinstance(res, dict) else {}
        self.notify("notifications/initialized")
        self.initialized = True
        return self.server_info

    def list_tools(self, refresh: bool = False) -> list[dict]:
        if self.tools_cache is not None and not refresh:
            return self.tools_cache
        self.initialize()
        tools: list[dict] = []
        cursor = None
        for _ in range(20):
            params = {"cursor": cursor} if cursor else {}
            res = self.request("tools/list", params)
            batch = res.get("tools") or []
            if isinstance(batch, list):
                tools.extend(batch)
            cursor = res.get("nextCursor")
            if not cursor:
                break
        self.tools_cache = tools
        self.tools_by_name = {t["name"]: t for t in tools if isinstance(t, dict) and "name" in t}
        return tools

    def call_tool(self, tool_name: str, arguments: dict | None = None) -> dict:
        self.initialize()
        return self.request("tools/call", {"name": tool_name, "arguments": arguments or {}})

    def list_resources(self) -> list[dict]:
        self.initialize()
        res = self.request("resources/list", {})
        return res.get("resources") or []

    def read_resource(self, uri: str) -> dict:
        self.initialize()
        return self.request("resources/read", {"uri": uri})


class StdioMCPClient(_BaseMCPClient):
    def __init__(
        self,
        name: str,
        command: str,
        args: list[str] | None = None,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        timeout: float = 25.0,
    ):
        super().__init__(name, timeout=timeout)
        self.command = command
        self.args = [str(a) for a in (args or [])]
        self.extra_env = _expand_dict(env)
        self.cwd = cwd or None
        self.proc: subprocess.Popen | None = None
        self._write_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._pending: dict[int, queue.Queue] = {}
        self._stderr_tail: collections.deque[str] = collections.deque(maxlen=25)
        self._closed = False
        self._start()

    def _start(self) -> None:
        exe = shutil.which(self.command) or self.command
        proc_env = os.environ.copy()
        proc_env["PYTHONIOENCODING"] = "utf-8"
        proc_env.update(self.extra_env)
        self.proc = subprocess.Popen(
            [exe, *self.args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=self.cwd,
            env=proc_env,
            bufsize=0,
        )
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()

    def is_alive(self) -> bool:
        return not self._closed and self.proc is not None and self.proc.poll() is None

    def _fail_all_pending(self, reason: str) -> None:
        with self._pending_lock:
            pending = list(self._pending.values())
            self._pending.clear()
        for q in pending:
            q.put({"_transport_error": reason})

    def _read_stderr(self) -> None:
        assert self.proc and self.proc.stderr
        try:
            for raw in self.proc.stderr:
                line = raw.decode("utf-8", errors="replace").rstrip()
                if line:
                    self._stderr_tail.append(line)
        except Exception:
            pass

    def _read_stdout(self) -> None:
        assert self.proc and self.proc.stdout
        try:
            for raw in self.proc.stdout:
                line = raw.decode("utf-8", errors="replace").strip()
                if not line or not line.startswith("{"):
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                # Respond to server ping requests automatically
                if "method" in msg and "id" in msg and "result" not in msg and "error" not in msg:
                    if msg["method"] == "ping":
                        self._send_raw({"jsonrpc": "2.0", "id": msg["id"], "result": {}})
                    else:
                        self._send_raw({
                            "jsonrpc": "2.0",
                            "id": msg["id"],
                            "error": {"code": -32601, "message": "Method not supported by client"},
                        })
                    continue
                rid = msg.get("id")
                if rid is not None:
                    with self._pending_lock:
                        q = self._pending.pop(rid, None)
                    if q is not None:
                        q.put(msg)
        except Exception as e:
            self._fail_all_pending(f"stdout reader error: {e}")
        finally:
            if not self._closed:
                tail = " | ".join(list(self._stderr_tail)[-5:])
                self._fail_all_pending(f"MCP server '{self.name}' exited unexpectedly" + (f": {tail}" if tail else ""))

    def _send_raw(self, obj: dict) -> None:
        if not self.is_alive() or not self.proc or not self.proc.stdin:
            tail = " | ".join(list(self._stderr_tail)[-5:])
            raise RuntimeError(f"MCP server '{self.name}' is not running" + (f" ({tail})" if tail else ""))
        data = (json.dumps(obj, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
        with self._write_lock:
            self.proc.stdin.write(data)
            self.proc.stdin.flush()

    def notify(self, method: str, params: dict | None = None) -> None:
        msg: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self._send_raw(msg)

    def request(self, method: str, params: dict | None = None, timeout: float | None = None) -> dict:
        rid = self._alloc_id()
        q: queue.Queue = queue.Queue(maxsize=1)
        with self._pending_lock:
            self._pending[rid] = q
        msg: dict = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        try:
            self._send_raw(msg)
            reply = q.get(timeout=timeout or self.timeout)
        except queue.Empty:
            with self._pending_lock:
                self._pending.pop(rid, None)
            tail = " | ".join(list(self._stderr_tail)[-3:])
            raise TimeoutError(f"MCP '{self.name}' timed out on {method}" + (f" ({tail})" if tail else ""))
        except Exception:
            with self._pending_lock:
                self._pending.pop(rid, None)
            raise

        if "_transport_error" in reply:
            raise RuntimeError(reply["_transport_error"])
        if "error" in reply and reply["error"]:
            err = reply["error"]
            emsg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
            raise RuntimeError(f"MCP error ({method}): {emsg}")
        return reply.get("result") or {}

    def close(self) -> None:
        self._closed = True
        self._fail_all_pending("closed")
        if self.proc is not None:
            try:
                if self.proc.stdin:
                    self.proc.stdin.close()
            except Exception:
                pass
            try:
                if self.proc.poll() is None:
                    self.proc.terminate()
                    try:
                        self.proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        self.proc.kill()
            except Exception:
                pass
            self.proc = None
        self.initialized = False


class HttpMCPClient(_BaseMCPClient):
    def __init__(self, name: str, url: str, headers: dict[str, str] | None = None, timeout: float = 25.0):
        super().__init__(name, timeout=timeout)
        self.url = url
        self.session = requests.Session()
        if url.lower().startswith(("http://127.0.0.1", "http://localhost", "http://[::1]")):
            self.session.trust_env = False
        adapter = HTTPAdapter(pool_connections=2, pool_maxsize=4)
        self.session.mount("http://", adapter)
        self.session.mount("https://", adapter)
        self.headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **_expand_dict(headers),
        }
        self.session_id: str | None = None
        self._closed = False

    def is_alive(self) -> bool:
        return not self._closed

    def _req_headers(self) -> dict[str, str]:
        h = dict(self.headers)
        if self.session_id:
            h["Mcp-Session-Id"] = self.session_id
        return h

    def _parse_http_reply(self, res: requests.Response, expect_id: int | None) -> dict:
        sid = res.headers.get("Mcp-Session-Id") or res.headers.get("mcp-session-id")
        if sid:
            self.session_id = sid
        if res.status_code == 202 or not res.content:
            return {}
        ctype = res.headers.get("Content-Type", "").lower()
        if "text/event-stream" in ctype:
            last_obj: dict = {}
            for raw in res.iter_lines(decode_unicode=False):
                if not raw:
                    continue
                line = raw.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if not payload or payload == "[DONE]":
                    continue
                try:
                    obj = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict):
                    last_obj = obj
                    if expect_id is not None and obj.get("id") == expect_id:
                        return obj
            return last_obj
        res.encoding = "utf-8"
        return res.json()

    def notify(self, method: str, params: dict | None = None) -> None:
        msg: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        try:
            with self.session.post(self.url, headers=self._req_headers(), json=msg, timeout=self.timeout) as res:
                sid = res.headers.get("Mcp-Session-Id") or res.headers.get("mcp-session-id")
                if sid:
                    self.session_id = sid
        except Exception:
            pass

    def request(self, method: str, params: dict | None = None, timeout: float | None = None) -> dict:
        rid = self._alloc_id()
        msg: dict = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        with self.session.post(
            self.url,
            headers=self._req_headers(),
            json=msg,
            timeout=timeout or self.timeout,
            stream=True,
        ) as res:
            if res.status_code >= 400:
                res.encoding = "utf-8"
                raise RuntimeError(f"MCP HTTP {res.status_code}: {res.text[:200]}")
            reply = self._parse_http_reply(res, rid)
        if "error" in reply and reply["error"]:
            err = reply["error"]
            emsg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
            raise RuntimeError(f"MCP error ({method}): {emsg}")
        return reply.get("result") or {}

    def close(self) -> None:
        self._closed = True
        self.initialized = False
        try:
            self.session.close()
        except Exception:
            pass


class MCPManager:
    def __init__(self, config_path: str = MCP_CONFIG_PATH):
        self.config_path = config_path
        self._lock = threading.RLock()
        self._clients: dict[str, _BaseMCPClient] = {}
        self._configs: dict[str, dict] = {}
        self.reload()

    def _read_config_file(self, path: str) -> dict[str, dict]:
        if not os.path.exists(path):
            return {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            servers = data.get("mcpServers", data) if isinstance(data, dict) else {}
            if not isinstance(servers, dict):
                return {}
            return {k: v for k, v in servers.items() if isinstance(v, dict) and not v.get("disabled")}
        except Exception:
            return {}

    def reload(self) -> dict[str, dict]:
        with self._lock:
            merged = self._read_config_file(self.config_path)
            cwd_cfg = os.path.abspath("mcp.json")
            if os.path.normcase(cwd_cfg) != os.path.normcase(os.path.abspath(self.config_path)):
                merged.update(self._read_config_file(cwd_cfg))
            self._configs = merged
            return dict(self._configs)

    def _save_app_config(self, servers: dict[str, dict]) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(self.config_path)), exist_ok=True)
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump({"mcpServers": servers}, f, indent=2)

    def add_server(self, name: str, spec: dict) -> str:
        name = re.sub(r"[^a-zA-Z0-9._-]", "", name.strip())
        if not name:
            return "Error: invalid server name."
        with self._lock:
            current = self._read_config_file(self.config_path)
            current[name] = spec
            self._save_app_config(current)
            self.disconnect(name)
            self.reload()
        return f"Saved MCP server '{name}' to mcp.json."

    def remove_server(self, name: str) -> str:
        with self._lock:
            current = self._read_config_file(self.config_path)
            if name not in current:
                return f"Error: MCP server '{name}' not found in {self.config_path}."
            del current[name]
            self._save_app_config(current)
            self.disconnect(name)
            self.reload()
        return f"Removed MCP server '{name}'."

    def configured_servers(self) -> dict[str, dict]:
        with self._lock:
            return dict(self._configs)

    def server_index(self) -> str:
        """Ultra-compact 1-line MCP index for system prompt (0 tokens if none configured)."""
        cfgs = self.configured_servers()
        if not cfgs:
            return ""
        names = ", ".join(sorted(cfgs))
        return f"MCP servers (use `mcp` tool): {names}"

    def get_client(self, server: str) -> _BaseMCPClient:
        with self._lock:
            existing = self._clients.get(server)
            if existing is not None and existing.is_alive():
                return existing
            if server not in self._configs:
                self.reload()
            spec = self._configs.get(server)
            if not spec:
                avail = ", ".join(sorted(self._configs)) or "(none)"
                raise KeyError(f"Unknown MCP server '{server}'. Configured: {avail}")
            timeout = float(spec.get("timeout", 25.0))
            if spec.get("url"):
                client: _BaseMCPClient = HttpMCPClient(
                    server,
                    url=_expand_env_str(str(spec["url"])),
                    headers=spec.get("headers"),
                    timeout=timeout,
                )
            elif spec.get("command"):
                client = StdioMCPClient(
                    server,
                    command=str(spec["command"]),
                    args=spec.get("args"),
                    env=spec.get("env"),
                    cwd=spec.get("cwd"),
                    timeout=timeout,
                )
            else:
                raise ValueError(f"MCP server '{server}' needs 'command' (stdio) or 'url' (http).")
            try:
                client.initialize()
            except Exception:
                client.close()
                raise
            self._clients[server] = client
            return client

    def list_servers_info(self) -> list[dict]:
        with self._lock:
            out: list[dict] = []
            for name in sorted(self._configs):
                spec = self._configs[name]
                client = self._clients.get(name)
                alive = bool(client and client.is_alive())
                transport = "http" if spec.get("url") else "stdio"
                target = spec.get("url") or " ".join([str(spec.get("command", "")), *map(str, spec.get("args") or [])]).strip()
                out.append({
                    "name": name,
                    "transport": transport,
                    "target": target,
                    "status": "connected" if alive else "idle",
                    "tools": len(client.tools_cache) if (alive and client and client.tools_cache is not None) else None,
                })
            return out

    def disconnect(self, server: str = "") -> str:
        with self._lock:
            if server:
                c = self._clients.pop(server, None)
                if not c:
                    return f"MCP server '{server}' is not connected."
                c.close()
                return f"Disconnected MCP server '{server}'."
            names = list(self._clients)
            for c in self._clients.values():
                c.close()
            self._clients.clear()
            return f"Disconnected {len(names)} MCP server(s)." if names else "No active MCP connections."

    def close_all(self) -> None:
        self.disconnect("")


mcp_manager = MCPManager()
atexit.register(mcp_manager.close_all)


def _normalize_stdio_spec(command: str, cmd_args: list[str] | None) -> dict:
    cmd = command.strip()
    args = [str(a) for a in (cmd_args or [])]
    if not args:
        m = re.match(r'^(cmd(?:\.exe)?)\s+(/c)\s+(.+)$', cmd, flags=re.IGNORECASE)
        if m:
            tail = m.group(3).strip()
            if len(tail) >= 2 and tail[0] == tail[-1] and tail[0] in ('"', "'"):
                tail = tail[1:-1]
            return {"command": m.group(1), "args": ["/c", tail]}
        if " " in cmd and not os.path.exists(cmd):
            parts = [p[1:-1] if len(p) >= 2 and p[0] == p[-1] and p[0] in ('"', "'") else p for p in shlex.split(cmd, posix=False)]
            if parts:
                return {"command": parts[0], "args": parts[1:]}
    elif cmd.lower() in ("cmd", "cmd.exe") and len(args) >= 2 and args[0].lower() == "/c":
        if len(args) > 2:
            args = ["/c", " ".join(args[1:])]
    return {"command": cmd, "args": args}


def mcp_tool(
    action: typing.Literal["servers", "add", "remove", "tools", "schema", "call", "resources", "read_resource", "disconnect"],
    server: str = "",
    name: str = "",
    args: dict | None = None,
    uri: str = "",
    command: str = "",
    cmd_args: list[str] | None = None,
    url: str = "",
) -> str:
    try:
        if action == "servers":
            infos = mcp_manager.list_servers_info()
            if not infos:
                return "No MCP servers configured. Use mcp(action='add', server=..., command=... or url=...) or /mcp add."
            lines = []
            for i in infos:
                tcnt = f" | {i['tools']} tools" if i["tools"] is not None else ""
                lines.append(f"- {i['name']} [{i['transport']}, {i['status']}{tcnt}]: {i['target']}")
            return "\n".join(lines)

        if action == "disconnect":
            return mcp_manager.disconnect(server.strip())

        srv = server.strip()
        if not srv:
            return "Error: 'server' is required."

        if action == "add":
            if url.strip():
                spec = {"url": url.strip()}
                preview = spec["url"]
            elif command.strip():
                spec = _normalize_stdio_spec(command, cmd_args)
                preview = " ".join([spec["command"], *spec.get("args", [])]).strip()
            else:
                return "Error: 'command' (stdio) or 'url' (http) is required for add."
            if not _confirm(f"Add & connect MCP server '{srv}': {preview}"):
                return "Cancelled by user."
            save_msg = mcp_manager.add_server(srv, spec)
            if save_msg.startswith("Error:"):
                return save_msg
            try:
                client = mcp_manager.get_client(srv)
                tools = client.list_tools(refresh=True)
                lines = [f"{save_msg} Connected ({len(tools)} tool(s)):"]
                for t in tools:
                    tname = t.get("name", "?")
                    sig = _compact_param_sig(t.get("inputSchema"))
                    desc = " ".join(str(t.get("description") or "").split())[:90]
                    lines.append(f"- {tname}({sig}): {desc}")
                return _clip("\n".join(lines))
            except Exception as e:
                return f"{save_msg} Connect failed: {e}"

        if action == "remove":
            if not _confirm(f"Remove MCP server '{srv}' from mcp.json?"):
                return "Cancelled by user."
            return mcp_manager.remove_server(srv)

        client = mcp_manager.get_client(srv)

        if action == "tools":
            tools = client.list_tools()
            if not tools:
                return f"MCP server '{srv}' exposes 0 tools."
            lines = [f"[{srv} | {len(tools)} tool(s)]"]
            for t in tools:
                tname = t.get("name", "?")
                sig = _compact_param_sig(t.get("inputSchema"))
                desc = " ".join(str(t.get("description") or "").split())[:90]
                lines.append(f"- {tname}({sig}): {desc}")
            return _clip("\n".join(lines))

        if action == "schema":
            if not name.strip():
                return "Error: 'name' is required for schema."
            client.list_tools()
            t = client.tools_by_name.get(name.strip())
            if not t:
                return f"Error: tool '{name}' not found on '{srv}'."
            compact = {
                "name": t["name"],
                "description": t.get("description", ""),
                "inputSchema": t.get("inputSchema", {}),
            }
            return _clip(json.dumps(compact, separators=(",", ":"), ensure_ascii=False))

        if action == "call":
            tname = name.strip()
            if not tname:
                return "Error: 'name' is required for call."
            call_args = args if isinstance(args, dict) else {}
            preview = json.dumps(call_args, ensure_ascii=False)[:180]
            if not _confirm(f"MCP call {srv}.{tname}({preview})"):
                return "Cancelled by user."
            res = client.call_tool(tname, call_args)
            return _format_mcp_result(res)

        if action == "resources":
            resources = client.list_resources()
            if not resources:
                return f"MCP server '{srv}' has no resources."
            lines = [f"[{srv} | {len(resources)} resource(s)]"]
            for r in resources[:50]:
                lines.append(f"- {r.get('uri', '?')}: {r.get('name', '')} {r.get('description', '')}".strip())
            return _clip("\n".join(lines))

        if action == "read_resource":
            if not uri.strip():
                return "Error: 'uri' is required for read_resource."
            res = client.read_resource(uri.strip())
            contents = res.get("contents") or []
            parts = []
            for c in contents:
                if isinstance(c, dict):
                    parts.append(str(c.get("text") or c.get("blob") or json.dumps(c, ensure_ascii=False)))
            return _clip("\n".join(parts) or "(empty resource)")

        return "Error: invalid action."
    except Exception as e:
        return f"Error: {e}"


MCP_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "mcp",
            "description": "MCP client: servers, add, remove, tools, schema, call, resources, read_resource, disconnect.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["servers", "add", "remove", "tools", "schema", "call", "resources", "read_resource", "disconnect"],
                    },
                    "server": {"type": "string"},
                    "name": {"type": "string"},
                    "args": {"type": "object"},
                    "uri": {"type": "string"},
                    "command": {"type": "string"},
                    "cmd_args": {"type": "array", "items": {"type": "string"}},
                    "url": {"type": "string"},
                },
                "required": ["action"],
            },
        },
    }
]

MCP_REGISTRY = {"mcp": mcp_tool}
