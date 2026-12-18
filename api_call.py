from concurrent.futures import ThreadPoolExecutor
import copy,datetime,os,re,time,json,interface,requests,sys
from dotenv import load_dotenv
from requests.adapters import HTTPAdapter
from tool import TOOL_SCHEMAS, TOOL_REGISTRY, get_schemas, dispatch, is_parallel_safe, packs_version
from skill import SKILL_SCHEMAS, SKILL_REGISTRY, skill_index
from mcp_client import MCP_SCHEMAS, MCP_REGISTRY, mcp_manager

ALL_SCHEMAS = TOOL_SCHEMAS + SKILL_SCHEMAS + MCP_SCHEMAS
ALL_REGISTRY = {**TOOL_REGISTRY, **SKILL_REGISTRY, **MCP_REGISTRY}

HTTP_SESSION = requests.Session()
_ADAPTER = HTTPAdapter(pool_connections=4, pool_maxsize=8)
HTTP_SESSION.mount("http://", _ADAPTER)
HTTP_SESSION.mount("https://", _ADAPTER)
_CACHED_TOOLS_VER = -1
_CACHED_TOOLS_PAYLOAD: list[dict] = []
from settings import get_setting
_APP_ENV = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
if os.path.exists(_APP_ENV):
    load_dotenv(_APP_ENV, override=True)
load_dotenv(override=True)
INITIALIZED = False
if not get_setting().get("env_key") or not os.getenv(get_setting()["env_key"]):
    raise SystemExit(f"ERROR: {get_setting()['env_key']} not set (check your .env file).")
nvidia_key = os.getenv(get_setting()["env_key"])
nvidia_url = get_setting()["api_url"]
TIMEOUT = (get_setting()["timeout_connect"], get_setting()["timeout_read"])

headers = {
    "Authorization": f"Bearer {nvidia_key}",
    "Content-Type": "application/json",
}

payload = {
    "model": get_setting()["model"],
    "messages": [
        {"role": "system", "content": ""},
        {"role": "user", "content": ""}
    ],
    "stream": get_setting()["stream"],
    "chat_template_kwargs": {"enable_thinking": get_setting()["thinking"]},
}

def sync_runtime_settings():
    global nvidia_key, nvidia_url, TIMEOUT, headers
    cfg = get_setting()
    env_key = cfg.get("env_key", "NVIDIA_KEY")
    nvidia_key = os.getenv(env_key) or nvidia_key
    nvidia_url = cfg.get("api_url", nvidia_url)
    TIMEOUT = (cfg.get("timeout_connect", 45), cfg.get("timeout_read", 200))
    headers = {
        "Authorization": f"Bearer {nvidia_key}",
        "Content-Type": "application/json",
    }
    payload["model"] = cfg["model"]
    payload["stream"] = bool(cfg.get("stream", False))
    payload["chat_template_kwargs"]["enable_thinking"] = bool(cfg.get("thinking", True))
    if ctx is not None:
        ctx.max_len = int(cfg["context"]["max_len"])


def clear_history():
    if ctx is not None:
        ctx.clear()


CHATS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "chats")


def _safe_chat_name(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]", "_", name.strip()).lstrip("._-")
    return cleaned[:-5] if cleaned.lower().endswith(".json") else cleaned


def list_saved_chats() -> list[dict]:
    if not os.path.isdir(CHATS_DIR):
        return []
    out: list[dict] = []
    for fn in sorted(os.listdir(CHATS_DIR)):
        if not fn.endswith(".json"):
            continue
        fp = os.path.join(CHATS_DIR, fn)
        try:
            with open(fp, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("history"), list):
                out.append({
                    "name": fn[:-5],
                    "count": len(data["history"]),
                    "model": data.get("model", ""),
                    "saved_at": data.get("saved_at", ""),
                })
            elif isinstance(data, list):
                out.append({"name": fn[:-5], "count": len(data), "model": "", "saved_at": ""})
        except Exception:
            continue
    out.sort(key=lambda x: x.get("saved_at", ""), reverse=True)
    return out


def save_chat(name: str) -> tuple[bool, str]:
    safe = _safe_chat_name(name)
    if not safe:
        return False, "Invalid chat name."
    if ctx is None or not ctx.history:
        return False, "No chat history to save yet."
    os.makedirs(CHATS_DIR, exist_ok=True)
    fp = os.path.join(CHATS_DIR, f"{safe}.json")
    record = {
        "name": safe,
        "saved_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "model": get_setting().get("model", ""),
        "history": ctx.history,
    }
    with open(fp, "w", encoding="utf-8") as f:
        json.dump(record, f, indent=2, ensure_ascii=False)
    return True, f"Saved {len(ctx.history)} message(s) to chats/{safe}.json"


def load_chat(name: str) -> tuple[bool, str]:
    safe = _safe_chat_name(name)
    if not safe:
        return False, "Invalid chat name."
    fp = os.path.join(CHATS_DIR, f"{safe}.json")
    if not os.path.exists(fp):
        return False, f"Saved chat '{safe}' not found."
    try:
        with open(fp, "r", encoding="utf-8") as f:
            data = json.load(f)
        hist = data.get("history") if isinstance(data, dict) else data
        if not isinstance(hist, list) or not all(isinstance(m, dict) and "role" in m for m in hist):
            return False, f"Invalid chat history format in chats/{safe}.json."
    except Exception as e:
        return False, f"Failed to load chats/{safe}.json: {e}"
    if not INITIALIZED or ctx is None:
        init()
    ctx.set_history(copy.deepcopy(hist))
    saved_at = data.get("saved_at", "") if isinstance(data, dict) else ""
    extra = f" (saved {saved_at})" if saved_at else ""
    return True, f"Loaded {len(ctx.history)} message(s) from chats/{safe}.json{extra}"


def _parse_sse_response(res) -> dict:
    """Assemble OpenAI-compatible SSE stream chunks into a message dict."""
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    tc_map: dict[int, dict] = {}
    for raw_line in res.iter_lines(decode_unicode=False):
        if not raw_line:
            continue
        line = raw_line.decode("utf-8", errors="replace").strip()
        if not line.startswith("data:"):
            continue
        data_str = line[5:].strip()
        if data_str == "[DONE]":
            break
        try:
            chunk = json.loads(data_str)
        except json.JSONDecodeError:
            continue
        choices = chunk.get("choices") or []
        if not choices:
            continue
        delta = choices[0].get("delta") or {}
        if delta.get("reasoning_content"):
            reasoning_parts.append(delta["reasoning_content"])
        elif delta.get("reasoning"):
            reasoning_parts.append(delta["reasoning"])
        if delta.get("content"):
            content_parts.append(delta["content"])
        for tc in delta.get("tool_calls") or []:
            idx = int(tc.get("index", 0))
            entry = tc_map.setdefault(
                idx,
                {"id": tc.get("id") or f"call_{idx}", "type": "function", "function": {"name": "", "arguments": ""}},
            )
            if tc.get("id"):
                entry["id"] = tc["id"]
            fn = tc.get("function") or {}
            if fn.get("name"):
                entry["function"]["name"] += fn["name"]
            if fn.get("arguments"):
                entry["function"]["arguments"] += fn["arguments"]
    msg = {
        "content": "".join(content_parts),
        "reasoning_content": "".join(reasoning_parts),
    }
    if tc_map:
        msg["tool_calls"] = [tc_map[i] for i in sorted(tc_map)]
    return msg


def _msg_char_len(msg: dict) -> int:
    c = len(msg.get("content") or "") if "content" in msg else 0
    if "tool_calls" in msg:
        c += len(json.dumps(msg["tool_calls"], separators=(",", ":")))
    return c


class context_window:
    def __init__(self, system_message, max_len):
        self.system_message = {"role": "system", "content": system_message}
        self.history = []
        self._msg_lens: list[int] = []
        self._hist_chars = 0
        self.max_len = max_len

    def add(self, role, content):
        self.append_msg({"role": role, "content": content})

    def append_msg(self, msg: dict):
        n = _msg_char_len(msg)
        self.history.append(msg)
        self._msg_lens.append(n)
        self._hist_chars += n

    def clear(self):
        self.history.clear()
        self._msg_lens.clear()
        self._hist_chars = 0

    def set_history(self, new_history: list[dict]):
        self.history = list(new_history)
        self._msg_lens = [_msg_char_len(m) for m in self.history]
        self._hist_chars = sum(self._msg_lens)

    def set_system_message(self, text: str):
        self.system_message = {"role": "system", "content": text}

    def build(self):
        return [self.system_message, *self.history]

    def context_len(self) -> int:
        if len(self._msg_lens) != len(self.history):
            self._msg_lens = [_msg_char_len(m) for m in self.history]
            self._hist_chars = sum(self._msg_lens)
        return len(self.system_message["content"]) + self._hist_chars

    def rollback(self, n):
        for _ in range(min(n, len(self.history))):
            self.history.pop()
            if self._msg_lens:
                self._hist_chars -= self._msg_lens.pop()
    def compact(self):
        prompt = (
            "You are compressing a conversation into a state record for continued "
            "work. This is a compression task, not a response task. Do not answer any "
            "question appearing in the history — everything has already happened.\n\n"
            "If a `## Prior state (carried forward)` record appears in the input, carry "
            "it forward verbatim and update only where the new conversation contradicts "
            "or extends it.\n\n"
            "Preservation rules (strict):\n"
            "- Never paraphrase: quoted user statements, numeric values and exact ranges "
            "(keep `80-85%`, never round to `~80%`), file paths, function/variable "
            "names, config keys, error strings, and exact decision statements.\n"
            "- Degradation order when cutting length (preserve top, compress bottom): "
            "1) Exact identifiers & verbatim quotes -> "
            "2) Decisions -> "
            "3) Standing constraints -> "
            "4) Rationale (may compress to a single clause) -> "
            "5) Open threads (may compress to keywords) -> "
            "6) Uncertainty (drop once resolved or superseded).\n\n"
            "Output these sections in order. Omit genuinely empty ones.\n\n"
            "## Objective\n"
            "What the user is trying to accomplish. One or two sentences.\n\n"
            "## Changed since last record\n"
            "One or two lines listing what was added, updated, or intentionally "
            "removed since the prior record. Prevents silent deletion across passes.\n\n"
            "## Standing constraints\n"
            "Explicit instructions, preferences, and corrections the user has stated. "
            "These bind all future turns. Quote verbatim where wording carries meaning.\n\n"
            "## Decisions\n"
            "Format: [exact decision] — [rationale clause]. Include rejected "
            "alternatives and why they were rejected, so they aren't re-litigated later.\n\n"
            "## Current state\n"
            "Files created or modified, with paths and what changed. Commands run and "
            "their outcomes. Environment details that matter (versions, config, flags).\n\n"
            "## Exact identifiers\n"
            "Everything a paraphrase would corrupt: file paths, function and variable "
            "names, error strings, exact flag names, numeric values and ranges. "
            "Byte-for-byte.\n\n"
            "## Tools & integrations\n"
            "Active or planned tools, schemas, and permission rules. Keep empty/omitted "
            "until tools are introduced.\n\n"
            "## Open threads\n"
            "Unfinished work, unresolved questions, known bugs not yet addressed.\n\n"
            "## Uncertainty\n"
            "Max three items. Project-relevant ambiguities only (no meta-commentary "
            "about assistant visibility). Remove any item once resolved or superseded.\n\n"
            "Exclude: greetings, narration of how the conversation proceeded, and "
            "material that was explored and explicitly abandoned.\n\n"
            "Target roughly 10-15% of the original. If in doubt, preserve."
        )
        keep_n = max(0, int(get_setting()["context"].get("compact_recent_keep", 2)))
        recent = [
            m for m in (self.history[-keep_n:] if keep_n > 0 else [])
            if "tool_calls" not in m and m["role"] != "tool"
        ]
        compact_payload = {k: v for k, v in payload.items() if k != "tools"}
        compact_payload["stream"] = False
        compact_payload["messages"] = [*self.build(), {"role": "user", "content": prompt}]
        try:
            res = HTTP_SESSION.post(url=nvidia_url, headers=headers, json=compact_payload, timeout=TIMEOUT)
            if res.status_code != 200:
                was_playing = interface.stop_animation()
                print(f"API error {res.status_code}: {res.text[:200]}")
                if was_playing:
                    interface.play_animation()
                return False
            res.encoding = "utf-8"
            bot_content = (res.json()["choices"][0]["message"].get("content") or "").strip()
            if not bot_content:
                return False
        except Exception as e:
            was_playing = interface.stop_animation()
            print(f"Compaction error: {e}")
            if was_playing:
                interface.play_animation()
            return False
        self.clear()
        self.add("user", f"<COMPACTED_CONTEXT>\n{bot_content}\n</COMPACTED_CONTEXT>")
        self.add("assistant", "Understood.")
        for m in recent:
            self.append_msg(m)
        return True

    
ctx = None


def _build_system_prompt() -> str:
    parts = [
        "Be concise and precise. Save long-lived facts with scratchpad before needed. Don't be too cautious. No answer is always better than a wrong answer.",
        skill_index(),
    ]
    mcp_idx = mcp_manager.server_index()
    if mcp_idx:
        parts.append(mcp_idx)
    return "\n\n".join(parts)


def refresh_system_prompt() -> None:
    if ctx is not None:
        ctx.set_system_message(_build_system_prompt())


def init():
    global ctx, INITIALIZED
    INITIALIZED = True
    ctx = context_window(system_message=_build_system_prompt(), max_len=get_setting()["context"]["max_len"])


def _get_active_tools() -> list[dict]:
    global _CACHED_TOOLS_VER, _CACHED_TOOLS_PAYLOAD
    ver = packs_version()
    if ver != _CACHED_TOOLS_VER:
        _CACHED_TOOLS_PAYLOAD = get_schemas() + SKILL_SCHEMAS + MCP_SCHEMAS
        _CACHED_TOOLS_VER = ver
    return _CACHED_TOOLS_PAYLOAD


def _parse_args_safe(raw_args) -> dict | None:
    if isinstance(raw_args, dict):
        return raw_args
    if isinstance(raw_args, str):
        s = raw_args.strip()
        if not s:
            return {}
        try:
            obj = json.loads(s)
            return obj if isinstance(obj, dict) else None
        except json.JSONDecodeError:
            return None
    return None


def _execute_tool_calls(tool_calls: list[dict]) -> list[tuple[str, str]]:
    """Run tool calls with parallel read-only batching, in-batch deduplication, and single animation pause."""
    prepared = []
    for call in tool_calls:
        fn_name = call["function"]["name"]
        fn_args = call["function"].get("arguments") or "{}"
        parsed = _parse_args_safe(fn_args)
        safe = parsed is not None and is_parallel_safe(fn_name, parsed)
        prepared.append((call["id"], fn_name, fn_args, parsed, safe))

    results: list[tuple[str, str]] = [("", "")] * len(prepared)
    refresh_needed = False

    was_playing = interface.stop_animation()
    try:
        for _, fn_name, fn_args, _, _ in prepared:
            sys.stdout.write(f"{interface.DIM}[tool] {fn_name}({fn_args}){interface.RESET}\n")
        sys.stdout.flush()

        i = 0
        n = len(prepared)
        while i < n:
            if not prepared[i][4]:
                cid, fn_name, fn_args, parsed, _ = prepared[i]
                res = dispatch(fn_name, fn_args, ALL_REGISTRY)
                results[i] = (cid, res)
                if (
                    fn_name == "save_skill"
                    or (fn_name == "skill" and (parsed or {}).get("action") == "save")
                    or (fn_name == "mcp" and (parsed or {}).get("action") in ("add", "remove"))
                ):
                    refresh_needed = True
                i += 1
                continue

            j = i
            while j < n and prepared[j][4]:
                j += 1
            run = prepared[i:j]

            if len(run) == 1:
                cid, fn_name, fn_args, _, _ = run[0]
                results[i] = (cid, dispatch(fn_name, fn_args, ALL_REGISTRY))
            else:
                # Deduplicate identical read-only calls in the same parallel batch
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
                with ThreadPoolExecutor(max_workers=min(8, len(unique_items))) as ex:
                    futs = {
                        key: ex.submit(dispatch, fn_name, fn_args, ALL_REGISTRY)
                        for key, (fn_name, fn_args) in unique_items
                    }
                    for key, fut in futs.items():
                        unique_results[key] = fut.result()

                for offset, (cid, _, _, _, _) in enumerate(run):
                    results[i + offset] = (cid, unique_results[key_per_slot[offset]])
            i = j
    finally:
        if was_playing:
            interface.play_animation()

    if refresh_needed:
        refresh_system_prompt()
    return results


def chat(content="hi", tier=None, max_steps=None):
    sync_runtime_settings()
    tier = get_setting()["chat"]["tier"] if tier is None else tier
    max_steps = get_setting()["chat"]["max_steps"] if max_steps is None else max_steps
    n_roll = 0
    try:
        if not INITIALIZED:
            init()
        if ctx.context_len() > ctx.max_len:
            for attempt in range(3):
                if ctx.compact():
                    break
                if attempt < 2:
                    time.sleep(2 ** attempt)
            else:
                was_playing = interface.stop_animation()
                print(f"{interface.YELLOW}WARNING: compaction failed 3x, proceeding with full context{interface.RESET}")
                if was_playing:
                    interface.play_animation()

        ctx.add("user", content=content)
        n_roll+=1
        try:
            for _ in range(0,max_steps):
                sync_runtime_settings()
                payload["messages"] = ctx.build()
                payload["tools"] = _get_active_tools()
                use_stream = bool(payload.get("stream", False))
                with HTTP_SESSION.post(
                    url=nvidia_url,
                    headers=headers,
                    json=payload,
                    timeout=TIMEOUT,
                    stream=use_stream,
                ) as res:
                    if res.status_code != 200:
                        ctx.rollback(n=n_roll)
                        return {"reasoning": "", "content": f"{res.status_code}: {res.text[:200]}"}
                    ctype = res.headers.get("Content-Type", "").lower()
                    if use_stream or "text/event-stream" in ctype:
                        msg = _parse_sse_response(res)
                    else:
                        res.encoding = "utf-8"
                        msg = res.json()["choices"][0]["message"]
                tool_calls = msg.get("tool_calls")
                if not tool_calls:
                    bot_reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
                    bot_content = msg.get("content") or ""
                    ctx.add("assistant", bot_content)
                    return {"reasoning": bot_reasoning, "content": bot_content}
                ctx.append_msg({
                    "role": "assistant",
                    "content": msg.get("content") or "",
                    "tool_calls": tool_calls,
                })
                n_roll += 1
                for cid, result in _execute_tool_calls(tool_calls):
                    ctx.append_msg({
                        "role": "tool",
                        "tool_call_id": cid,
                        "content": result,
                    })
                    n_roll += 1
        except KeyboardInterrupt:
            ctx.rollback(n=n_roll)
            return{"reasoning": "", "content": "user ended interaction"}
        
        ctx.add("assistant", "max tool steps reached")
        return {"reasoning": "", "content": "max tool steps reached"}
    
    except Exception as e:
        ctx.rollback(n=n_roll)
        return {"reasoning": "", "content": f"\033[33mERROR\033[0m {e}"}