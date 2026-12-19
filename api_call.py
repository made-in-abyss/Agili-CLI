from concurrent.futures import ThreadPoolExecutor
import copy,datetime,os,re,time,json,interface,requests,sys
from dotenv import load_dotenv
from requests.adapters import HTTPAdapter
from tool import TOOL_SCHEMAS, TOOL_REGISTRY, get_schemas, dispatch, is_parallel_safe, packs_version, pop_pending_images
from skill import SKILL_SCHEMAS, SKILL_REGISTRY, skill_index
from mcp_client import MCP_SCHEMAS, MCP_REGISTRY, mcp_manager
from agent_api import AGENT_SCHEMAS, AGENT_REGISTRY
from models import is_vision_model

ALL_SCHEMAS = TOOL_SCHEMAS + SKILL_SCHEMAS + MCP_SCHEMAS + AGENT_SCHEMAS
ALL_REGISTRY = {**TOOL_REGISTRY, **SKILL_REGISTRY, **MCP_REGISTRY, **AGENT_REGISTRY}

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
    prev_model = payload.get("model")
    payload["model"] = cfg["model"]
    payload["stream"] = bool(cfg.get("stream", False))
    payload["chat_template_kwargs"]["enable_thinking"] = bool(cfg.get("thinking", True))
    if ctx is not None:
        ctx.max_len = int(cfg["context"]["max_len"])
        if prev_model != cfg["model"]:
            ctx.set_system_message(_build_system_prompt())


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
    finish_reason: str | None = None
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
        if choices[0].get("finish_reason"):
            finish_reason = choices[0]["finish_reason"]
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
    if finish_reason:
        msg["_finish_reason"] = finish_reason
    return msg


def _msg_char_len(msg: dict) -> int:
    c = 0
    if "content" in msg:
        content = msg.get("content")
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict):
                    if part.get("type") == "text":
                        c += len(part.get("text") or "")
                    elif part.get("type") == "image_url":
                        c += 1500
        elif isinstance(content, str):
            c += len(content)
    if "tool_calls" in msg:
        c += len(json.dumps(msg["tool_calls"], separators=(",", ":")))
    return c


def _retry_delay(res: requests.Response, attempt: int) -> float:
    ra = res.headers.get("Retry-After", "").strip()
    if ra:
        try:
            return max(0.5, min(float(ra), 15.0))
        except ValueError:
            pass
    return min(15.0, float(2 ** (attempt + 1)))


def _post_with_retry(url: str, req_headers: dict, json_body: dict, timeout: tuple, stream: bool = False, max_retries: int = 2) -> requests.Response:
    for attempt in range(max_retries + 1):
        res = HTTP_SESSION.post(url=url, headers=req_headers, json=json_body, timeout=timeout, stream=stream)
        if res.status_code != 429 or attempt >= max_retries:
            return res
        delay = _retry_delay(res, attempt)
        was_playing = interface.stop_animation()
        sys.stdout.write(f"{interface.DIM}[rate] HTTP 429, backing off {delay:.1f}s...{interface.RESET}\n")
        sys.stdout.flush()
        if was_playing:
            interface.play_animation()
        res.close()
        time.sleep(delay)
    return res  # pragma: no cover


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

    def prune_images(self) -> None:
        """Replace base64 image_url payloads with lightweight placeholders after inspection."""
        changed = False
        for i, msg in enumerate(self.history):
            content = msg.get("content")
            if isinstance(content, list) and any(isinstance(p, dict) and p.get("type") == "image_url" for p in content):
                texts = [p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text"]
                summary = " ".join(t for t in texts if t).strip()
                msg["content"] = f"{summary} [image omitted after turn]".strip()
                new_len = _msg_char_len(msg)
                if i < len(self._msg_lens):
                    self._hist_chars += new_len - self._msg_lens[i]
                    self._msg_lens[i] = new_len
                changed = True
        if changed and len(self._msg_lens) != len(self.history):
            self._msg_lens = [_msg_char_len(m) for m in self.history]
            self._hist_chars = sum(self._msg_lens)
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
        self.prune_images()
        compact_payload = {k: v for k, v in payload.items() if k != "tools"}
        compact_payload["stream"] = False
        compact_payload["messages"] = [*self.build(), {"role": "user", "content": prompt}]
        try:
            res = _post_with_retry(nvidia_url, headers, compact_payload, TIMEOUT, stream=False)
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
    active_model = str(get_setting().get("model", ""))
    vflag = "yes" if is_vision_model(active_model) else "no"
    parts = [
        f"Be concise and precise. Model: {active_model} (vision={vflag}). "
        "Save long-lived facts with scratchpad before needed. No answer is better than a wrong answer. "
        "You are an AI agent, living on an CLIm known as Agili-CLI."
        "Before acting on any non-trivial task, check Skills below and call skill(action='load', name=...) for every relevant skill in your FIRST turn alongside discovery calls, then follow them.",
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
        _CACHED_TOOLS_PAYLOAD = get_schemas() + SKILL_SCHEMAS + MCP_SCHEMAS + AGENT_SCHEMAS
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


def _announce_continue(idx: int, total: int, reason: str) -> None:
    was_playing = interface.stop_animation()
    sys.stdout.write(f"{interface.DIM}[auto-continue {idx}/{total}] {reason}{interface.RESET}\n")
    sys.stdout.flush()
    if was_playing:
        interface.play_animation()


def _tool_batch_sig(tool_calls: list[dict]) -> str:
    items = []
    for call in tool_calls:
        fn = call.get("function") or {}
        items.append((fn.get("name", ""), fn.get("arguments") or "{}"))
    return json.dumps(items, separators=(",", ":"))


def _maybe_compact_ctx() -> None:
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


def chat(content="hi", tier=None, max_steps=None):
    sync_runtime_settings()
    tier = get_setting()["chat"]["tier"] if tier is None else tier
    max_steps = get_setting()["chat"]["max_steps"] if max_steps is None else max_steps
    auto_continue = bool(get_setting().get("auto_continue", False))
    max_cont = max(0, int(get_setting().get("chat", {}).get("max_continuations", 3)))
    n_roll = 0
    continuations = 0
    steps_used = 0
    accum_reasoning: list[str] = []
    accum_content: list[str] = []
    last_tool_sig: str | None = None
    repeat_tool_batches = 0
    try:
        if not INITIALIZED:
            init()
        _maybe_compact_ctx()

        ctx.add("user", content=content)
        n_roll += 1
        try:
            while steps_used < max_steps:
                steps_used += 1
                sync_runtime_settings()
                payload["messages"] = ctx.build()
                payload["tools"] = _get_active_tools()
                use_stream = bool(payload.get("stream", False))
                with _post_with_retry(
                    nvidia_url,
                    headers,
                    payload,
                    TIMEOUT,
                    stream=use_stream,
                ) as res:
                    if res.status_code != 200:
                        ctx.prune_images()
                        ctx.rollback(n=n_roll)
                        return {"reasoning": "", "content": f"{res.status_code}: {res.text[:200]}"}
                    ctype = res.headers.get("Content-Type", "").lower()
                    if use_stream or "text/event-stream" in ctype:
                        msg = _parse_sse_response(res)
                        finish_reason = msg.pop("_finish_reason", None)
                    else:
                        res.encoding = "utf-8"
                        choice = res.json()["choices"][0]
                        msg = choice["message"]
                        finish_reason = choice.get("finish_reason")
                tool_calls = msg.get("tool_calls")
                if not tool_calls:
                    bot_reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
                    bot_content = msg.get("content") or ""
                    if bot_reasoning:
                        accum_reasoning.append(bot_reasoning)
                    if bot_content:
                        accum_content.append(bot_content)

                    # 1) Output truncated by token limit
                    if finish_reason == "length":
                        if auto_continue and continuations < max_cont:
                            continuations += 1
                            _announce_continue(continuations, max_cont, "truncated (length), continuing...")
                            if bot_content:
                                ctx.add("assistant", bot_content)
                                n_roll += 1
                            ctx.add("user", "Continue strictly from where you stopped without repeating.")
                            n_roll += 1
                            if steps_used >= max_steps:
                                steps_used = max(0, max_steps - 1)
                            continue
                        if not auto_continue and bot_content:
                            accum_content.append("\n\n[truncated -- enable /auto_continue to resume automatically]")

                    # 2) Empty final reply (common on reasoning models after tool calls)
                    elif not bot_content.strip() and auto_continue and continuations < max_cont:
                        continuations += 1
                        _announce_continue(continuations, max_cont, "empty reply, requesting final answer...")
                        ctx.add("user", "Provide your final response to the user now.")
                        n_roll += 1
                        if steps_used >= max_steps:
                            steps_used = max(0, max_steps - 1)
                        continue

                    ctx.prune_images()
                    final_content = "".join(accum_content)
                    ctx.add("assistant", bot_content)
                    return {"reasoning": "\n".join(accum_reasoning), "content": final_content}

                sig = _tool_batch_sig(tool_calls)
                if sig == last_tool_sig:
                    repeat_tool_batches += 1
                else:
                    last_tool_sig = sig
                    repeat_tool_batches = 0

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
                pending_imgs = pop_pending_images()
                if pending_imgs:
                    parts: list[dict] = [
                        {"type": "text", "text": "Attached visual capture(s): " + ", ".join(lbl for lbl, _, _ in pending_imgs)}
                    ]
                    for _, mime, b64 in pending_imgs:
                        parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
                    ctx.append_msg({"role": "user", "content": parts})
                    n_roll += 1

                # 3) Hit max_steps mid-tool-loop -> bounded auto-continue with anti-loop guard
                if steps_used >= max_steps:
                    if auto_continue and continuations < max_cont:
                        if repeat_tool_batches >= 2:
                            ctx.prune_images()
                            note = "max tool steps reached (auto-continue stopped: repeated identical tool call loop)"
                            ctx.add("assistant", note)
                            return {"reasoning": "\n".join(accum_reasoning), "content": note}
                        continuations += 1
                        _maybe_compact_ctx()
                        _announce_continue(continuations, max_cont, "max tool steps reached, continuing...")
                        ctx.add("user", "Continue finishing the current task from where you left off. Do not repeat completed steps.")
                        n_roll += 1
                        steps_used = 0
        except KeyboardInterrupt:
            ctx.prune_images()
            ctx.rollback(n=n_roll)
            return{"reasoning": "", "content": "user ended interaction"}

        ctx.prune_images()
        ctx.add("assistant", "max tool steps reached")
        return {"reasoning": "\n".join(accum_reasoning), "content": "max tool steps reached"}

    except Exception as e:
        if ctx is not None:
            ctx.prune_images()
            ctx.rollback(n=n_roll)
        return {"reasoning": "", "content": f"\033[33mERROR\033[0m {e}"}