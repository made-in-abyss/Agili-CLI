import copy
import json
import os

SETTING_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "setting.json")
DEFAULTS = {
    "model": "qwen/qwen4-35b-a3b",
    "api_url": "https://integrate.api.nvidia.com/v1/chat/completions",
    "env_key": "NVIDIA_KEY",
    "stream": False,
    "thinking": True,
    "animation": True,
    "allow_all": False,
    "auto_continue": False,
    "show_thinking": True,
    "timeout_connect": 60,
    "timeout_read": 500,
    "chat": {"tier": 1, "max_steps": 12, "max_continuations": 10, "progress_interval":60},
    "context": {"max_len": 50000, "compact_recent_keep": 2},
    "output": {"max_out": 15000},
    "scratchpad": {"path": ".agili_notes.json"},
    "commands": [
        "/help",
        "/model",
        "/models",
        "/mcp",
        "/set",
        "/config",
        "/thinking",
        "/show_thinking",
        "/animation",
        "/allow_all",
        "/auto_continue",
        "/clear",
        "/save_chat",
        "/load_chat",
        "/reset_settings",
        "/quit",
    ],
}

SETTING_SPECS: dict[str, tuple[type, str]] = {
    "model": (str, "Active model ID (use /model to browse NVIDIA models)"),
    "api_url": (str, "OpenAI-compatible chat completions endpoint URL"),
    "env_key": (str, "Environment variable name holding the API key"),
    "stream": (bool, "Stream model tokens live (true/false)"),
    "thinking": (bool, "Enable model reasoning/thinking mode (true/false)"),
    "animation": (bool, "Show spinner animation while waiting (true/false)"),
    "allow_all": (bool, "Skip confirmation prompts for writes/commands (true/false)"),
    "auto_continue": (bool, "Auto-continue on length/empty/max_steps (true/false)"),
    "show_thinking": (bool, "Display model reasoning block above replies (true/false)"),
    "timeout_connect": (int, "HTTP connect timeout in seconds (>=1)"),
    "timeout_read": (int, "HTTP read timeout in seconds (>=1)"),
    "chat.tier": (int, "Chat tier setting"),
    "chat.max_steps": (int, "Max tool-calling steps per turn (>=1)"),
    "chat.max_continuations": (int, "Max auto-continue rounds when enabled (>=0)"),
    "context.max_len": (int, "Character threshold before auto-compaction (>=1000)"),
    "context.compact_recent_keep": (int, "Recent non-tool messages preserved on compact (>=0)"),
    "output.max_out": (int, "Max characters per tool output (>=200)"),
    "scratchpad.path": (str, "File path for persistent scratchpad notes"),
    "commands": (list, "Comma-separated slash commands list"),
}

SETTING = copy.deepcopy(DEFAULTS)


def _merge(base, override):
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


try:
    with open(SETTING_PATH, encoding="utf-8") as f:
        SETTING = _merge(DEFAULTS, json.load(f))
except FileNotFoundError:
    SETTING = copy.deepcopy(DEFAULTS)
except (json.JSONDecodeError, OSError):
    SETTING = copy.deepcopy(DEFAULTS)


def get_setting():
    global SETTING
    return SETTING


def save_setting(**updates):
    global SETTING
    SETTING = _merge(SETTING, updates)
    with open(SETTING_PATH, "w", encoding="utf-8") as f:
        json.dump(SETTING, f, indent=2)
    return SETTING


def reset_settings():
    global SETTING
    SETTING = copy.deepcopy(DEFAULTS)
    with open(SETTING_PATH, "w", encoding="utf-8") as f:
        json.dump(SETTING, f, indent=2)
    return SETTING


def flat_settings(cfg: dict | None = None, prefix: str = "") -> dict[str, object]:
    """Flatten nested settings dict using dot-notation keys."""
    src = SETTING if cfg is None else cfg
    out: dict[str, object] = {}
    for k, v in src.items():
        key = f"{prefix}.{k}" if prefix else k
        if isinstance(v, dict):
            out.update(flat_settings(v, key))
        else:
            out[key] = v
    return out


def get_setting_value(key: str):
    parts = key.split(".")
    cur = SETTING
    for p in parts:
        if not isinstance(cur, dict) or p not in cur:
            raise KeyError(key)
        cur = cur[p]
    return cur


def _parse_bool(raw: str) -> bool:
    v = raw.strip().lower()
    if v in ("true", "1", "yes", "on", "y"):
        return True
    if v in ("false", "0", "no", "off", "n"):
        return False
    raise ValueError(f"Expected boolean (true/false/on/off/1/0), got '{raw}'")


def set_setting_value(key: str, raw_value: str):
    """Validate, coerce, update, and persist any setting by flat or dotted key."""
    key = key.strip()
    if key not in SETTING_SPECS:
        # Check if key exists dynamically in SETTING
        try:
            cur = get_setting_value(key)
            expected_type = type(cur)
        except KeyError:
            raise KeyError(f"Unknown setting '{key}'.")
    else:
        expected_type = SETTING_SPECS[key][0]

    val_str = raw_value.strip()
    if expected_type is bool:
        parsed = _parse_bool(val_str)
    elif expected_type is int:
        parsed = int(val_str)
        if key in ("timeout_connect", "timeout_read", "chat.max_steps") and parsed < 1:
            raise ValueError(f"'{key}' must be >= 1")
        if key == "context.max_len" and parsed < 1000:
            raise ValueError("'context.max_len' must be >= 1000")
        if key == "context.compact_recent_keep" and parsed < 0:
            raise ValueError("'context.compact_recent_keep' must be >= 0")
        if key == "chat.max_continuations" and parsed < 0:
            raise ValueError("'chat.max_continuations' must be >= 0")
        if key == "output.max_out" and parsed < 200:
            raise ValueError("'output.max_out' must be >= 200")
    elif expected_type is list:
        if val_str.startswith("["):
            loaded = json.loads(val_str)
            if not isinstance(loaded, list):
                raise ValueError("Expected JSON list or comma-separated items")
            parsed = loaded
        else:
            parsed = [item.strip() for item in val_str.split(",") if item.strip()]
    else:
        if len(val_str) >= 2 and val_str[0] == val_str[-1] and val_str[0] in ('"', "'"):
            val_str = val_str[1:-1]
        if not val_str:
            raise ValueError(f"'{key}' cannot be empty")
        parsed = val_str

    # Build nested update dict
    parts = key.split(".")
    nested = parsed
    for p in reversed(parts):
        nested = {p: nested}
    save_setting(**nested)
    return parsed
