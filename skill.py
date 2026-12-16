import os
import re

SKILL_DIR = "skills"

# Seeded automatically if ./skills/ is empty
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


def _safe_name(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "", name.strip().lower())


def ensure_skill_dir() -> None:
    os.makedirs(SKILL_DIR, exist_ok=True)
    if not any(f.endswith(".md") for f in os.listdir(SKILL_DIR)):
        for name, text in DEFAULT_SKILLS.items():
            with open(os.path.join(SKILL_DIR, f"{name}.md"), "w", encoding="utf-8") as f:
                f.write(text)


def _parse_skill(filepath: str) -> tuple[str, str]:
    """Heuristic parser: reads 'description:' line above '---', falls back to line 1."""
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
    return desc, body.strip()


def skill_index() -> str:
    """Compact menu to append to your system prompt (cheap in tokens)."""
    ensure_skill_dir()
    lines = ["Available skills (call `load_skill` before following one):"]
    for fn in sorted(os.listdir(SKILL_DIR)):
        if fn.endswith(".md"):
            name = fn[:-3]
            desc, _ = _parse_skill(os.path.join(SKILL_DIR, fn))
            lines.append(f"- {name}: {desc}")
    return "\n".join(lines)


# --- Skill tools exposed to the model ---

def list_skills() -> str:
    return skill_index()


def load_skill(name: str) -> str:
    ensure_skill_dir()
    key = _safe_name(name)
    path = os.path.join(SKILL_DIR, f"{key}.md")
    if not os.path.exists(path):
        return f"Error: skill '{key}' not found. Call list_skills to see options."
    desc, body = _parse_skill(path)
    return f"<SKILL name=\"{key}\">\nDescription: {desc}\n\n{body}\n</SKILL>"


def save_skill(name: str, description: str, instructions: str) -> str:
    ensure_skill_dir()
    key = _safe_name(name)
    if not key:
        return "Error: invalid skill name."
    ans = input(f"\n[CONFIRM] Save skill '{key}' to {SKILL_DIR}/{key}.md? (y/N): ").strip().lower()
    if ans not in ("y", "yes"):
        return "Cancelled by user."
    path = os.path.join(SKILL_DIR, f"{key}.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"description: {description.strip()}\n---\n{instructions.strip()}\n")
    return f"Saved skill '{key}'."


SKILL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "list_skills",
            "description": "List all available local skill playbooks.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "load_skill",
            "description": "Load the full instructions for a named skill playbook.",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_skill",
            "description": "Create or update a reusable skill playbook (requires confirmation).",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "description": {"type": "string"},
                    "instructions": {"type": "string"},
                },
                "required": ["name", "description", "instructions"],
            },
        },
    },
]

SKILL_REGISTRY = {
    "list_skills": list_skills,
    "load_skill": load_skill,
    "save_skill": save_skill,
}