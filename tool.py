import ast
import base64
import datetime
import difflib
import html
import inspect
import io
import json
import math
import operator
import os
import platform
import re
import shutil
import subprocess
import tempfile
import threading
import time
import typing

import requests
import interface
from settings import get_setting

SKIP_DIRS = frozenset({
    ".git", "__pycache__", "node_modules", ".venv", "venv",
    "dist", "build", ".mypy_cache", ".pytest_cache",
})
SKIP_FILES = frozenset({".env", ".gitignore", "id_rsa", "id_ed25519"})
SKIP_EXTS = frozenset({
    ".pyc", ".pyo", ".pyd", ".exe", ".dll", ".so", ".o", ".class",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp",
    ".pdf", ".zip", ".tar", ".gz", ".7z", ".rar", ".whl",
    ".db", ".sqlite", ".sqlite3", ".bin", ".mp3", ".mp4", ".wav",
    ".pem", ".key",
})
MAX_SEARCH_BYTES = 512_000
MAX_FETCH_BYTES = 1_000_000

_TYPE_MAP = {
    str: "string",
    int: "integer",
    float: "number",
    bool: "boolean",
    list: "array",
    dict: "object",
}

TOOL_REGISTRY: dict[str, typing.Callable] = {}
_TOOL_META: dict[str, tuple[str, dict]] = {}  # name -> (pack, schema)
_ACTIVE_PACKS: set[str] = {"core"}
_PACKS_VERSION: int = 0
_SCHEMA_CACHE: tuple[int, list[dict]] | None = None
_AST_CACHE: dict[tuple[str, str], tuple[int, int, str]] = {}  # (action, abspath) -> (mtime_ns, size, output)
_PENDING_IMAGES_LOCK = threading.Lock()
_PENDING_IMAGES: list[tuple[str, str, str]] = []  # (label, mime, b64)


def queue_pending_image(label: str, mime: str, b64: str) -> None:
    with _PENDING_IMAGES_LOCK:
        _PENDING_IMAGES.append((label, mime, b64))


def pop_pending_images() -> list[tuple[str, str, str]]:
    with _PENDING_IMAGES_LOCK:
        if not _PENDING_IMAGES:
            return []
        items = list(_PENDING_IMAGES)
        _PENDING_IMAGES.clear()
        return items


def packs_version() -> int:
    return _PACKS_VERSION


_PARALLEL_SAFE_ALWAYS = frozenset({
    "read_file",
    "search_text",
    "py_inspect",
    "calc",
    "sys_info",
    "fetch_url",
    "hw_info",
    "list_dir",
    "file_info",
    "list_skills",
    "load_skill",
})

_PARALLEL_SAFE_BY_ACTION: dict[str, frozenset[str]] = {
    "fs_ops": frozenset({"list", "info"}),
    "git_ops": frozenset({"status", "diff", "log"}),
    "scratchpad": frozenset({"get", "list"}),
    "wifi_ops": frozenset({"status", "scan", "profiles"}),
    "serial_ops": frozenset({"list"}),
    "skill": frozenset({"list", "load"}),
    "mcp": frozenset({"servers", "tools", "schema", "resources", "read_resource"}),
}


def is_parallel_safe(name: str, args: dict | None = None) -> bool:
    """Return True if a tool invocation is read-only and never prompts for confirmation."""
    if name in _PARALLEL_SAFE_ALWAYS:
        return True
    allowed = _PARALLEL_SAFE_BY_ACTION.get(name)
    if allowed is not None:
        action = (args or {}).get("action", "")
        return action in allowed
    return False


def _max_out() -> int:
    return int(get_setting().get("output", {}).get("max_out", 6000))


def _allow_all() -> bool:
    return bool(get_setting().get("allow_all", False))


def _scratchpad_path() -> str:
    return get_setting().get("scratchpad", {}).get("path", "scratchpad.json")


def _clip(text: str, limit: int | None = None, tail_ratio: float = 0.0) -> str:
    cap = _max_out() if limit is None else limit
    if len(text) <= cap:
        return text
    if cap <= 80:
        return text[:cap]
    marker = f"\n... [truncated {len(text) - cap} chars] ...\n"
    usable = max(0, cap - len(marker))
    if tail_ratio <= 0:
        return text[:usable] + f"\n... [truncated {len(text) - usable} chars]"
    tail_len = int(usable * min(tail_ratio, 0.9))
    head_len = usable - tail_len
    return text[:head_len] + marker + (text[-tail_len:] if tail_len else "")


def _confirm(action: str, preview: str = "") -> bool:
    if _allow_all():
        return True
    was_playing = interface.stop_animation()
    try:
        block = f"\n{preview}" if preview else ""
        ans = input(f"\n[CONFIRM] {action}{block}\nAllow? (y/N): ").strip().lower()
        return ans in ("y", "yes")
    finally:
        if was_playing:
            interface.play_animation()


def _atomic_write(path: str, content: str, newline: str = "\n") -> None:
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline=newline) as f:
            f.write(content)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _syntax_note(path: str, source: str) -> str:
    if not path.lower().endswith(".py"):
        return ""
    try:
        ast.parse(source, filename=path)
        return ""
    except SyntaxError as e:
        return f"\n[SYNTAX ERROR line {e.lineno}: {e.msg}]"


def _detect_eol(text: str) -> str:
    return "\r\n" if text.count("\r\n") > text.count("\n") / 2 else "\n"


def _find_unique(data: str, old_text: str) -> tuple[str | None, str]:
    if not old_text:
        return None, "old_text cannot be empty."
    count = data.count(old_text)
    if count == 1:
        return old_text, ""
    if count > 1:
        return None, f"old_text matched {count} times; add surrounding context."
    # Tolerate LF payloads against Windows CRLF files
    if "\r\n" in data and "\r\n" not in old_text:
        alt = old_text.replace("\n", "\r\n")
        c2 = data.count(alt)
        if c2 == 1:
            return alt, ""
        if c2 > 1:
            return None, f"old_text matched {c2} times (CRLF); add context."
    needle = old_text.strip().splitlines()[0].strip() if old_text.strip() else ""
    if needle:
        for i, line in enumerate(data.splitlines(), 1):
            if needle in line:
                return None, f"old_text not found (closest line {i}: {line.strip()[:80]})."
    return None, "old_text not found."


def _prop_schema(ann, doc: str = "", override: dict | None = None) -> dict:
    if override is not None:
        return dict(override)
    origin = typing.get_origin(ann)
    args = typing.get_args(ann)
    prop: dict = {}
    if origin is typing.Literal:
        prop["type"] = "string" if all(isinstance(a, str) for a in args) else "integer"
        prop["enum"] = list(args)
    elif origin is typing.Union or isinstance(ann, type(int | str)):
        non_none = [a for a in args if a is not type(None)]
        return _prop_schema(non_none[0] if non_none else str, doc)
    elif origin is list:
        prop["type"] = "array"
        if args:
            prop["items"] = _prop_schema(args[0])
    elif origin is dict:
        prop["type"] = "object"
    else:
        prop["type"] = _TYPE_MAP.get(ann, "string")
    if doc:
        prop["description"] = doc
    return prop


def tool(
    desc: str,
    pack: str = "core",
    params: dict[str, str] | None = None,
    overrides: dict[str, dict] | None = None,
    name: str | None = None,
):
    def decorator(fn: typing.Callable):
        tname = name or fn.__name__
        sig = inspect.signature(fn)
        hints = typing.get_type_hints(fn)
        props: dict[str, dict] = {}
        required: list[str] = []
        pdocs = params or {}
        pov = overrides or {}
        for pname, param in sig.parameters.items():
            ann = hints.get(pname, str)
            props[pname] = _prop_schema(ann, pdocs.get(pname, ""), pov.get(pname))
            if param.default is inspect.Parameter.empty:
                required.append(pname)
        parameters: dict = {"type": "object", "properties": props}
        if required:
            parameters["required"] = required
        TOOL_REGISTRY[tname] = fn
        _TOOL_META[tname] = (
            pack,
            {
                "type": "function",
                "function": {"name": tname, "description": desc, "parameters": parameters},
            },
        )
        return fn
    return decorator


def get_schemas(packs: typing.Iterable[str] | None = None) -> list[dict]:
    global _SCHEMA_CACHE
    if packs is None:
        if _SCHEMA_CACHE is not None and _SCHEMA_CACHE[0] == _PACKS_VERSION:
            return _SCHEMA_CACHE[1]
        out = [schema for pack, schema in _TOOL_META.values() if pack in _ACTIVE_PACKS]
        _SCHEMA_CACHE = (_PACKS_VERSION, out)
        return out
    selected = set(packs)
    return [schema for pack, schema in _TOOL_META.values() if pack in selected]


def list_packs() -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = {}
    for name, (pack, _) in _TOOL_META.items():
        grouped.setdefault(pack, []).append(name)
    return grouped


def reset_packs() -> None:
    global _PACKS_VERSION, _SCHEMA_CACHE
    _ACTIVE_PACKS.clear()
    _ACTIVE_PACKS.add("core")
    _PACKS_VERSION += 1
    _SCHEMA_CACHE = None


# ───────────────────────── CORE PACK ─────────────────────────


@tool("Read numbered lines.")
def read_file(path: str, start_line: int = 1, end_line: int = 200) -> str:
    try:
        s = max(1, int(start_line))
        e = max(s, int(end_line))
        out: list[str] = []
        last_line = 0
        has_more = False
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for lineno, line in enumerate(f, 1):
                last_line = lineno
                if lineno < s:
                    continue
                if lineno > e:
                    has_more = True
                    break
                out.append(f"{lineno}: {line}")
        if not out:
            return f"[{path} | empty or start_line {s} past EOF ({last_line} lines)]"
        end_seen = s + len(out) - 1
        total_tag = f"{end_seen}+" if has_more else str(end_seen)
        return _clip(f"[{path} | lines {s}-{end_seen} of {total_tag}]\n" + "".join(out))
    except Exception as ex:
        return f"Error: {ex}"


@tool("Write file atomically.")
def write_file(path: str, content: str) -> str:
    if not _confirm(f"Write {len(content)} chars to '{path}'?"):
        return "Cancelled by user."
    try:
        newline = "\n"
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8", errors="replace", newline="") as f:
                newline = _detect_eol(f.read(4096))
        data = content.replace("\r\n", "\n").replace("\n", newline)
        _atomic_write(path, data, newline="")
        return f"Wrote {len(content)} chars to {path}.{_syntax_note(path, content)}"
    except Exception as ex:
        return f"Error: {ex}"


@tool(
    "Replace exact text or batch edits.",
    overrides={
        "edits": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "old_text": {"type": "string"},
                    "new_text": {"type": "string"},
                },
                "required": ["old_text", "new_text"],
            },
        }
    },
)
def edit_file(
    path: str,
    old_text: str = "",
    new_text: str = "",
    edits: list[dict] | None = None,
) -> str:
    try:
        with open(path, "r", encoding="utf-8", newline="") as f:
            original = f.read()
        patches = edits if edits is not None else [{"old_text": old_text, "new_text": new_text}]
        if not patches:
            return "Error: no edits provided."
        updated = original
        eol = _detect_eol(original)
        touched: list[int] = []
        for idx, patch in enumerate(patches, 1):
            ot = patch.get("old_text", "")
            nt = patch.get("new_text", "")
            matched, err = _find_unique(updated, ot)
            if matched is None:
                return f"Error (edit {idx}): {err}"
            if "\r\n" in matched and "\r\n" not in nt:
                nt = nt.replace("\n", "\r\n")
            elif eol == "\n" and "\r\n" in nt:
                nt = nt.replace("\r\n", "\n")
            pos = updated.find(matched)
            touched.append(updated.count("\n", 0, pos) + 1)
            updated = updated.replace(matched, nt, 1)
        if updated == original:
            return "No changes made."
        diff_lines = list(difflib.unified_diff(
            original.splitlines(), updated.splitlines(),
            fromfile=path, tofile=path, n=1, lineterm="",
        ))
        preview = "\n".join(diff_lines[:18]) + ("\n... (diff truncated)" if len(diff_lines) > 18 else "")
        if not _confirm(f"Edit '{path}' ({len(patches)} patch(es))", preview=preview):
            return "Cancelled by user."
        _atomic_write(path, updated, newline="")
        note = _syntax_note(path, updated.replace("\r\n", "\n"))
        return f"Updated {path} ({len(patches)} patch(es) near line {', '.join(map(str, touched))}).{note}"
    except Exception as ex:
        return f"Error: {ex}"


@tool("Regex search across files.")
def search_text(
    pattern: str,
    path: str = ".",
    max_hits: int = 40,
    ext: str = "",
    case_sensitive: bool = False,
) -> str:
    try:
        rx = re.compile(pattern, 0 if case_sensitive else re.IGNORECASE)
        ext_norm = ("." + ext.lstrip(".")).lower() if ext else ""
        cap = max(1, min(int(max_hits), 200))
        hits: list[str] = []

        def scan_file(full: str) -> bool:
            name = os.path.basename(full)
            if name == ".env" or name.startswith(".env.") or name in SKIP_FILES:
                return False
            _, fext = os.path.splitext(name)
            fext = fext.lower()
            if fext in SKIP_EXTS or (ext_norm and fext != ext_norm):
                return False
            try:
                if os.path.getsize(full) > MAX_SEARCH_BYTES:
                    return False
                with open(full, "rb") as bf:
                    raw = bf.read()
                if b"\x00" in raw[:512]:
                    return False
                text = raw.decode("utf-8", errors="ignore")
                if not rx.search(text):
                    return False
                for lineno, line in enumerate(text.splitlines(), 1):
                    if rx.search(line):
                        hits.append(f"{full}:{lineno}: {line.strip()[:120]}")
                        if len(hits) >= cap:
                            hits.append(f"... [stopped at {cap} hits]")
                            return True
            except OSError:
                return False
            return False

        if os.path.isfile(path):
            scan_file(path)
        else:
            for root, dirs, files in os.walk(path):
                dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
                for fn in sorted(files):
                    if scan_file(os.path.join(root, fn)):
                        return _clip("\n".join(hits))
        return _clip("\n".join(hits)) if hits else "No matches."
    except Exception as ex:
        return f"Error: {ex}"


@tool("FS: list, info, mkdir, move, delete.")
def fs_ops(
    action: typing.Literal["list", "info", "mkdir", "move", "delete"],
    path: str = ".",
    dest: str = "",
    max_items: int = 100,
) -> str:
    try:
        if action == "list":
            cap = max(1, int(max_items))
            items = [(n, os.path.isdir(os.path.join(path, n))) for n in os.listdir(path)]
            items.sort(key=lambda pair: (not pair[1], pair[0].lower()))
            lines = [f"{n}/" if is_dir else n for n, is_dir in items[:cap]]
            if len(items) > cap:
                lines.append(f"... (+{len(items) - cap} more)")
            return "\n".join(lines) or "(empty directory)"
        if action == "info":
            st = os.stat(path)
            mtime = datetime.datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")
            kind = "dir" if os.path.isdir(path) else "file"
            return f"path={path} | type={kind} | bytes={st.st_size} | modified={mtime}"
        if action == "mkdir":
            os.makedirs(path, exist_ok=True)
            return f"Created directory {path}."
        if action == "move":
            if not dest:
                return "Error: dest required for move."
            if not _confirm(f"Move '{path}' -> '{dest}'?"):
                return "Cancelled by user."
            os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
            shutil.move(path, dest)
            return f"Moved {path} -> {dest}."
        if action == "delete":
            if not _confirm(f"Delete '{path}'?"):
                return "Cancelled by user."
            if os.path.isdir(path) and not os.path.islink(path):
                shutil.rmtree(path)
            else:
                os.remove(path)
            return f"Deleted {path}."
        return "Error: invalid action."
    except Exception as ex:
        return f"Error: {ex}"


# Silent legacy aliases (zero schema cost)
def list_dir(path: str = ".", max_items: int = 100) -> str:
    return fs_ops("list", path=path, max_items=max_items)


def file_info(path: str) -> str:
    return fs_ops("info", path=path)


TOOL_REGISTRY["list_dir"] = list_dir
TOOL_REGISTRY["file_info"] = file_info


@tool("Run shell command (UTF-8).")
def run_cmd(command: str, timeout: int = 20, cwd: str = "") -> str:
    if not _confirm(f"Run: {command}"):
        return "Cancelled by user."
    t = max(1, min(int(timeout), 60))
    run_cwd = cwd or None
    if run_cwd and not os.path.isdir(run_cwd):
        return f"Error: cwd '{run_cwd}' is not a directory."
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    start = time.perf_counter()
    try:
        proc = subprocess.run(
            command,
            shell=True,
            cwd=run_cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=t,
        )
        elapsed = time.perf_counter() - start
        parts = []
        if proc.stdout:
            parts.append(proc.stdout.rstrip())
        if proc.stderr:
            parts.append(f"[stderr]\n{proc.stderr.rstrip()}")
        body = "\n".join(parts)
        return _clip(f"[exit {proc.returncode} | {elapsed:.2f}s]\n{body}", tail_ratio=0.45)
    except subprocess.TimeoutExpired:
        return f"Error: command timed out after {t}s."
    except Exception as ex:
        return f"Error: {ex}"


def _format_sig(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    args = [a.arg for a in node.args.posonlyargs + node.args.args]
    if node.args.vararg:
        args.append("*" + node.args.vararg.arg)
    if node.args.kwonlyargs:
        if not node.args.vararg:
            args.append("*")
        args.extend(a.arg for a in node.args.kwonlyargs)
    if node.args.kwarg:
        args.append("**" + node.args.kwarg.arg)
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    return f"{prefix} {node.name}({', '.join(args)})"


@tool("Python AST: outline, check, imports.")
def py_inspect(
    action: typing.Literal["outline", "check", "imports"],
    path: str = ".",
) -> str:
    try:
        if action == "check":
            targets: list[str] = []
            if os.path.isfile(path):
                targets.append(path)
            else:
                for root, dirs, files in os.walk(path):
                    dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
                    for fn in sorted(files):
                        if fn.endswith(".py"):
                            targets.append(os.path.join(root, fn))
            errs: list[str] = []
            for fp in targets:
                try:
                    with open(fp, "r", encoding="utf-8", errors="replace") as f:
                        ast.parse(f.read(), filename=fp)
                except SyntaxError as e:
                    errs.append(f"[{fp}:{e.lineno}] {e.msg}")
            if not targets:
                return "No .py files found."
            return _clip("\n".join(errs)) if errs else f"OK ({len(targets)} file(s) parsed cleanly)."

        abs_p = os.path.abspath(path)
        st = os.stat(abs_p)
        ckey = (action, abs_p)
        cached = _AST_CACHE.get(ckey)
        if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            return cached[2]

        with open(abs_p, "r", encoding="utf-8", errors="replace") as f:
            src = f.read()
        tree = ast.parse(src, filename=path)

        if action == "imports":
            mods: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    mods.update(a.name for a in node.names)
                elif isinstance(node, ast.ImportFrom):
                    mods.add(f"{'.' * node.level}{node.module or ''}")
            out = "\n".join(sorted(mods)) or "(no imports)"
            _AST_CACHE[ckey] = (st.st_mtime_ns, st.st_size, out)
            return out

        if action == "outline":
            lines: list[str] = []
            for node in tree.body:
                if isinstance(node, ast.ClassDef):
                    lines.append(f"L{node.lineno}-{node.end_lineno}: class {node.name}")
                    for item in node.body:
                        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            lines.append(f"  L{item.lineno}-{item.end_lineno}: {_format_sig(item)}")
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    lines.append(f"L{node.lineno}-{node.end_lineno}: {_format_sig(node)}")
            out = _clip("\n".join(lines)) if lines else "(no classes or functions)"
            _AST_CACHE[ckey] = (st.st_mtime_ns, st.st_size, out)
            return out

        return "Error: invalid action."
    except SyntaxError as e:
        return f"SyntaxError [{path}:{e.lineno}]: {e.msg}"
    except Exception as ex:
        return f"Error: {ex}"


@tool("Persistent k/v notes.")
def scratchpad(
    action: typing.Literal["get", "set", "delete", "list"],
    key: str = "",
    value: str = "",
) -> str:
    try:
        sp_path = _scratchpad_path()
        data: dict = {}
        if os.path.exists(sp_path):
            with open(sp_path, "r", encoding="utf-8") as f:
                raw = f.read().strip()
            if raw:
                try:
                    loaded = json.loads(raw)
                    data = loaded if isinstance(loaded, dict) else {}
                except json.JSONDecodeError:
                    return f"Error: scratchpad '{sp_path}' has invalid JSON."
        if action == "list":
            return "\n".join(f"{k}: {v}" for k, v in data.items()) or "(empty)"
        if not key:
            return "Error: key is required."
        if action == "get":
            return str(data.get(key, f"Key '{key}' not found."))
        if action == "set":
            data[key] = value
        elif action == "delete":
            data.pop(key, None)
        else:
            return "Error: invalid action."
        _atomic_write(sp_path, json.dumps(data, indent=2), newline="\n")
        return f"OK ({action} '{key}')."
    except Exception as ex:
        return f"Error: {ex}"


@tool("Enable tool pack (git, web, util, hw).")
def load_pack(pack: typing.Literal["git", "web", "util", "hw"]) -> str:
    global _PACKS_VERSION, _SCHEMA_CACHE
    available = list_packs()
    if pack not in available:
        return f"Error: unknown pack '{pack}'. Available: {', '.join(sorted(available))}"
    if pack not in _ACTIVE_PACKS:
        _ACTIVE_PACKS.add(pack)
        _PACKS_VERSION += 1
        _SCHEMA_CACHE = None
    return f"Loaded pack '{pack}': {', '.join(available[pack])}"


# ───────────────────── EXTRA PACKS (LAZY) ─────────────────────


@tool("Git: status, diff, log, restore.", pack="git")
def git_ops(
    action: typing.Literal["status", "diff", "log", "restore"],
    target: str = "",
    count: int = 10,
) -> str:
    try:
        if action == "status":
            cmd = ["git", "status", "-s", "-b"]
        elif action == "diff":
            cmd = ["git", "diff"] + (["--", target] if target else [])
        elif action == "log":
            n = max(1, min(int(count), 50))
            cmd = ["git", "log", f"-n{n}", "--oneline"]
        elif action == "restore":
            if not target:
                return "Error: target required for restore."
            if not _confirm(f"Discard changes in '{target}'?"):
                return "Cancelled by user."
            cmd = ["git", "restore", "--", target]
        else:
            return "Error: invalid action."
        proc = subprocess.run(
            cmd,
            shell=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        out = ((proc.stdout or "") + (f"\n[stderr]\n{proc.stderr}" if proc.stderr else "")).strip()
        return _clip(f"[git exit {proc.returncode}] {out}" if proc.returncode else (out or "(no output)"))
    except FileNotFoundError:
        return "Error: git not found on PATH."
    except Exception as ex:
        return f"Error: {ex}"


@tool("Fetch URL text/JSON (1MB cap).", pack="web")
def fetch_url(url: str) -> str:
    if not url.startswith(("http://", "https://")):
        return "Error: url must start with http:// or https://."
    try:
        with requests.get(url, timeout=10, stream=True, headers={"User-Agent": "AgiliCLI/1.0"}) as res:
            ctype = res.headers.get("Content-Type", "").lower()
            chunks: list[bytes] = []
            total = 0
            capped = False
            for chunk in res.iter_content(chunk_size=16_384):
                chunks.append(chunk)
                total += len(chunk)
                if total >= MAX_FETCH_BYTES:
                    capped = True
                    break
            raw = b"".join(chunks)
            if "charset=" in ctype and res.encoding:
                text = raw.decode(res.encoding, errors="replace")
            else:
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    text = raw.decode(res.encoding or "utf-8", errors="replace")
            if "html" in ctype or (not ctype and "<html" in text[:500].lower()):
                text = re.sub(r"<!--.*?-->", " ", text, flags=re.S)
                text = re.sub(r"<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", text, flags=re.S | re.I)
                text = re.sub(r"<[^>]+>", " ", text)
                text = html.unescape(text)
                text = re.sub(r"\s+", " ", text).strip()
            note = " [capped 1MB]" if capped else ""
            return _clip(f"[HTTP {res.status_code}{note}] {text}")
    except Exception as ex:
        return f"Error: {ex}"


@tool("OS, Python, cwd, time.", pack="util")
def sys_info() -> str:
    return (
        f"os={platform.system()} {platform.release()} | "
        f"python={platform.python_version()} | "
        f"cwd={os.getcwd()} | "
        f"time={datetime.datetime.now().isoformat(timespec='seconds')}"
    )


_OPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod, ast.Pow: operator.pow,
    ast.USub: operator.neg, ast.UAdd: operator.pos,
}
_FUNCS = {
    "sqrt": math.sqrt, "log": math.log, "log10": math.log10, "exp": math.exp,
    "sin": math.sin, "cos": math.cos, "tan": math.tan, "abs": abs, "round": round,
    "min": min, "max": max, "floor": math.floor, "ceil": math.ceil,
}
_CONSTS = {"pi": math.pi, "e": math.e}


def _eval_node(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.Name) and node.id in _CONSTS:
        return _CONSTS[node.id]
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval_node(node.operand))
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        left, right = _eval_node(node.left), _eval_node(node.right)
        if isinstance(node.op, ast.Pow):
            if abs(right) > 1000 or (left != 0 and right * math.log10(abs(left)) > 1000):
                raise ValueError("Power result too large.")
        return _OPS[type(node.op)](left, right)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS and not node.keywords:
        return _FUNCS[node.func.id](*[_eval_node(a) for a in node.args])
    raise ValueError("Unsupported expression.")


@tool("Safe math evaluator.", pack="util")
def calc(expression: str) -> str:
    try:
        return str(_eval_node(ast.parse(expression, mode="eval").body))
    except Exception as ex:
        return f"Error: {ex}"


@tool("Capture screen/region JPEG for VLM.", pack="util")
def capture_screen(
    monitor: int = 1,
    region: str = "",
    max_width: int = 1280,
    quality: int = 75,
) -> str:
    from models import is_vision_model

    active_model = str(get_setting().get("model", ""))
    if not is_vision_model(active_model):
        return (
            f"Error: active model '{active_model}' is text-only (vision=no). "
            "Switch to a VLM (e.g. qwen/qwen4-35b-a3b or nvidia/nemotron-3.5-super-vl-120b-a12b) first."
        )
    target_desc = f"region '{region}'" if region.strip() else f"monitor {monitor}"
    if not _confirm(f"Capture screenshot ({target_desc}) for visual verification?"):
        return "Cancelled by user."
    try:
        import mss
        from PIL import Image

        with mss.mss() as sct:
            if region.strip():
                parts = [int(p.strip()) for p in region.split(",")]
                if len(parts) != 4:
                    return "Error: region must be 'x,y,width,height'."
                rx, ry, rw, rh = parts
                if rw <= 0 or rh <= 0:
                    return "Error: region width and height must be > 0."
                box = {"left": rx, "top": ry, "width": rw, "height": rh}
            else:
                idx = max(0, min(int(monitor), len(sct.monitors) - 1))
                box = sct.monitors[idx]
            shot = sct.grab(box)
            img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

        mw = max(320, min(int(max_width), 1920))
        if img.width > mw or img.height > mw:
            img.thumbnail((mw, mw), Image.Resampling.LANCZOS)
        q = max(35, min(int(quality), 92))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=q, optimize=True)
        raw_bytes = buf.getvalue()
        b64 = base64.b64encode(raw_bytes).decode("ascii")
        label = f"screenshot {img.width}x{img.height} ({target_desc})"
        queue_pending_image(label, "image/jpeg", b64)
        return f"Captured {label}, {round(len(raw_bytes) / 1024, 1)} KB JPEG (attached for inspection)."
    except ImportError as ex:
        return f"Error: missing imaging library ({ex}). Install mss and Pillow."
    except Exception as ex:
        return f"Error: {ex}"


def _run_proc(cmd: list[str], timeout: int = 15, extra_env: dict[str, str] | None = None) -> str:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    if extra_env:
        env.update(extra_env)
    proc = subprocess.run(
        cmd,
        shell=False,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    out = ((proc.stdout or "") + (f"\n[stderr]\n{proc.stderr}" if proc.stderr else "")).strip()
    if proc.returncode:
        return _clip(f"[exit {proc.returncode}] {out}" if out else f"[exit {proc.returncode}]")
    return _clip(out or "(no output)")


def _run_ps(script: str, timeout: int = 15, extra_env: dict[str, str] | None = None) -> str:
    if platform.system() != "Windows":
        return "Error: hw pack currently supports Windows only."
    full = "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; " + script
    return _run_proc(
        ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", full],
        timeout=timeout,
        extra_env=extra_env,
    )


def _win_fast_summary() -> str | None:
    if platform.system() != "Windows":
        return None
    try:
        import ctypes
        import winreg

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        class SYSTEM_POWER_STATUS(ctypes.Structure):
            _fields_ = [
                ("ACLineStatus", ctypes.c_byte),
                ("BatteryFlag", ctypes.c_byte),
                ("BatteryLifePercent", ctypes.c_byte),
                ("SystemStatusFlag", ctypes.c_byte),
                ("BatteryLifeTime", ctypes.c_ulong),
                ("BatteryFullLifeTime", ctypes.c_ulong),
            ]

        k32 = ctypes.windll.kernel32
        mem = MEMORYSTATUSEX(dwLength=ctypes.sizeof(MEMORYSTATUSEX))
        k32.GlobalMemoryStatusEx(ctypes.byref(mem))
        tot_gb = round(mem.ullTotalPhys / (1024 ** 3), 1)
        free_gb = round(mem.ullAvailPhys / (1024 ** 3), 1)

        cpu_name = platform.processor() or "Unknown CPU"
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                cpu_name = str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).strip()
        except OSError:
            pass

        os_name = f"Windows {platform.release()} ({platform.version()})"
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as k:
                prod = str(winreg.QueryValueEx(k, "ProductName")[0])
                build = int(winreg.QueryValueEx(k, "CurrentBuildNumber")[0])
                if build >= 22000 and "Windows 10" in prod:
                    prod = prod.replace("Windows 10", "Windows 11")
                os_name = f"{prod} (build {build})"
        except (OSError, ValueError):
            pass

        gpus: list[str] = []
        try:
            base = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as root:
                for i in range(16):
                    try:
                        sub = winreg.EnumKey(root, i)
                    except OSError:
                        break
                    if not sub.isdigit():
                        continue
                    try:
                        with winreg.OpenKey(root, sub) as gk:
                            desc = str(winreg.QueryValueEx(gk, "DriverDesc")[0]).strip()
                            if desc and desc not in gpus:
                                gpus.append(desc)
                    except OSError:
                        pass
        except OSError:
            pass

        lines = [
            f"OS: {os_name}",
            f"CPU: {cpu_name} ({os.cpu_count() or '?'} logical)",
            f"RAM: {free_gb} GB free / {tot_gb} GB total ({mem.dwMemoryLoad}% used)",
            f"GPU: {'; '.join(gpus) if gpus else '(unknown)'}",
        ]
        pwr = SYSTEM_POWER_STATUS()
        if k32.GetSystemPowerStatus(ctypes.byref(pwr)) and pwr.BatteryFlag != 128 and pwr.BatteryLifePercent <= 100:
            ac = "AC" if pwr.ACLineStatus == 1 else "Battery"
            lines.append(f"Battery: {pwr.BatteryLifePercent}% ({ac})")
        return "\n".join(lines)
    except Exception:
        return None


@tool("Hardware/USB/COM/driver inspection.", pack="hw")
def hw_info(
    category: typing.Literal["summary", "usb", "serial", "battery", "gpu", "disk", "drivers", "network"] = "summary",
    filter: str = "",
) -> str:
    try:
        extra_env = {"AGILI_FILTER": filter.strip()} if filter.strip() else None
        if category == "summary":
            fast = _win_fast_summary()
            if fast:
                return fast
            ps = (
                "$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1 Name, NumberOfCores, NumberOfLogicalProcessors; "
                "$cs = Get-CimInstance Win32_ComputerSystem | Select-Object TotalPhysicalMemory; "
                "$os = Get-CimInstance Win32_OperatingSystem | Select-Object Caption, FreePhysicalMemory; "
                "$gpu = (Get-CimInstance Win32_VideoController | ForEach-Object { $_.Name }) -join '; '; "
                "$bat = Get-CimInstance Win32_Battery | Select-Object -First 1 EstimatedChargeRemaining, BatteryStatus; "
                "$totGb = [math]::Round($cs.TotalPhysicalMemory / 1GB, 1); "
                "$freeGb = [math]::Round($os.FreePhysicalMemory / 1MB, 1); "
                "Write-Output \"OS: $($os.Caption)\"; "
                "Write-Output \"CPU: $($cpu.Name) ($($cpu.NumberOfCores)C/$($cpu.NumberOfLogicalProcessors)T)\"; "
                "Write-Output \"RAM: $freeGb GB free / $totGb GB total\"; "
                "Write-Output \"GPU: $gpu\"; "
                "if ($bat) { Write-Output \"Battery: $($bat.EstimatedChargeRemaining)% (status=$($bat.BatteryStatus))\" }"
            )
            return _run_ps(ps)
        if category == "usb":
            ps = (
                "$f = $env:AGILI_FILTER; "
                "$devs = Get-PnpDevice -PresentOnly | Where-Object { $_.InstanceId -like 'USB*' -or $_.Class -in @('USB','HIDClass','Bluetooth','Ports','DiskDrive') }; "
                "if ($f) { $devs = $devs | Where-Object { $_.FriendlyName -like \"*$f*\" -or $_.InstanceId -like \"*$f*\" -or $_.Class -like \"*$f*\" } }; "
                "$devs | Select-Object Status, Class, FriendlyName, InstanceId | Format-Table -AutoSize | Out-String -Width 240; "
                "$vols = Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=2' | Select-Object DeviceID, VolumeName, @{N='GB';E={[math]::Round($_.Size/1GB,2)}}; "
                "if ($vols) { Write-Output '--- Removable USB Drives ---'; $vols | Format-Table -AutoSize | Out-String -Width 160 }"
            )
            return _run_ps(ps, extra_env=extra_env)
        if category == "serial":
            ps = (
                "$ports = Get-CimInstance Win32_SerialPort | Select-Object DeviceID, Name, Description, PNPDeviceID; "
                "if ($ports) { $ports | Format-Table -AutoSize | Out-String -Width 240 } "
                "else { "
                "$reg = Get-ItemProperty 'HKLM:\\HARDWARE\\DEVICEMAP\\SERIALCOMM' -ErrorAction SilentlyContinue; "
                "if ($reg) { $reg.PSObject.Properties | Where-Object { $_.Name -notlike 'PS*' } | ForEach-Object { \"$($_.Value): $($_.Name)\" } } "
                "else { Write-Output '(no active serial/COM ports found)' } }"
            )
            return _run_ps(ps)
        if category == "battery":
            ps = (
                "$b = Get-CimInstance Win32_Battery | Select-Object Name, EstimatedChargeRemaining, BatteryStatus, EstimatedRunTime; "
                "if ($b) { $b | Format-List | Out-String } else { Write-Output '(no battery detected)' }"
            )
            return _run_ps(ps)
        if category == "gpu":
            ps = (
                "Get-CimInstance Win32_VideoController | "
                "Select-Object Name, DriverVersion, Status, @{N='VRAM_GB';E={[math]::Round($_.AdapterRAM/1GB,2)}}, CurrentHorizontalResolution, CurrentVerticalResolution | "
                "Format-List | Out-String"
            )
            return _run_ps(ps)
        if category == "disk":
            ps = (
                "Get-CimInstance Win32_DiskDrive | Select-Object Index, Model, InterfaceType, @{N='GB';E={[math]::Round($_.Size/1GB,1)}} | Format-Table -AutoSize | Out-String -Width 200; "
                "Get-CimInstance Win32_LogicalDisk | Select-Object DeviceID, DriveType, VolumeName, @{N='FreeGB';E={[math]::Round($_.FreeSpace/1GB,1)}}, @{N='TotalGB';E={[math]::Round($_.Size/1GB,1)}} | Format-Table -AutoSize | Out-String -Width 200"
            )
            return _run_ps(ps)
        if category == "drivers":
            ps = (
                "$f = $env:AGILI_FILTER; "
                "$d = Get-CimInstance Win32_PnPSignedDriver | Where-Object { $_.DeviceName }; "
                "if ($f) { $d = $d | Where-Object { $_.DeviceName -like \"*$f*\" -or $_.DriverVersion -like \"*$f*\" } }; "
                "$d | Select-Object -First 60 DeviceName, DriverVersion, Manufacturer, DeviceClass | Format-Table -AutoSize | Out-String -Width 240"
            )
            return _run_ps(ps, extra_env=extra_env)
        if category == "network":
            ps = (
                "$f = $env:AGILI_FILTER; "
                "$n = Get-NetAdapter; "
                "if ($f) { $n = $n | Where-Object { $_.Name -like \"*$f*\" -or $_.InterfaceDescription -like \"*$f*\" } }; "
                "$n | Select-Object Name, InterfaceDescription, Status, LinkSpeed, MacAddress | Format-Table -AutoSize | Out-String -Width 240"
            )
            return _run_ps(ps, extra_env=extra_env)
        return "Error: invalid category."
    except Exception as ex:
        return f"Error: {ex}"


@tool("USB eject or PnP device enable/disable.", pack="hw")
def hw_control(
    action: typing.Literal["eject_usb", "enable_device", "disable_device"],
    target: str,
) -> str:
    if platform.system() != "Windows":
        return "Error: hw pack currently supports Windows only."
    t = target.strip()
    if not t:
        return "Error: target is required."
    try:
        if action == "eject_usb":
            m = re.fullmatch(r"([A-Za-z]):?", t)
            if not m:
                return "Error: target for eject_usb must be a drive letter like 'E:'."
            drive = m.group(1).upper() + ":"
            if not _confirm(f"Safely eject USB drive '{drive}'?"):
                return "Cancelled by user."
            ps = (
                "$d = $env:AGILI_DRIVE; "
                "$disk = Get-CimInstance Win32_LogicalDisk -Filter \"DeviceID='$d'\"; "
                "if (-not $disk) { Write-Output \"Error: Drive $d not found.\"; exit 1 }; "
                "if ($disk.DriveType -ne 2) { Write-Output \"Error: Drive $d is not a removable USB drive (DriveType=$($disk.DriveType)).\"; exit 1 }; "
                "$sh = New-Object -ComObject Shell.Application; "
                "$item = $sh.Namespace(17).ParseName($d); "
                "if (-not $item) { Write-Output \"Error: Could not access $d in Shell.\"; exit 1 }; "
                "$item.InvokeVerb('Eject'); "
                "Write-Output \"Eject requested for $d.\""
            )
            return _run_ps(ps, extra_env={"AGILI_DRIVE": drive})

        if action in ("enable_device", "disable_device"):
            verb = "Enable" if action == "enable_device" else "Disable"
            flag = "/enable-device" if action == "enable_device" else "/disable-device"
            if not _confirm(f"{verb} PnP device '{t}'?"):
                return "Cancelled by user."
            out = _run_proc(["pnputil", flag, t], timeout=15)
            if "[exit " in out and ("access" in out.lower() or "elevat" in out.lower() or "administrator" in out.lower()):
                out += "\nNote: Windows requires running AgiliCLI as Administrator to enable/disable PnP devices."
            return out

        return "Error: invalid action."
    except Exception as ex:
        return f"Error: {ex}"


@tool("Wi-Fi status, scan, profiles, connect/disconnect.", pack="hw")
def wifi_ops(
    action: typing.Literal["status", "scan", "profiles", "connect", "disconnect"],
    profile: str = "",
) -> str:
    if platform.system() != "Windows":
        return "Error: wifi_ops currently supports Windows only."
    try:
        if action == "status":
            return _run_proc(["netsh", "wlan", "show", "interfaces"])
        if action == "scan":
            return _run_proc(["netsh", "wlan", "show", "networks", "mode=bssid"])
        if action == "profiles":
            return _run_proc(["netsh", "wlan", "show", "profiles"])
        if action == "connect":
            p = profile.strip()
            if not p:
                return "Error: profile name is required for connect."
            if not _confirm(f"Connect Wi-Fi to profile '{p}'?"):
                return "Cancelled by user."
            return _run_proc(["netsh", "wlan", "connect", f"name={p}"])
        if action == "disconnect":
            if not _confirm("Disconnect current Wi-Fi connection?"):
                return "Cancelled by user."
            return _run_proc(["netsh", "wlan", "disconnect"])
        return "Error: invalid action."
    except Exception as ex:
        return f"Error: {ex}"


@tool("Serial/COM port list, read, send.", pack="hw")
def serial_ops(
    action: typing.Literal["list", "read", "send"],
    port: str = "",
    baud: int = 9600,
    data: str = "",
    timeout_ms: int = 1000,
) -> str:
    if platform.system() != "Windows":
        return "Error: serial_ops currently supports Windows only."
    try:
        if action == "list":
            return hw_info("serial")
        p = port.strip().upper()
        if not re.fullmatch(r"COM\d+", p):
            return "Error: port must be like 'COM3'."
        b = max(300, min(int(baud), 921600))
        tms = max(100, min(int(timeout_ms), 5000))
        if action == "send":
            if not data:
                return "Error: data is required for send."
            if not _confirm(f"Send {len(data)} char(s) to {p} @ {b} baud?"):
                return "Cancelled by user."
        ps = (
            "$sp = New-Object System.IO.Ports.SerialPort $env:AGILI_COM, ([int]$env:AGILI_BAUD), 'None', 8, 'One'; "
            "$sp.ReadTimeout = [int]$env:AGILI_TIMEOUT; "
            "$sp.WriteTimeout = [int]$env:AGILI_TIMEOUT; "
            "try { "
            "$sp.Open(); "
            "if ($env:AGILI_SER_ACT -eq 'send') { $sp.WriteLine($env:AGILI_SER_DATA); Start-Sleep -Milliseconds 150 }; "
            "$buf = ''; "
            "$sw = [System.Diagnostics.Stopwatch]::StartNew(); "
            "while ($sw.ElapsedMilliseconds -lt [int]$env:AGILI_TIMEOUT) { "
            "  if ($sp.BytesToRead -gt 0) { $buf += $sp.ReadExisting(); Start-Sleep -Milliseconds 40 } "
            "  elseif ($buf.Length -gt 0) { break } "
            "  else { Start-Sleep -Milliseconds 50 } "
            "}; "
            "if ($buf.Length -gt 0) { Write-Output $buf } else { Write-Output '(ok, no bytes received)' } "
            "} finally { if ($sp.IsOpen) { $sp.Close() }; $sp.Dispose() }"
        )
        return _run_ps(
            ps,
            timeout=max(10, tms // 1000 + 8),
            extra_env={
                "AGILI_COM": p,
                "AGILI_BAUD": str(b),
                "AGILI_TIMEOUT": str(tms),
                "AGILI_SER_ACT": action,
                "AGILI_SER_DATA": data,
            },
        )
    except Exception as ex:
        return f"Error: {ex}"


TOOL_SCHEMAS = get_schemas(("core",))


def dispatch(name: str, raw_args: str | dict, registry: dict = TOOL_REGISTRY) -> str:
    fn = registry.get(name)
    if not fn:
        return f"Error: unknown tool '{name}'."
    try:
        if isinstance(raw_args, str):
            args = json.loads(raw_args) if raw_args.strip() else {}
        else:
            args = raw_args or {}
        if not isinstance(args, dict):
            return f"Error: arguments for '{name}' must be a JSON object."
        return _clip(str(fn(**args)))
    except TypeError as ex:
        return f"Error calling '{name}': {ex} | Expected: {inspect.signature(fn)}"
    except json.JSONDecodeError as ex:
        return f"Error: invalid JSON args for '{name}': {ex}"
    except Exception as ex:
        return f"Error running '{name}': {ex}"