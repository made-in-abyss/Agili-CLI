import ast
import datetime
import json
import math
import operator
import os
import platform
import re
import interface
import subprocess
import requests
from settings import SETTING
##vibecoded here, some actually
MAX_OUT = SETTING["output"]["max_out"]
PERM = SETTING["allow_all"]
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", "dist", "build", ".env", ".gitignore"}
SCRATCHPAD_PATH = SETTING["scratchpad"]["path"]


def _clip(text: str, limit: int = MAX_OUT) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [truncated {len(text) - limit} chars]"


def _confirm(action: str) -> bool:
    if PERM == True: return True
    ans = input(f"\n[CONFIRM] {action} (y/N) [you can allow everything in setting]: ").strip().lower()
    return ans in ("y", "yes")


def list_dir(path: str = ".", max_items: int = 100) -> str:
    try:
        entries = sorted(os.listdir(path))
        lines = []
        for name in entries[:max_items]:
            full = os.path.join(path, name)
            tag = "/" if os.path.isdir(full) else ""
            lines.append(f"{name}{tag}")
        if len(entries) > max_items:
            lines.append(f"... (+{len(entries) - max_items} more)")
        return "\n".join(lines) or "(empty directory)"
    except Exception as e:
        return f"Error: {e}"


def read_file(path: str, start_line: int = 1, end_line: int = 200) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
        s = max(1, start_line) - 1
        e = min(len(lines), end_line)
        numbered = [f"{i + 1}: {line}" for i, line in enumerate(lines[s:e], start=s)]
        header = f"[{path} | lines {s + 1}-{e} of {len(lines)}]\n"
        return _clip(header + "".join(numbered))
    except Exception as e:
        return f"Error: {e}"


def write_file(path: str, content: str) -> str:
    if not _confirm(f"Write {len(content)} chars to '{path}'?"):
        return "Cancelled by user."
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        return f"Wrote {len(content)} chars to {path}."
    except Exception as e:
        return f"Error: {e}"


def edit_file(path: str, old_text: str, new_text: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = f.read()
        count = data.count(old_text)
        if count == 0:
            return "Error: old_text not found."
        if count > 1:
            return f"Error: old_text matched {count} times; provide more surrounding context."
        if not _confirm(f"Apply edit to '{path}' ({len(old_text)} -> {len(new_text)} chars)?"):
            return "Cancelled by user."
        with open(path, "w", encoding="utf-8") as f:
            f.write(data.replace(old_text, new_text, 1))
        return f"Updated {path}."
    except Exception as e:
        return f"Error: {e}"


def search_text(pattern: str, path: str = ".", max_hits: int = 40) -> str:
    try:
        rx = re.compile(pattern, re.IGNORECASE)
        hits = []
        for root, dirs, files in os.walk(path):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for fn in files:
                full = os.path.join(root, fn)
                if os.path.getsize(full) > 512_000:
                    continue
                try:
                    with open(full, "r", encoding="utf-8", errors="ignore") as f:
                        for lineno, line in enumerate(f, 1):
                            if rx.search(line):
                                hits.append(f"{full}:{lineno}: {line.strip()[:120]}")
                                if len(hits) >= max_hits:
                                    hits.append(f"... [stopped at {max_hits} hits]")
                                    return _clip("\n".join(hits))
                except OSError:
                    continue
        return "\n".join(hits) or "No matches."
    except Exception as e:
        return f"Error: {e}"


def file_info(path: str) -> str:
    try:
        st = os.stat(path)
        mtime = datetime.datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")
        kind = "dir" if os.path.isdir(path) else "file"
        return f"path={path} | type={kind} | bytes={st.st_size} | modified={mtime}"
    except Exception as e:
        return f"Error: {e}"


def run_cmd(command: str, timeout: int = 20) -> str:
    if not _confirm(f"Run shell command: {command}"):
        return "Cancelled by user."
    try:
        proc = subprocess.run(
            command,
            shell=True,
            capture_output=True,
            text=True,
            timeout=min(timeout, 60),
        )
        out = (proc.stdout or "") + (f"\n[stderr]\n{proc.stderr}" if proc.stderr else "")
        return _clip(f"[exit {proc.returncode}]\n{out.strip()}")
    except subprocess.TimeoutExpired:
        return f"Error: command timed out after {timeout}s."
    except Exception as e:
        return f"Error: {e}"


def sys_info() -> str:
    return (
        f"os={platform.system()} {platform.release()} | "
        f"python={platform.python_version()} | "
        f"cwd={os.getcwd()} | "
        f"time={datetime.datetime.now().isoformat(timespec='seconds')}"
    )


def fetch_url(url: str) -> str:
    try:
        res = requests.get(url, timeout=10, headers={"User-Agent": "AgiliCLI/1.0"})
        text = res.text
        text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text, flags=re.S | re.I)
        text = re.sub(r"<[^>]+>", " ", text)
        text = re.sub(r"\s+", " ", text).strip()
        return _clip(f"[HTTP {res.status_code}] {text}")
    except Exception as e:
        return f"Error: {e}"


_OPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod, ast.Pow: operator.pow,
    ast.USub: operator.neg, ast.UAdd: operator.pos,
}
_FUNCS = {
    "sqrt": math.sqrt, "log": math.log, "log10": math.log10, "exp": math.exp,
    "sin": math.sin, "cos": math.cos, "tan": math.tan, "abs": abs, "round": round,
}
_CONSTS = {"pi": math.pi, "e": math.e}


def _eval_node(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.Name) and node.id in _CONSTS:
        return _CONSTS[node.id]
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval_node(node.operand))
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        left, right = _eval_node(node.left), _eval_node(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 1000:
            raise ValueError("Exponent too large.")
        return _OPS[type(node.op)](left, right)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS:
        return _FUNCS[node.func.id](*[_eval_node(a) for a in node.args])
    raise ValueError("Unsupported expression.")


def calc(expression: str) -> str:
    try:
        tree = ast.parse(expression, mode="eval")
        return str(_eval_node(tree.body))
    except Exception as e:
        return f"Error: {e}"


def scratchpad(action: str, key: str = "", value: str = "") -> str:
    """Persist short notes across compactions (action: get | set | delete | list)."""
    try:
        data = {}
        if os.path.exists(SCRATCHPAD_PATH):
            with open(SCRATCHPAD_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)

        if action == "list":
            return "\n".join(f"{k}: {v}" for k, v in data.items()) or "(empty)"
        if action == "get":
            return str(data.get(key, f"Key '{key}' not found."))
        if action == "set":
            data[key] = value
        elif action == "delete":
            data.pop(key, None)
        else:
            return "Error: action must be get, set, delete, or list."

        with open(SCRATCHPAD_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        return f"OK ({action} '{key}')."
    except Exception as e:
        return f"Error: {e}"

def _schema(name: str, desc: str, props: dict, required: list[str] | None = None) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": desc,
            "parameters": {
                "type": "object",
                "properties": props,
                "required": required or [],
            },
        },
    }


TOOL_SCHEMAS = [
    _schema("list_dir", "List files and folders in a directory.", {
        "path": {"type": "string", "description": "Directory path (default '.')"},
        "max_items": {"type": "integer", "description": "Max entries to return"},
    }),
    _schema("read_file", "Read numbered lines from a text file.", {
        "path": {"type": "string"},
        "start_line": {"type": "integer", "description": "1-based start line (default 1)"},
        "end_line": {"type": "integer", "description": "1-based end line (default 200)"},
    }, ["path"]),
    _schema("write_file", "Create or overwrite a file (requires user confirmation).", {
        "path": {"type": "string"},
        "content": {"type": "string"},
    }, ["path", "content"]),
    _schema("edit_file", "Replace one exact text block inside a file (requires confirmation).", {
        "path": {"type": "string"},
        "old_text": {"type": "string"},
        "new_text": {"type": "string"},
    }, ["path", "old_text", "new_text"]),
    _schema("search_text", "Regex/text search across files in a directory.", {
        "pattern": {"type": "string"},
        "path": {"type": "string", "description": "Root folder (default '.')"},
        "max_hits": {"type": "integer"},
    }, ["pattern"]),
    _schema("file_info", "Get size, type, and modified timestamp of a path.", {
        "path": {"type": "string"},
    }, ["path"]),
    _schema("run_cmd", "Run a shell command on the local machine (requires confirmation).", {
        "command": {"type": "string"},
        "timeout": {"type": "integer", "description": "Timeout in seconds (max 60)"},
    }, ["command"]),
    _schema("sys_info", "Get OS, Python version, current working directory, and local time.", {}),
    _schema("fetch_url", "Fetch a web page or text endpoint and return stripped plain text.", {
        "url": {"type": "string"},
    }, ["url"]),
    _schema("calc", "Evaluate a math expression safely (supports +,-,*,/,**,sqrt,log,exp,sin,cos,pi,e).", {
        "expression": {"type": "string"},
    }, ["expression"]),
    _schema("scratchpad", "Store or retrieve persistent notes across compactions.", {
        "action": {"type": "string", "enum": ["get", "set", "delete", "list"]},
        "key": {"type": "string"},
        "value": {"type": "string"},
    }, ["action"]),
]

TOOL_REGISTRY = {
    "list_dir": list_dir,
    "read_file": read_file,
    "write_file": write_file,
    "edit_file": edit_file,
    "search_text": search_text,
    "file_info": file_info,
    "run_cmd": run_cmd,
    "sys_info": sys_info,
    "fetch_url": fetch_url,
    "calc": calc,
    "scratchpad": scratchpad,
}

def dispatch(name: str, raw_args: str | dict, registry: dict = TOOL_REGISTRY) -> str:
    fn = registry.get(name)
    if not fn:
        return f"Error: unknown tool '{name}'."
    try:
        args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
        return str(fn(**args))
    except Exception as e:
        return f"Error running '{name}': {e}"