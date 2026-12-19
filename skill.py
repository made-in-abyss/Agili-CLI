import os
import re
import typing

from tool import _confirm

SKILL_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "skills")
DEFAULT_SKILLS = {
    "code_review": (
        "description: Audit code for bugs, edge cases, and maintainability.\n"
        "---\n"
        "1. Read the target file(s) with `read_file` before commenting.\n"
        "2. Prioritize runtime bugs, edge cases, and resource leaks over style nits.\n"
        "3. Report each issue as: [file:line] problem -> minimal fix.\n"
    ),
    "debug_loop": (
        "description: Systematic root-cause debugging for failing scripts.\n"
        "---\n"
        "1. Reproduce the failure or inspect the exact traceback.\n"
        "2. Read only the relevant slice of the failing file.\n"
        "3. Form one falsifiable hypothesis before proposing an edit.\n"
        "4. After editing with `edit_file`, re-run via `run_cmd` to verify.\n"
    ),
}

_SKILL_FILE_CACHE: dict[str, tuple[int, int, str, str]] = {}  # path -> (mtime_ns, size, desc, body)
_INDEX_CACHE: tuple[tuple, str] | None = None
_DIR_ENSURED = False


def _safe_name(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "", name.strip().lower())


def invalidate_skill_cache() -> None:
    global _INDEX_CACHE
    _INDEX_CACHE = None


def ensure_skill_dir() -> None:
    global _DIR_ENSURED
    if _DIR_ENSURED and os.path.isdir(SKILL_DIR):
        return
    os.makedirs(SKILL_DIR, exist_ok=True)
    if not any(f.endswith(".md") and f.lower() != "readme.md" for f in os.listdir(SKILL_DIR)):
        for name, text in DEFAULT_SKILLS.items():
            with open(os.path.join(SKILL_DIR, f"{name}.md"), "w", encoding="utf-8") as f:
                f.write(text)
    _DIR_ENSURED = True


def _parse_skill(filepath: str) -> tuple[str, str]:
    """Cached skill parser: reads 'description:' line above '---', falls back to line 1."""
    st = os.stat(filepath)
    cached = _SKILL_FILE_CACHE.get(filepath)
    if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2], cached[3]

    with open(filepath, "r", encoding="utf-8", errors="replace") as f:
        raw = f.read().strip()

    desc = ""
    body = raw
    if "---" in raw:
        head, body = raw.split("---", 1)
        for line in head.splitlines():
            if line.lower().startswith("description:"):
                desc = line.split(":", 1)[1].strip()
                break
    if not desc:
        desc = raw.splitlines()[0][:80] if raw else "No description"
    body = body.strip()
    _SKILL_FILE_CACHE[filepath] = (st.st_mtime_ns, st.st_size, desc, body)
    return desc, body


def skill_index() -> str:
    """Ultra-compact cached skill menu for the system prompt."""
    global _INDEX_CACHE
    ensure_skill_dir()
    entries: list[tuple[str, str, int, int]] = []
    with os.scandir(SKILL_DIR) as it:
        for de in it:
            fn = de.name
            if fn.endswith(".md") and fn.lower() != "readme.md" and de.is_file():
                st = de.stat()
                entries.append((fn, de.path, st.st_mtime_ns, st.st_size))
    entries.sort(key=lambda e: e[0])
    sig = tuple((e[0], e[2], e[3]) for e in entries)
    if _INDEX_CACHE is not None and _INDEX_CACHE[0] == sig:
        return _INDEX_CACHE[1]

    lines = ["Skills (REQUIRED: load matching skill(s) BEFORE acting; batch with your first tool calls):"]
    for fn, path, _, _ in entries:
        name = fn[:-3]
        desc, _ = _parse_skill(path)
        short = desc if len(desc) <= 84 else desc[:81].rstrip() + "..."
        lines.append(f"- {name}: {short}")
    out = "\n".join(lines)
    _INDEX_CACHE = (sig, out)
    return out


def list_skills() -> str:
    return skill_index()


def load_skill(name: str) -> str:
    ensure_skill_dir()
    key = _safe_name(name)
    path = os.path.join(SKILL_DIR, f"{key}.md")
    if not os.path.exists(path):
        return f"Error: skill '{key}' not found. Call skill(action='list') to see options."
    desc, body = _parse_skill(path)
    return f"<SKILL name=\"{key}\">\nDescription: {desc}\n\n{body}\n</SKILL>"


def save_skill(name: str, description: str, instructions: str) -> str:
    ensure_skill_dir()
    key = _safe_name(name)
    if not key:
        return "Error: invalid skill name."
    if not _confirm(f"Save skill '{key}' to skills/{key}.md?"):
        return "Cancelled by user."
    path = os.path.join(SKILL_DIR, f"{key}.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"description: {description.strip()}\n---\n{instructions.strip()}\n")
    _SKILL_FILE_CACHE.pop(path, None)
    invalidate_skill_cache()
    return f"Saved skill '{key}'."


def skill_tool(
    action: typing.Literal["list", "load", "save"],
    name: str = "",
    description: str = "",
    instructions: str = "",
) -> str:
    if action == "list":
        return list_skills()
    if action == "load":
        if not name.strip():
            return "Error: name is required for load."
        return load_skill(name)
    if action == "save":
        if not name.strip() or not instructions.strip():
            return "Error: name and instructions are required for save."
        return save_skill(name, description or name, instructions)
    return "Error: invalid action."


# Single grouped schema (~3x smaller than 3 separate schemas); legacy names remain in SKILL_REGISTRY.
SKILL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "skill",
            "description": "Local skill playbooks: list, load, or save.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "load", "save"]},
                    "name": {"type": "string"},
                    "description": {"type": "string"},
                    "instructions": {"type": "string"},
                },
                "required": ["action"],
            },
        },
    },
]

SKILL_REGISTRY = {
    "skill": skill_tool,
    # Zero-schema-cost legacy aliases
    "list_skills": list_skills,
    "load_skill": load_skill,
    "save_skill": save_skill,
}
