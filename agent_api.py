from concurrent.futures import ThreadPoolExecutor
import json
import os
import sys
import threading
import time
import typing

import requests
from dotenv import load_dotenv
from requests.adapters import HTTPAdapter

from mcp_client import MCP_REGISTRY, MCP_SCHEMAS, mcp_manager
from models import resolve_model
from settings import get_setting
from skill import SKILL_REGISTRY, SKILL_SCHEMAS, skill_index
from tool import TOOL_REGISTRY, TOOL_SCHEMAS, dispatch, get_schemas, is_parallel_safe

_APP_ENV = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
if os.path.exists(_APP_ENV):
    load_dotenv(_APP_ENV, override=True)
load_dotenv(override=True)

# No spawn_agent inside minion -> strictly no recursion.
_AGENT_TOOL_REGISTRY = {**TOOL_REGISTRY, **SKILL_REGISTRY, **MCP_REGISTRY}

# Enforce max 2 active LLMs total (1 parent + 1 minion at a time).
_MINION_SEM = threading.Semaphore(1)

_HTTP_SESSION = requests.Session()
_ADAPTER = HTTPAdapter(pool_connections=2, pool_maxsize=4)
_HTTP_SESSION.mount("http://", _ADAPTER)
_HTTP_SESSION.mount("https://", _ADAPTER)


def _retry_delay(res: requests.Response, attempt: int) -> float:
    ra = res.headers.get("Retry-After", "").strip()
    if ra:
        try:
            return max(0.5, min(float(ra), 15.0))
        except ValueError:
            pass
    return min(15.0, float(2 ** (attempt + 1)))


def _post_with_retry(url: str, headers: dict, json_body: dict, timeout: tuple, max_retries: int = 2) -> requests.Response:
    for attempt in range(max_retries + 1):
        res = _HTTP_SESSION.post(url=url, headers=headers, json=json_body, timeout=timeout)
        if res.status_code != 429 or attempt >= max_retries:
            return res
        delay = _retry_delay(res, attempt)
        sys.stdout.write(f"\033[2m[agent] 429 rate-limited, waiting {delay:.1f}s...\033[0m\n")
        sys.stdout.flush()
        res.close()
        time.sleep(delay)
    return res  # pragma: no cover


def _short_args(raw_args: str) -> str:
    s = " ".join(str(raw_args or "{}").split())
    return s if len(s) <= 80 else s[:77] + "..."


def _build_minion_system() -> str:
    parts = [
        "You are a focused sub-agent executing ONE delegated task for a parent LLM. "
        "Be concise, precise, and factual; report only the final answer/evidence with no fluff. "
        "No answer is better than a wrong answer. "
        "Check Skills below and load any matching skill(s) in your FIRST turn alongside discovery calls.",
        skill_index(),
    ]
    mcp_idx = mcp_manager.server_index()
    if mcp_idx:
        parts.append(mcp_idx)
    return "\n\n".join(parts)


def _run_tool_batch(tool_calls: list[dict]) -> list[tuple[str, str]]:
    prepared = []
    for call in tool_calls:
        fn_name = call["function"]["name"]
        fn_args = call["function"].get("arguments") or "{}"
        parsed = None
        if isinstance(fn_args, str):
            try:
                obj = json.loads(fn_args) if fn_args.strip() else {}
                parsed = obj if isinstance(obj, dict) else None
            except json.JSONDecodeError:
                parsed = None
        elif isinstance(fn_args, dict):
            parsed = fn_args
        safe = parsed is not None and is_parallel_safe(fn_name, parsed)
        prepared.append((call["id"], fn_name, fn_args, parsed, safe))
        sys.stdout.write(f"\033[2m[agent] {fn_name}({_short_args(fn_args)})\033[0m\n")
    sys.stdout.flush()

    results: list[tuple[str, str]] = [("", "")] * len(prepared)
    i = 0
    n = len(prepared)
    while i < n:
        if not prepared[i][4]:
            cid, fn_name, fn_args, _, _ = prepared[i]
            results[i] = (cid, dispatch(fn_name, fn_args, _AGENT_TOOL_REGISTRY))
            i += 1
            continue
        j = i
        while j < n and prepared[j][4]:
            j += 1
        run = prepared[i:j]
        if len(run) == 1:
            cid, fn_name, fn_args, _, _ = run[0]
            results[i] = (cid, dispatch(fn_name, fn_args, _AGENT_TOOL_REGISTRY))
        else:
            unique_keys: dict[tuple[str, str], tuple[str, str]] = {}
            key_per_slot: list[tuple[str, str]] = []
            for _, fn_name, fn_args, parsed, _ in run:
                canon = json.dumps(parsed, sort_keys=True, separators=(",", ":"))
                key = (fn_name, canon)
                key_per_slot.append(key)
                if key not in unique_keys:
                    unique_keys[key] = (fn_name, fn_args)
            unique_items = list(unique_keys.items())
            unique_results: dict[tuple[str, str], str] = {}
            with ThreadPoolExecutor(max_workers=min(6, len(unique_items))) as ex:
                futs = {
                    k: ex.submit(dispatch, fn, fa, _AGENT_TOOL_REGISTRY)
                    for k, (fn, fa) in unique_items
                }
                for k, fut in futs.items():
                    unique_results[k] = fut.result()
            for offset, (cid, _, _, _, _) in enumerate(run):
                results[i + offset] = (cid, unique_results[key_per_slot[offset]])
        i = j
    return results


def spawn_agent(
    task: str,
    model: str = "",
    max_steps: int = 12,
) -> str:
    """Run one isolated sub-agent (max 1 active minion + 1 parent = 2 LLMs total) and return only its final message."""
    brief = (task or "").strip()
    if not brief:
        return "Error: 'task' is required."
    if not _MINION_SEM.acquire(blocking=False):
        return "Error: a sub-agent is already running (max 2 active LLMs). Finish it or handle this inline."

    try:
        cfg = get_setting()
        env_key = cfg.get("env_key", "NVIDIA_KEY")
        api_key = os.getenv(env_key, "")
        if not api_key:
            return f"Error: {env_key} not set."

        api_url = cfg["api_url"]
        timeout = (cfg.get("timeout_connect", 45), cfg.get("timeout_read", 200))
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

        chosen_model = cfg["model"]
        if model.strip():
            resolved, err = resolve_model(model.strip())
            if not resolved:
                return f"Error: invalid model '{model}' ({err})."
            chosen_model = resolved

        steps_cap = max(1, min(int(max_steps), 25))
        messages: list[dict] = [
            {"role": "system", "content": _build_minion_system()},
            {"role": "user", "content": brief},
        ]
        # Dynamic tool snapshot (reflects already-loaded packs + skills + mcp, NO spawn_agent)
        tools_payload = get_schemas() + SKILL_SCHEMAS + MCP_SCHEMAS

        sys.stdout.write(f"\033[36m[agent]\033[0m \033[2mstarted ({chosen_model}, max {steps_cap} steps)\033[0m\n")
        sys.stdout.flush()

        for step in range(1, steps_cap + 1):
            req_body = {
                "model": chosen_model,
                "messages": messages,
                "tools": tools_payload,
                "stream": False,
                "chat_template_kwargs": {"enable_thinking": bool(cfg.get("thinking", True))},
            }
            with _post_with_retry(api_url, headers, req_body, timeout) as res:
                if res.status_code != 200:
                    return f"[agent error HTTP {res.status_code}]: {res.text[:200]}"
                res.encoding = "utf-8"
                msg = res.json()["choices"][0]["message"]

            tool_calls = msg.get("tool_calls")
            if not tool_calls:
                content = (msg.get("content") or "").strip() or "(agent returned empty message)"
                sys.stdout.write(f"\033[36m[agent]\033[0m \033[2mdone in {step} step(s)\033[0m\n")
                sys.stdout.flush()
                return content

            messages.append({
                "role": "assistant",
                "content": msg.get("content") or "",
                "tool_calls": tool_calls,
            })
            for cid, result in _run_tool_batch(tool_calls):
                messages.append({
                    "role": "tool",
                    "tool_call_id": cid,
                    "content": result,
                })
            # Refresh tools in case minion called load_pack(...)
            tools_payload = get_schemas() + SKILL_SCHEMAS + MCP_SCHEMAS

        sys.stdout.write(f"\033[33m[agent]\033[0m \033[2mmax steps reached ({steps_cap})\033[0m\n")
        sys.stdout.flush()
        return f"[agent stopped: max_steps={steps_cap} reached]"
    except Exception as e:
        return f"[agent error]: {e}"
    finally:
        _MINION_SEM.release()


AGENT_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "spawn_agent",
            "description": "Delegate 1 independent task to an isolated sub-agent (max 1 active). Returns only its final message.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task": {"type": "string", "description": "Self-contained task brief with exact paths/goals."},
                    "model": {"type": "string", "description": "Optional model ID override."},
                    "max_steps": {"type": "integer", "description": "Tool step cap (default 12, max 25)."},
                },
                "required": ["task"],
            },
        },
    }
]

AGENT_REGISTRY: dict[str, typing.Callable] = {
    "spawn_agent": spawn_agent,
}
