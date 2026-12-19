from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime
import copy, datetime, json, os, queue, random, re, sys, tempfile, threading, time
import interface, requests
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
    else:
        _delete_runtime_checkpoint()


CHATS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "chats")

_CHECKPOINT_PATH = os.path.join(CHATS_DIR, ".active_session.json")


def _checkpoint_safe_history(history: list[dict]) -> list[dict]:
    """Copy history for crash recovery while omitting large base64 image payloads."""
    safe = copy.deepcopy(history)
    for msg in safe:
        content = msg.get("content")
        if isinstance(content, list) and any(
            isinstance(part, dict) and part.get("type") == "image_url" for part in content
        ):
            texts = [
                str(part.get("text", ""))
                for part in content
                if isinstance(part, dict) and part.get("type") == "text" and part.get("text")
            ]
            note = "[image payload omitted from crash-recovery checkpoint]"
            msg["content"] = " ".join(texts + [note]).strip()
    return safe


def _write_runtime_checkpoint(history: list[dict]) -> None:
    """Best-effort atomic checkpoint; checkpoint failure must not break the chat."""
    try:
        record = {
            "version": 1,
            "saved_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "model": get_setting().get("model", ""),
            "history": _checkpoint_safe_history(history),
        }
        _atomic_write_json(_CHECKPOINT_PATH, record)
    except Exception as exc:
        try:
            sys.stderr.write(f"[checkpoint] warning: could not save recovery state: {exc}\n")
        except Exception:
            pass


def _delete_runtime_checkpoint() -> None:
    try:
        os.remove(_CHECKPOINT_PATH)
    except FileNotFoundError:
        pass
    except OSError:
        pass


def _safe_chat_name(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]", "_", name.strip()).lstrip("._-")
    return cleaned[:-5] if cleaned.lower().endswith(".json") else cleaned


def _atomic_write_json(path: str, data: dict) -> None:
    """Write JSON atomically so a crash cannot leave a half-written save file."""
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(prefix=".tmp-", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_path, path)
    except Exception:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise


def list_saved_chats() -> list[dict]:
    if not os.path.isdir(CHATS_DIR):
        return []
    out: list[dict] = []
    for fn in sorted(os.listdir(CHATS_DIR)):
        # Internal runtime files are deliberately hidden from the saved-chat UI.
        if not fn.endswith(".json") or fn.startswith("."):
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
    try:
        _atomic_write_json(fp, record)
    except Exception as exc:
        return False, f"Failed to save chats/{safe}.json: {exc}"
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
    except Exception as exc:
        return False, f"Failed to load chats/{safe}.json: {exc}"
    if not INITIALIZED or ctx is None:
        init(restore_checkpoint=False)
    ctx.set_history(copy.deepcopy(hist))
    _repair_pending_tool_calls("The previous session ended before a tool result was saved.")
    saved_at = data.get("saved_at", "") if isinstance(data, dict) else ""
    extra = f" (saved {saved_at})" if saved_at else ""
    return True, f"Loaded {len(ctx.history)} message(s) from chats/{safe}.json{extra}"


class IncompleteStreamError(RuntimeError):
    """Raised when an SSE connection ends before a completion is finished."""


_STATUS_LOCK = threading.Lock()
_DEFAULT_HEARTBEAT_SECONDS = 45.0
TOOL_CHAIN_DELAY_SECONDS = 1.25


def _heartbeat_seconds() -> float:
    try:
        value = float(get_setting().get("chat", {}).get("progress_interval", _DEFAULT_HEARTBEAT_SECONDS))
        return max(5.0, min(value, 300.0))
    except (TypeError, ValueError, AttributeError):
        return _DEFAULT_HEARTBEAT_SECONDS


def _announce_status(message: str) -> None:
    """Print a status line without allowing UI errors to break model execution."""
    try:
        with _STATUS_LOCK:
            was_playing = False
            try:
                was_playing = interface.stop_animation()
            except Exception:
                pass
            try:
                sys.stdout.write(f"{interface.DIM}{message}{interface.RESET}\n")
                sys.stdout.flush()
            finally:
                if was_playing:
                    try:
                        interface.play_animation()
                    except Exception:
                        pass
    except Exception:
        # Progress UI is best-effort; it must never fail the request itself.
        try:
            sys.stdout.write(f"{message}\n")
            sys.stdout.flush()
        except Exception:
            pass


class _ProgressHeartbeat:
    """Background heartbeat for long synchronous tool executions."""
    def __init__(self, interval: float | None = None):
        self.interval = interval or _heartbeat_seconds()
        self.started = time.monotonic()
        self._message = "working"
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="api-progress-heartbeat", daemon=True)
        self._thread.start()

    def update(self, message: str) -> None:
        with self._lock:
            self._message = message

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            with self._lock:
                message = self._message
            elapsed = time.monotonic() - self.started
            # Tool execution has already paused the interface animation.
            try:
                with _STATUS_LOCK:
                    sys.stdout.write(
                        f"{interface.DIM}[working] {message} ({elapsed:.0f}s elapsed)...{interface.RESET}\n"
                    )
                    sys.stdout.flush()
            except Exception:
                pass

    def close(self) -> None:
        self._stop.set()
        if self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(timeout=0.2)


def _iter_with_heartbeat(iterable, on_heartbeat=None, interval: float | None = None):
    """Consume a blocking requests iterator while the caller remains heartbeat-aware."""
    items: queue.Queue = queue.Queue()
    end_marker = object()
    wait_seconds = interval or _heartbeat_seconds()

    def producer() -> None:
        try:
            for item in iterable:
                items.put(("item", item))
        except BaseException as exc:
            items.put(("error", exc))
        finally:
            items.put(("end", end_marker))

    worker = threading.Thread(target=producer, name="api-response-reader", daemon=True)
    worker.start()

    while True:
        try:
            kind, value = items.get(timeout=wait_seconds)
        except queue.Empty:
            if on_heartbeat:
                try:
                    on_heartbeat()
                except Exception:
                    pass
            continue
        if kind == "item":
            yield value
        elif kind == "error":
            raise value
        else:
            break


def _parse_sse_response(res, on_heartbeat=None) -> dict:
    """Parse OpenAI-compatible SSE, rejecting incomplete streams before tool execution."""
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    tc_map: dict[int, dict] = {}
    finish_reason: str | None = None
    done_seen = False
    data_lines: list[str] = []

    def consume_event(data: str) -> None:
        nonlocal finish_reason, done_seen
        data = data.strip()
        if not data:
            return
        if data == "[DONE]":
            done_seen = True
            return
        try:
            chunk = json.loads(data)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid SSE JSON event: {data[:160]}") from exc
        if isinstance(chunk, dict) and chunk.get("error"):
            raise RuntimeError(f"Streaming API error: {chunk['error']}")
        choices = chunk.get("choices") or [] if isinstance(chunk, dict) else []
        if not choices:
            return  # Usage-only chunks are valid.
        choice = choices[0] or {}
        if choice.get("finish_reason") is not None:
            finish_reason = choice["finish_reason"]
        delta = choice.get("delta") or {}
        reason_a = delta.get("reasoning_content")
        reason_b = delta.get("reasoning")
        if reason_a:
            reasoning_parts.append(reason_a if isinstance(reason_a, str) else str(reason_a))
        if reason_b and reason_b != reason_a:
            reasoning_parts.append(reason_b if isinstance(reason_b, str) else str(reason_b))
        content = delta.get("content")
        if isinstance(content, str) and content:
            content_parts.append(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text" and part.get("text"):
                    content_parts.append(str(part["text"]))
        for tc in delta.get("tool_calls") or []:
            try:
                idx = int(tc.get("index", 0))
            except (TypeError, ValueError) as exc:
                raise ValueError("Invalid tool-call index in SSE stream") from exc
            entry = tc_map.setdefault(
                idx,
                {"id": tc.get("id") or f"call_{idx}", "type": "function", "function": {"name": "", "arguments": ""}},
            )
            if tc.get("id"):
                entry["id"] = tc["id"]
            if tc.get("type"):
                entry["type"] = tc["type"]
            fn = tc.get("function") or {}
            if fn.get("name"):
                entry["function"]["name"] += fn["name"]
            if fn.get("arguments"):
                entry["function"]["arguments"] += fn["arguments"]

    try:
        for raw_line in _iter_with_heartbeat(res.iter_lines(decode_unicode=False), on_heartbeat=on_heartbeat):
            if raw_line is None:
                continue
            line = raw_line.decode("utf-8", errors="replace") if isinstance(raw_line, bytes) else str(raw_line)
            line = line.rstrip("\r")
            if not line:
                if data_lines:
                    consume_event("\n".join(data_lines))
                    data_lines.clear()
                continue
            if line.startswith(":"):
                continue  # SSE comment/keep-alive.
            if line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
    except requests.RequestException:
        # A late socket-close error after a finish marker cannot invalidate the response.
        if not done_seen and finish_reason is None:
            raise

    if data_lines:
        consume_event("\n".join(data_lines))

    # Some compatible servers close cleanly after finish_reason without [DONE].
    # A stream with neither marker is almost certainly truncated; never execute partial tool calls.
    if not done_seen and finish_reason is None:
        raise IncompleteStreamError("SSE connection closed before finish_reason/[DONE]")

    msg = {
        "content": "".join(content_parts),
        "reasoning_content": "".join(reasoning_parts),
    }
    if tc_map:
        msg["tool_calls"] = [tc_map[i] for i in sorted(tc_map)]
    if finish_reason is not None:
        msg["_finish_reason"] = finish_reason
    return msg


def _msg_char_len(msg: dict) -> int:
    c = 0
    content = msg.get("content")
    if isinstance(content, list):
        for part in content:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "text":
                c += len(part.get("text") or "")
            elif part.get("type") == "image_url":
                c += 1500
    elif isinstance(content, str):
        c += len(content)
    for key in ("tool_calls", "function_call"):
        if key in msg:
            c += len(json.dumps(msg[key], separators=(",", ":"), ensure_ascii=False))
    return c


def _retry_delay(res: requests.Response, attempt: int) -> float:
    retry_after = (res.headers.get("Retry-After") or "").strip()
    if retry_after:
        try:
            return max(0.5, min(float(retry_after), 30.0))
        except ValueError:
            try:
                retry_at = parsedate_to_datetime(retry_after)
                now = datetime.datetime.now(retry_at.tzinfo) if retry_at.tzinfo else datetime.datetime.now()
                return max(0.5, min((retry_at - now).total_seconds(), 30.0))
            except (TypeError, ValueError, OverflowError):
                pass
    base = min(15.0, float(2 ** min(attempt, 4)))
    return min(15.0, base + random.uniform(0.0, min(1.0, base * 0.2)))


def _post_once_with_heartbeat(url: str, req_headers: dict, json_body: dict, timeout: tuple, stream: bool):
    """Run the blocking request in a daemon worker so even header wait time gets a heartbeat."""
    result_queue: queue.Queue = queue.Queue(maxsize=1)
    cancelled = threading.Event()
    started = time.monotonic()

    def worker() -> None:
        try:
            response = HTTP_SESSION.post(
                url=url,
                headers=req_headers,
                json=json_body,
                timeout=timeout,
                stream=stream,
            )
            if cancelled.is_set():
                response.close()
                return
            result_queue.put(("response", response))
            if cancelled.is_set():
                try:
                    kind, queued = result_queue.get_nowait()
                    if kind == "response":
                        queued.close()
                except queue.Empty:
                    pass
        except BaseException as exc:
            try:
                result_queue.put_nowait(("error", exc))
            except queue.Full:
                pass

    threading.Thread(target=worker, name="api-http-request", daemon=True).start()
    try:
        while True:
            try:
                kind, value = result_queue.get(timeout=_heartbeat_seconds())
            except queue.Empty:
                elapsed = time.monotonic() - started
                _announce_status(f"[working] waiting for API response ({elapsed:.0f}s elapsed)...")
                continue
            if kind == "error":
                raise value
            return value
    except BaseException:
        cancelled.set()
        try:
            kind, value = result_queue.get_nowait()
            if kind == "response":
                value.close()
        except queue.Empty:
            pass
        raise


def _post_with_retry(
    url: str,
    req_headers: dict,
    json_body: dict,
    timeout: tuple,
    stream: bool = True,
    max_retries: int = 4,
) -> requests.Response:
    """Bounded retry for transient transport/HTTP errors; never retries tool execution."""
    retryable_status = {408, 425, 429}
    retries = max(0, int(max_retries))

    for attempt in range(retries + 1):
        try:
            response = _post_once_with_heartbeat(url, req_headers, json_body, timeout, stream)
        except requests.exceptions.SSLError:
            # Certificate/configuration failures are not transient; retrying hides the cause.
            raise
        except (requests.Timeout, requests.ConnectionError) as exc:
            if attempt >= retries:
                raise
            delay = min(15.0, float(2 ** min(attempt, 4)))
            _announce_status(
                f"[network] {type(exc).__name__}; retry {attempt + 1}/{retries} in {delay:.1f}s..."
            )
            time.sleep(delay)
            continue

        status = response.status_code
        should_retry = status in retryable_status or 500 <= status <= 599
        if not should_retry or attempt >= retries:
            return response

        delay = _retry_delay(response, attempt)
        _announce_status(f"[network] HTTP {status}; retry {attempt + 1}/{retries} in {delay:.1f}s...")
        response.close()
        time.sleep(delay)

    raise RuntimeError("HTTP retry loop exited unexpectedly")


def _read_body_with_heartbeat(res, on_heartbeat=None) -> bytes:
    body = bytearray()
    for chunk in _iter_with_heartbeat(res.iter_content(chunk_size=65536), on_heartbeat=on_heartbeat):
        if chunk:
            body.extend(chunk)
    return bytes(body)


def _request_completion(
    url: str,
    req_headers: dict,
    json_body: dict,
    timeout: tuple,
    stream: bool,
    max_stream_retries: int = 2,
):
    """Fetch one complete model response; discard partial streams and retry safely."""
    retries = max(0, int(max_stream_retries))
    for attempt in range(retries + 1):
        started = time.monotonic()

        def heartbeat() -> None:
            elapsed = time.monotonic() - started
            _announce_status(f"[working] model is still generating ({elapsed:.0f}s elapsed)...")

        try:
            # Keep HTTP body consumption under our control even for non-SSE JSON responses.
            with _post_with_retry(url, req_headers, json_body, timeout, stream=True) as res:
                if res.status_code != 200:
                    try:
                        error_body = _read_body_with_heartbeat(res, on_heartbeat=heartbeat).decode("utf-8", errors="replace")
                    except Exception as read_exc:
                        error_body = f"Unable to read error response: {type(read_exc).__name__}: {read_exc}"
                    return res.status_code, error_body[:500], None, None

                ctype = (res.headers.get("Content-Type") or "").lower()
                if stream or "text/event-stream" in ctype:
                    msg = _parse_sse_response(res, on_heartbeat=heartbeat)
                    finish_reason = msg.pop("_finish_reason", None)
                else:
                    raw_body = _read_body_with_heartbeat(res, on_heartbeat=heartbeat)
                    encoding = res.encoding or "utf-8"
                    data = json.loads(raw_body.decode(encoding, errors="replace"))
                    choices = data.get("choices") if isinstance(data, dict) else None
                    if not choices or not isinstance(choices[0], dict):
                        raise ValueError("API response contains no valid choices[0]")
                    choice = choices[0]
                    msg = choice.get("message")
                    if not isinstance(msg, dict):
                        raise ValueError("API response is missing choices[0].message")
                    finish_reason = choice.get("finish_reason")
                return 200, "", msg, finish_reason

        except (requests.RequestException, ValueError, KeyError, IndexError, IncompleteStreamError, RuntimeError) as exc:
            permanent_request_errors = (
                requests.exceptions.SSLError,
                requests.exceptions.InvalidURL,
                requests.exceptions.MissingSchema,
                requests.exceptions.InvalidSchema,
                requests.exceptions.InvalidHeader,
            )
            if isinstance(exc, permanent_request_errors) or attempt >= retries:
                raise
            delay = min(8.0, float(2 ** attempt))
            _announce_status(
                f"[network] incomplete/invalid model response ({type(exc).__name__}); "
                f"retry {attempt + 1}/{retries} in {delay:.1f}s..."
            )
            time.sleep(delay)

    raise RuntimeError("Completion retry loop exited unexpectedly")


class context_window:
    def __init__(self, system_message, max_len):
        self.system_message = {"role": "system", "content": system_message}
        self.history: list[dict] = []
        self._msg_lens: list[int] = []
        self._hist_chars = 0
        self.max_len = max_len

    def add(self, role, content):
        self.append_msg({"role": role, "content": content})

    def append_msg(self, msg: dict):
        if not isinstance(msg, dict) or "role" not in msg:
            raise ValueError("History messages must be dictionaries containing a role")
        stored = copy.deepcopy(msg)
        n = _msg_char_len(stored)
        self.history.append(stored)
        self._msg_lens.append(n)
        self._hist_chars += n
        _write_runtime_checkpoint(self.history)

    def clear(self):
        self.history.clear()
        self._msg_lens.clear()
        self._hist_chars = 0
        _delete_runtime_checkpoint()

    def set_history(self, new_history: list[dict]):
        if not isinstance(new_history, list) or not all(isinstance(m, dict) and "role" in m for m in new_history):
            raise ValueError("Invalid conversation history")
        self.history = copy.deepcopy(new_history)
        self._msg_lens = [_msg_char_len(m) for m in self.history]
        self._hist_chars = sum(self._msg_lens)
        _write_runtime_checkpoint(self.history)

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
        """Legacy helper; chat() deliberately does not use rollback on failures."""
        count = max(0, min(int(n), len(self.history)))
        if count:
            del self.history[-count:]
            self._msg_lens = [_msg_char_len(m) for m in self.history]
            self._hist_chars = sum(self._msg_lens)
            _write_runtime_checkpoint(self.history)

    def prune_images(self) -> None:
        """Drop inline image bytes after a turn while retaining explanatory text."""
        changed = False
        for msg in self.history:
            content = msg.get("content")
            if isinstance(content, list) and any(
                isinstance(part, dict) and part.get("type") == "image_url" for part in content
            ):
                texts = [
                    str(part.get("text", ""))
                    for part in content
                    if isinstance(part, dict) and part.get("type") == "text" and part.get("text")
                ]
                msg["content"] = " ".join(texts + ["[image omitted after turn]"]).strip()
                changed = True
        if changed:
            self._msg_lens = [_msg_char_len(m) for m in self.history]
            self._hist_chars = sum(self._msg_lens)
            _write_runtime_checkpoint(self.history)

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
        # Keep only complete plain-text tail messages; never preserve orphan tool messages.
        recent = []
        if keep_n:
            for message in reversed(self.history):
                if message.get("role") == "tool" or "tool_calls" in message:
                    continue
                recent.append(copy.deepcopy(message))
                if len(recent) >= keep_n:
                    break
            recent.reverse()

        self.prune_images()
        compact_payload = {k: v for k, v in payload.items() if k != "tools"}
        compact_payload["stream"] = False
        compact_payload["messages"] = [*self.build(), {"role": "user", "content": prompt.strip()}]
        try:
            status, error_text, msg, _ = _request_completion(
                nvidia_url, headers, compact_payload, TIMEOUT, stream=False, max_stream_retries=1
            )
            if status != 200:
                _announce_status(f"[context] compaction API error {status}: {error_text[:180]}")
                return False
            bot_content = (msg.get("content") or "").strip()
            if not bot_content:
                return False
        except Exception as exc:
            _announce_status(f"[context] compaction failed: {type(exc).__name__}: {exc}")
            return False

        replacement = [
            {"role": "user", "content": f"<COMPACTED_CONTEXT>\n{bot_content}\n</COMPACTED_CONTEXT>"},
            {"role": "assistant", "content": "Understood."},
            *recent,
        ]
        self.set_history(replacement)
        return True


ctx = None


def _repair_pending_tool_calls(reason: str) -> None:
    """Ensure every assistant tool_call has a matching tool result after interruption/restart."""
    if ctx is None or not ctx.history:
        return
    pending: dict[str, str] = {}
    for message in ctx.history:
        if message.get("role") == "assistant":
            for call in message.get("tool_calls") or []:
                call_id = str(call.get("id") or "")
                fn_name = str((call.get("function") or {}).get("name") or "unknown tool")
                if call_id:
                    pending[call_id] = fn_name
        elif message.get("role") == "tool":
            call_id = str(message.get("tool_call_id") or "")
            if call_id:
                pending.pop(call_id, None)
    for call_id, fn_name in pending.items():
        ctx.append_msg({
            "role": "tool",
            "tool_call_id": call_id,
            "content": (
                f"[execution recovery] No result was recorded for '{fn_name}'. {reason} "
                "Do not assume the operation succeeded or failed; inspect current state before retrying."
            ),
        })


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


def init(restore_checkpoint: bool = True):
    global ctx, INITIALIZED
    INITIALIZED = True
    ctx = context_window(system_message=_build_system_prompt(), max_len=get_setting()["context"]["max_len"])
    if restore_checkpoint and os.path.exists(_CHECKPOINT_PATH):
        try:
            with open(_CHECKPOINT_PATH, "r", encoding="utf-8") as f:
                record = json.load(f)
            history = record.get("history") if isinstance(record, dict) else None
            if isinstance(history, list) and all(isinstance(m, dict) and "role" in m for m in history):
                ctx.set_history(history)
                _repair_pending_tool_calls(
                    "The process restarted before this tool result was checkpointed. "
                    "The operation may have partially completed; verify its effects before retrying."
                )
                _announce_status(f"[recovery] restored {len(ctx.history)} message(s) from the previous session")
            else:
                _announce_status("[recovery] ignored an invalid session checkpoint")
        except Exception as exc:
            _announce_status(f"[recovery] could not restore session checkpoint: {type(exc).__name__}: {exc}")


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


def _normalize_tool_result(value) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        return str(value)


def _dispatch_tool_safely(fn_name: str, fn_args: str) -> str:
    try:
        return _normalize_tool_result(dispatch(fn_name, fn_args, ALL_REGISTRY))
    except Exception as exc:
        return (
            f"Tool execution error ({type(exc).__name__}): {exc} "
            "The operation may have partially completed; inspect current state before retrying."
        )


def _execute_tool_calls(
    tool_calls: list[dict],
    on_result=None,
) -> list[tuple[str, str]]:
    """Execute a tool batch, isolating failures and checkpointing each completed result."""
    prepared = []
    for index, call in enumerate(tool_calls):
        fn = call.get("function") or {}
        fn_name = str(fn.get("name") or "")
        fn_args_value = fn.get("arguments")
        fn_args = fn_args_value if isinstance(fn_args_value, str) else json.dumps(fn_args_value or {}, ensure_ascii=False)
        call_id = str(call.get("id") or f"call_{index}")
        parsed = _parse_args_safe(fn_args)
        try:
            safe = parsed is not None and is_parallel_safe(fn_name, parsed)
        except Exception:
            safe = False
        prepared.append((index, call_id, fn_name, fn_args, parsed, bool(safe)))

    results: list[tuple[str, str] | None] = [None] * len(prepared)
    refresh_needed = False
    was_playing = False
    try:
        was_playing = interface.stop_animation()
    except Exception:
        pass

    heartbeat = _ProgressHeartbeat()
    try:
        for _, _, fn_name, fn_args, _, _ in prepared:
            shown_args = fn_args.replace("\n", " ")
            if len(shown_args) > 220:
                shown_args = shown_args[:217] + "..."
            sys.stdout.write(f"{interface.DIM}[tool] {fn_name}({shown_args}){interface.RESET}\n")
        sys.stdout.flush()

        def publish(slot: int, call_id: str, result: str) -> None:
            results[slot] = (call_id, result)
            if on_result is not None:
                on_result(call_id, result)

        i = 0
        while i < len(prepared):
            item = prepared[i]
            if not item[5]:
                slot, call_id, fn_name, fn_args, parsed, _ = item
                heartbeat.update(f"tool '{fn_name}' is still running")
                result = _dispatch_tool_safely(fn_name, fn_args)
                publish(slot, call_id, result)
                if (
                    fn_name == "save_skill"
                    or (fn_name == "skill" and (parsed or {}).get("action") == "save")
                    or (fn_name == "mcp" and (parsed or {}).get("action") in ("add", "remove"))
                ):
                    refresh_needed = True
                i += 1
                continue

            j = i
            while j < len(prepared) and prepared[j][5]:
                j += 1
            run = prepared[i:j]

            # Deduplicate only calls explicitly classified as parallel-safe/read-only.
            unique: dict[tuple[str, str], tuple[str, str]] = {}
            key_per_slot: list[tuple[str, str]] = []
            for _, _, fn_name, fn_args, parsed, _ in run:
                canonical = json.dumps(parsed, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                key = (fn_name, canonical)
                key_per_slot.append(key)
                unique.setdefault(key, (fn_name, fn_args))

            unique_results: dict[tuple[str, str], str] = {}
            unique_items = list(unique.items())
            heartbeat.update(f"running {len(unique_items)} parallel read-only tool call(s)")
            if len(unique_items) == 1:
                key, (fn_name, fn_args) = unique_items[0]
                unique_results[key] = _dispatch_tool_safely(fn_name, fn_args)
            else:
                with ThreadPoolExecutor(max_workers=min(8, len(unique_items))) as executor:
                    futures = {
                        key: executor.submit(_dispatch_tool_safely, fn_name, fn_args)
                        for key, (fn_name, fn_args) in unique_items
                    }
                    # Resolve in submission order to preserve deterministic tool-message order.
                    for key, future in futures.items():
                        try:
                            unique_results[key] = future.result()
                        except Exception as exc:
                            unique_results[key] = f"Tool execution error ({type(exc).__name__}): {exc}"

            for offset, (slot, call_id, fn_name, _, parsed, _) in enumerate(run):
                key = key_per_slot[offset]
                publish(slot, call_id, unique_results[key])
                if (
                    fn_name == "save_skill"
                    or (fn_name == "skill" and (parsed or {}).get("action") == "save")
                    or (fn_name == "mcp" and (parsed or {}).get("action") in ("add", "remove"))
                ):
                    refresh_needed = True
            i = j
    finally:
        heartbeat.close()
        if was_playing:
            try:
                interface.play_animation()
            except Exception:
                pass

    if refresh_needed:
        refresh_system_prompt()
    return [item if item is not None else (prepared[i][1], "Tool result was not recorded.") for i, item in enumerate(results)]


def _announce_continue(idx: int, total: int, reason: str) -> None:
    _announce_status(f"[auto-continue {idx}/{total}] {reason}")


def _announce_progress(completed: int, elapsed: float) -> None:
    _announce_status(
        f"[working] {completed} tool call(s) completed ({elapsed:.0f}s elapsed); continuing..."
    )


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


def _chat_impl(content="hi", tier=None, max_steps=None):
    """Run one agent turn. User input and completed work are never rolled back on errors."""
    try:
        sync_runtime_settings()
        cfg = get_setting()
        tier = cfg.get("chat", {}).get("tier") if tier is None else tier
        max_steps = cfg.get("chat", {}).get("max_steps", 12) if max_steps is None else max_steps
        max_steps = max(1, int(max_steps))
        auto_continue = bool(cfg.get("auto_continue", False))
        max_cont = max(0, int(cfg.get("chat", {}).get("max_continuations", 3)))
    except Exception as exc:
        return {"reasoning": "", "content": f"Configuration error: {type(exc).__name__}: {exc}"}

    continuations = 0
    steps_used = 0
    accum_reasoning: list[str] = []
    accum_content: list[str] = []
    last_tool_sig: str | None = None
    repeat_tool_batches = 0
    tool_chain_delay_pending = False

    try:
        if not INITIALIZED or ctx is None:
            init()
        _maybe_compact_ctx()

        # Append once. No error path below removes this user message.
        ctx.add("user", content=content)

        while steps_used < max_steps:
            # Pace only model turns that follow tool execution. The initial user
            # request and non-tool continuations are not delayed.
            if tool_chain_delay_pending:
                time.sleep(TOOL_CHAIN_DELAY_SECONDS)
                tool_chain_delay_pending = False

            steps_used += 1
            sync_runtime_settings()
            request_payload = dict(payload)
            request_payload["messages"] = ctx.build()
            request_payload["tools"] = _get_active_tools()
            use_stream = bool(request_payload.get("stream", False))

            status, error_text, msg, finish_reason = _request_completion(
                nvidia_url,
                headers,
                request_payload,
                TIMEOUT,
                stream=use_stream,
            )
            if status != 200:
                error_message = f"HTTP {status}: {error_text[:500]}"
                ctx.add("assistant", f"[API request failed] {error_message}")
                ctx.prune_images()
                return {"reasoning": "", "content": error_message}

            tool_calls = msg.get("tool_calls") or []
            if not tool_calls:
                bot_reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
                bot_content = msg.get("content") or ""
                if bot_reasoning:
                    accum_reasoning.append(str(bot_reasoning))
                if bot_content:
                    accum_content.append(str(bot_content))

                if finish_reason == "length":
                    if auto_continue and continuations < max_cont:
                        continuations += 1
                        _announce_continue(continuations, max_cont, "truncated (length), continuing...")
                        if bot_content:
                            ctx.add("assistant", bot_content)
                        ctx.add("user", "Continue strictly from where you stopped without repeating.")
                        if steps_used >= max_steps:
                            steps_used = max(0, max_steps - 1)
                        continue
                    if not auto_continue and bot_content:
                        accum_content.append("\n\n[truncated -- enable /auto_continue to resume automatically]")

                elif not str(bot_content).strip() and auto_continue and continuations < max_cont:
                    continuations += 1
                    _announce_continue(continuations, max_cont, "empty reply, requesting final answer...")
                    ctx.add("user", "Provide your final response to the user now.")
                    if steps_used >= max_steps:
                        steps_used = max(0, max_steps - 1)
                    continue

                final_content = "".join(accum_content)
                ctx.add("assistant", bot_content)
                ctx.prune_images()
                return {"reasoning": "\n".join(accum_reasoning), "content": final_content}

            sig = _tool_batch_sig(tool_calls)
            if sig == last_tool_sig:
                repeat_tool_batches += 1
            else:
                last_tool_sig = sig
                repeat_tool_batches = 0

            # Persist the assistant tool-call request before executing any side effects.
            ctx.append_msg({
                "role": "assistant",
                "content": msg.get("content") or "",
                "tool_calls": tool_calls,
            })

            def record_tool_result(call_id: str, result: str) -> None:
                ctx.append_msg({
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": result,
                })

            _execute_tool_calls(tool_calls, on_result=record_tool_result)
            # Apply the delay once before the next model inference, not between
            # individual local tool calls (which do not consume model RPM).
            tool_chain_delay_pending = True

            pending_imgs = pop_pending_images()
            if pending_imgs:
                parts: list[dict] = [
                    {"type": "text", "text": "Attached visual capture(s): " + ", ".join(lbl for lbl, _, _ in pending_imgs)}
                ]
                for _, mime, b64 in pending_imgs:
                    parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
                ctx.append_msg({"role": "user", "content": parts})

            if steps_used >= max_steps:
                if auto_continue and continuations < max_cont:
                    if repeat_tool_batches >= 2:
                        note = "max tool steps reached (auto-continue stopped: repeated identical tool call loop)"
                        ctx.add("assistant", note)
                        ctx.prune_images()
                        return {"reasoning": "\n".join(accum_reasoning), "content": note}
                    continuations += 1
                    _maybe_compact_ctx()
                    _announce_continue(continuations, max_cont, "max tool steps reached, continuing...")
                    ctx.add("user", "Continue finishing the current task from where you left off. Do not repeat completed steps.")
                    steps_used = 0

        note = "max tool steps reached"
        ctx.add("assistant", note)
        ctx.prune_images()
        return {"reasoning": "\n".join(accum_reasoning), "content": note}

    except KeyboardInterrupt:
        if ctx is not None:
            _repair_pending_tool_calls(
                "Execution was interrupted. The operation may have partially completed; inspect current state before retrying."
            )
            ctx.prune_images()
        return {
            "reasoning": "",
            "content": "Execution interrupted. Your message and completed tool results were preserved.",
        }
    except Exception as exc:
        if ctx is not None:
            _repair_pending_tool_calls(
                "Execution stopped after an unexpected error. The operation may have partially completed; inspect current state before retrying."
            )
            ctx.prune_images()
            # Keep a visible trace in history so the next turn has the failure context.
            ctx.add("assistant", f"[execution error] {type(exc).__name__}: {exc}")
        return {"reasoning": "", "content": f"\033[33mERROR\033[0m {type(exc).__name__}: {exc}"}



_CHAT_LOCK = threading.Lock()

def chat(content="hi", tier=None, max_steps=None):
    """Serialize chat turns because context and request payload are shared module state."""
    if not _CHAT_LOCK.acquire(blocking=False):
        return {"reasoning": "", "content": "Another request is already executing. Your new message was not submitted; try again when it finishes."}
    try:
        return _chat_impl(content=content, tier=tier, max_steps=max_steps)
    finally:
        _CHAT_LOCK.release()
