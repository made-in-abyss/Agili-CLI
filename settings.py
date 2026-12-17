import json
import os
SETTING_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "setting.json")
DEFAULTS = {
    "model": "qwen/qwen4-35b-a3b",
    "api_url": "https://integrate.api.nvidia.com/v1/chat/completions",
    "env_key": "NVIDIA_KEY",
    "stream": False,
    "thinking": True,
    "animation":True,
    "allow_all":False,
    "auto_coninue": False,
    "show_thinking": True,
    "timeout_connect": 45,
    "timeout_read": 200,
    "chat": {"tier": 1, "max_steps": 12},
    "context": {"max_len": 30000, "compact_recent_keep": 2},
    "output": {"max_out": 10000},
    "scratchpad": {"path": ".agili_notes.json"},
    "commands": ["/quit", "/model", "/thinking"],
}
SETTING = DEFAULTS

def _merge(base, override):
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out

try:
    with open(SETTING_PATH, encoding="utf-8") as f:
        SETTING = _merge(DEFAULTS, json.load(f))
except FileNotFoundError:
    SETTING = dict(DEFAULTS)
except (json.JSONDecodeError, OSError):
    SETTING = dict(DEFAULTS)

def get_setting():
    global SETTING
    return SETTING

def save_setting(**updates):
    global SETTING
    SETTING = _merge(SETTING, updates)
    with open(SETTING_PATH, "w", encoding="utf-8") as f:
        json.dump(SETTING, f, indent=2)
    return SETTING