import os,threading,shutil,sys,random
from api_call import clear_history, list_saved_chats, load_chat, refresh_system_prompt, save_chat, sync_runtime_settings
from mcp_client import _compact_param_sig, _normalize_stdio_spec, mcp_manager
from models import NVIDIA_MODELS, fetch_live_models, get_model_catalog, resolve_model
from rich.console import Console
from rich.markdown import Markdown
from rich.markup import escape
from rich.table import Table
cs = Console()
from settings import (
    SETTING_SPECS,
    flat_settings,
    get_setting,
    get_setting_value,
    reset_settings,
    save_setting,
    set_setting_value,
)
from settings import get_setting
if os.name == "nt":
    os.system("")
    
banner = r"""
  ________________________________________________________________________________________
[]                                                                                        []
|    ▄▄                  ██     ▄▄▄▄         ██                  ▄▄▄▄   ▄▄         ▄▄▄▄▄▄  |
|   ████                 ▀▀     ▀▀██         ▀▀                ██▀▀▀▀█  ██         ▀▀██▀▀  |
|   ████     ▄███▄██   ████       ██       ████               ██▀       ██           ██    |
|  ██  ██   ██▀  ▀██     ██       ██         ██               ██        ██           ██    |
|  ██████   ██    ██     ██       ██         ██      █████    ██▄       ██           ██    |
| ▄██  ██▄  ▀██▄▄███  ▄▄▄██▄▄▄    ██▄▄▄   ▄▄▄██▄▄▄             ██▄▄▄▄█  ██▄▄▄▄▄▄   ▄▄██▄▄  |
| ▀▀    ▀▀   ▄▀▀▀ ██  ▀▀▀▀▀▀▀▀     ▀▀▀▀   ▀▀▀▀▀▀▀▀               ▀▀▀▀   ▀▀▀▀▀▀▀▀   ▀▀▀▀▀▀  |
|            ▀████▀▀          github.com/made-in-abyss/                                    |
[]________________________________________________________________________________________[]                                                                                          
"""

CODE = "\033[7m"
RESET = "\033[0m"
BOLD = "\033[1m"
UNDERLINE = "\033[4m"
CYAN = "\033[36m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
DIM = "\033[2m"
HIDE_CURSOR = "\033[?25l"
SHOW_CURSOR = "\033[?25h"
CLEAR_LINE = "\033[2K"
BG_BLUE = "\033[44m"
LAVENDER = "\033[38;5;141m"
SKY_BLUE = "\033[38;5;111m"
DEEP_SKY = "\033[38;5;39m"

playing = False
frame = ["*","**","***","****"]
messages = ["'Cho doi la hanh phuc' - A quote.", "I am thinking hard.", "Doing stuff.", "Anything new today?", "Panic! At The Disco - High Hopes.",
            "Larp it til' u make it.", "We can go up-up-up."]
debounce = 0
_t = None
_stop_event = threading.Event()
cur_mess = messages[1]
def _loop():
    global debounce,cur_mess
    idx = 0
    debounce = 0
    cur_mess = ""
    sys.stdout.write(HIDE_CURSOR)
    sys.stdout.flush()
    try:
        while playing and not _stop_event.is_set():
            if debounce <= 0:
                cur_mess = random.choice(messages)
                debounce = random.randint(15, 25)
            sys.stdout.write(f"\r{CYAN}{frame[idx]}{RESET}\n\r{DIM}{cur_mess}{RESET}")
            sys.stdout.flush()
            idx = (idx + 1) % len(frame)
            debounce -= 1
            interrupted = _stop_event.wait(0.2)
            sys.stdout.write(f"\r{CLEAR_LINE}\033[1A\r{CLEAR_LINE}")
            sys.stdout.flush()
            if interrupted:
                break
    finally:
        sys.stdout.write(SHOW_CURSOR)
        sys.stdout.flush()

def play_animation():
    global playing, _t
    if not get_setting().get("animation", True) or playing:
        return
    _stop_event.clear()
    playing = True
    _t = threading.Thread(target=_loop, daemon=True)
    _t.start()

def stop_animation() -> bool:
    global playing, _t
    was_playing = playing
    playing = False
    _stop_event.set()
    if _t and _t is not threading.current_thread():
        _t.join()
    _t = None
    return was_playing


_INPUT_HISTORY: list[str] = []


def _truncate_vis(text: str, max_len: int) -> str:
    if max_len <= 0:
        return ""
    if len(text) <= max_len:
        return text
    return text[: max(1, max_len - 1)] + "…" if max_len > 1 else text[:1]


def read_prompt_with_dropdown(prompt_text: str, prompt_visible_len: int, completion_fn) -> str:
    """Read user input with a live slash-command dropdown on Windows TTY, falling back to input()."""
    if os.name != "nt" or not sys.stdin.isatty() or not sys.stdout.isatty():
        sys.stdout.write(prompt_text)
        sys.stdout.flush()
        return str(input())

    import msvcrt

    buf = ""
    cursor = 0
    selected = 0
    scroll = 0
    dismissed = False
    rendered_rows = 0
    prev_cursor_row = 0
    hist_idx = len(_INPUT_HISTORY)
    draft = ""
    max_visible = 8

    def _cols() -> int:
        return max(40, shutil.get_terminal_size((100, 24)).columns)

    def _end_row(total_len: int, cols: int) -> int:
        return (total_len - 1) // cols if total_len > 0 else 0

    def reset_prompt_area():
        nonlocal rendered_rows, prev_cursor_row
        if prev_cursor_row > 0:
            sys.stdout.write(f"\033[{prev_cursor_row}A")
        sys.stdout.write("\r\033[J")
        rendered_rows = 0
        prev_cursor_row = 0

    def get_items():
        if dismissed or not buf.startswith("/"):
            return []
        return completion_fn(buf) or []

    def render():
        nonlocal selected, scroll, rendered_rows, prev_cursor_row
        cols = _cols()
        reset_prompt_area()
        sys.stdout.write(f"\r{prompt_text}{buf}")

        total_len = prompt_visible_len + len(buf)
        end_row = _end_row(total_len, cols)
        items = get_items()
        if items:
            if selected >= len(items):
                selected = len(items) - 1
            if selected < 0:
                selected = 0
            if selected < scroll:
                scroll = selected
            elif selected >= scroll + max_visible:
                scroll = selected - max_visible + 1
            visible = items[scroll : scroll + max_visible]

            label_w = min(36, max(16, max(len(it["label"]) for it in visible) + 1))
            desc_max = max(10, cols - label_w - 8)
            rows: list[str] = []
            for idx_in_slice, it in enumerate(visible):
                real_idx = scroll + idx_in_slice
                lbl = _truncate_vis(it["label"], label_w).ljust(label_w)
                dsc = _truncate_vis(it.get("desc", ""), desc_max)
                if real_idx == selected:
                    rows.append(f"  {BG_BLUE}{BOLD}> {lbl}{RESET} {SKY_BLUE}{dsc}{RESET}")
                else:
                    rows.append(f"    {CYAN}{lbl}{RESET} {DIM}{dsc}{RESET}")
            hint = _truncate_vis(
                f"  [Up/Down] select  [Tab] complete  [Enter] run  [Esc] close  ({selected + 1}/{len(items)})",
                cols - 2,
            )
            rows.append(f"{DIM}{hint}{RESET}")
            for row in rows:
                sys.stdout.write(f"\n\r{CLEAR_LINE}{row}")
            sys.stdout.write(f"\033[{len(rows)}A")
            rendered_rows = len(rows)

        cursor_pos = prompt_visible_len + cursor
        if cursor == len(buf):
            target_row = end_row
            if items:
                end_col = ((total_len - 1) % cols) + 1 if total_len > 0 else 0
                sys.stdout.write(f"\r\033[{min(cols, end_col + 1)}G")
        else:
            target_row = cursor_pos // cols
            target_col = cursor_pos % cols
            up = end_row - target_row
            if up > 0:
                sys.stdout.write(f"\033[{up}A")
            sys.stdout.write(f"\r\033[{target_col + 1}G")
        prev_cursor_row = target_row
        sys.stdout.flush()

    render()
    while True:
        ch = msvcrt.getwch()

        # Extended keys (arrows, Home, End, Delete)
        if ch in ("\x00", "\xe0"):
            code = msvcrt.getwch()
            items = get_items()
            if code == "H":  # Up
                if items:
                    selected = (selected - 1) % len(items)
                elif _INPUT_HISTORY and hist_idx > 0:
                    if hist_idx == len(_INPUT_HISTORY):
                        draft = buf
                    hist_idx -= 1
                    buf = _INPUT_HISTORY[hist_idx]
                    cursor = len(buf)
                    dismissed = True
                render()
            elif code == "P":  # Down
                if items:
                    selected = (selected + 1) % len(items)
                elif hist_idx < len(_INPUT_HISTORY):
                    hist_idx += 1
                    buf = draft if hist_idx == len(_INPUT_HISTORY) else _INPUT_HISTORY[hist_idx]
                    cursor = len(buf)
                    dismissed = True
                render()
            elif code == "K":  # Left
                if cursor > 0:
                    cursor -= 1
                render()
            elif code == "M":  # Right
                if cursor < len(buf):
                    cursor += 1
                render()
            elif code == "G":  # Home
                cursor = 0
                render()
            elif code == "O":  # End
                cursor = len(buf)
                render()
            elif code == "S":  # Delete
                if cursor < len(buf):
                    buf = buf[:cursor] + buf[cursor + 1 :]
                render()
            continue

        if ch == "\x03":  # Ctrl+C
            reset_prompt_area()
            sys.stdout.write(f"\r{prompt_text}{buf}\n")
            sys.stdout.flush()
            raise KeyboardInterrupt

        if ch in ("\x04", "\x1a"):  # Ctrl+D / Ctrl+Z
            reset_prompt_area()
            sys.stdout.write(f"\r{prompt_text}{buf}\n")
            sys.stdout.flush()
            raise EOFError

        if ch == "\x1b":  # Esc
            if not dismissed and buf.startswith("/"):
                dismissed = True
                render()
            continue

        if ch == "\t":  # Tab autocomplete
            if not buf.startswith("/"):
                continue
            dismissed = False
            items = get_items()
            if items:
                item = items[selected]
                comp = item.get("tab_insert", item["insert"])
                buf = comp
                cursor = len(buf)
                selected = 0
                scroll = 0
            render()
            continue

        if ch in ("\r", "\n"):  # Enter
            items = get_items()
            completed = False
            if items:
                item = items[selected]
                if buf.strip() != item["insert"].strip():
                    if item.get("needs_arg"):
                        buf = item["insert"]
                        cursor = len(buf)
                        selected = 0
                        scroll = 0
                        render()
                        continue
                    buf = item["insert"]
                    cursor = len(buf)
                    completed = True
            if rendered_rows == 0 and cursor == len(buf) and not completed:
                sys.stdout.write("\n")
            else:
                reset_prompt_area()
                sys.stdout.write(f"\r{prompt_text}{buf}\n")
            sys.stdout.flush()
            if buf.strip() and (not _INPUT_HISTORY or _INPUT_HISTORY[-1] != buf):
                _INPUT_HISTORY.append(buf)
            return buf

        if ch in ("\x08", "\x7f"):  # Backspace
            if cursor > 0:
                buf = buf[: cursor - 1] + buf[cursor:]
                cursor -= 1
                selected = 0
                scroll = 0
                if buf == "/" or not buf:
                    dismissed = False
            render()
            continue

        if ch.isprintable():
            # Fast append when typing/pasting at the end without an active slash dropdown
            if cursor == len(buf) and rendered_rows == 0 and not (buf + ch).startswith("/"):
                buf += ch
                cursor += 1
                prev_cursor_row = _end_row(prompt_visible_len + len(buf), _cols())
                sys.stdout.write(ch)
                sys.stdout.flush()
                continue
            buf = buf[:cursor] + ch + buf[cursor:]
            cursor += 1
            selected = 0
            scroll = 0
            if buf == "/":
                dismissed = False
            render()


COMMANDS = [
    {"cmd": "/help", "desc": "Show all slash commands and usage", "tab_insert": "/help", "needs_arg": False},
    {"cmd": "/model", "desc": "Switch model or list free NVIDIA models (/model <id|#>)", "tab_insert": "/model ", "needs_arg": False},
    {"cmd": "/mcp", "desc": "Manage MCP servers (/mcp [list|add|remove|connect|tools|disconnect|reload])", "tab_insert": "/mcp ", "needs_arg": False},
    {"cmd": "/set", "desc": "Configure any setting (/set <key> <value>)", "tab_insert": "/set ", "needs_arg": True},
    {"cmd": "/config", "desc": "Show all current settings and descriptions", "tab_insert": "/config", "needs_arg": False},
    {"cmd": "/thinking", "desc": "Toggle model reasoning/thinking mode", "tab_insert": "/thinking", "needs_arg": False},
    {"cmd": "/show_thinking", "desc": "Toggle displaying model reasoning blocks", "tab_insert": "/show_thinking", "needs_arg": False},
    {"cmd": "/animation", "desc": "Toggle waiting spinner animation", "tab_insert": "/animation", "needs_arg": False},
    {"cmd": "/allow_all", "desc": "Toggle auto-approving file & command prompts", "tab_insert": "/allow_all", "needs_arg": False},
    {"cmd": "/auto_continue", "desc": "Toggle auto-continue on truncation/empty/max_steps", "tab_insert": "/auto_continue", "needs_arg": False},
    {"cmd": "/clear", "desc": "Clear conversation history", "tab_insert": "/clear", "needs_arg": False},
    {"cmd": "/save_chat", "desc": "Save ctx.history to chats/<name>.json", "tab_insert": "/save_chat ", "needs_arg": True},
    {"cmd": "/load_chat", "desc": "Load ctx.history from chats/<name>.json", "tab_insert": "/load_chat ", "needs_arg": True},
    {"cmd": "/reset_settings", "desc": "Reset all settings back to defaults", "tab_insert": "/reset_settings", "needs_arg": False},
    {"cmd": "/quit", "desc": "Exit AgiliCLI", "tab_insert": "/quit", "needs_arg": False},
]

_MODEL_CACHE: list[dict] | None = None


def _get_models(force_refresh: bool = False, include_all: bool = False) -> list[dict]:
    global _MODEL_CACHE
    if _MODEL_CACHE is None and not force_refresh and not include_all:
        _MODEL_CACHE = get_model_catalog()
        return _MODEL_CACHE
    if force_refresh or include_all:
        cfg = get_setting()
        api_key = os.getenv(cfg.get("env_key", "NVIDIA_KEY"), "")
        catalog, err = fetch_live_models(cfg.get("api_url", ""), api_key, include_all=include_all)
        if err:
            print(f"{YELLOW}Note: live model refresh failed ({err}); using cached catalog.{RESET}")
        if not include_all:
            _MODEL_CACHE = catalog
        return catalog
    return _MODEL_CACHE or get_model_catalog()


def _print_models(catalog: list[dict]) -> None:
    current = get_setting().get("model", "")
    table = Table(title="NVIDIA Provider Models", show_lines=False, header_style="bold cyan")
    table.add_column("#", style="dim", width=3, justify="right")
    table.add_column("Model ID", style="bold")
    table.add_column("Tools", justify="center", width=5)
    table.add_column("Description")
    for idx, item in enumerate(catalog, 1):
        mid = item["id"]
        mark = "* " if mid == current else "  "
        style = "green" if mid == current else ""
        tools_tag = "yes" if item.get("tools", True) else "no"
        table.add_row(str(idx), f"{mark}{escape(mid)}", tools_tag, escape(item.get("desc", "")), style=style)
    cs.print(table)
    print(f"{DIM}Switch with: /model <id or #>  |  Refresh live list: /models refresh{RESET}")


def _print_settings() -> None:
    table = Table(title="AgiliCLI Settings (/set <key> <value>)", show_lines=False, header_style="bold cyan")
    table.add_column("Key", style="bold cyan")
    table.add_column("Value", style="green")
    table.add_column("Type", style="dim", width=6)
    table.add_column("Description")
    for key, val in flat_settings().items():
        spec = SETTING_SPECS.get(key)
        tname = spec[0].__name__ if spec else type(val).__name__
        desc = spec[1] if spec else ""
        val_repr = ", ".join(map(str, val)) if isinstance(val, list) else str(val)
        table.add_row(escape(key), escape(val_repr), escape(tname), escape(desc))
    cs.print(table)


def _print_help() -> None:
    table = Table(title="AgiliCLI Slash Commands", show_lines=False, header_style="bold cyan")
    table.add_column("Command", style="bold cyan")
    table.add_column("Description")
    for c in COMMANDS:
        table.add_row(escape(c["cmd"]), escape(c["desc"]))
    cs.print(table)


def _print_mcp_servers() -> None:
    infos = mcp_manager.list_servers_info()
    if not infos:
        print(f"{YELLOW}No MCP servers configured in mcp.json.{RESET}")
        print(f"{DIM}Add one: /mcp add <name> <http_url_or_cmd> [args...]{RESET}")
        return
    table = Table(title="Configured MCP Servers", show_lines=False, header_style="bold cyan")
    table.add_column("Server", style="bold cyan")
    table.add_column("Type", width=6)
    table.add_column("Status", width=10)
    table.add_column("Tools", justify="right", width=5)
    table.add_column("Command / URL")
    for i in infos:
        st_style = "green" if i["status"] == "connected" else "dim"
        tcnt = str(i["tools"]) if i["tools"] is not None else "-"
        table.add_row(
            escape(i["name"]),
            escape(i["transport"]),
            f"[{st_style}]{escape(i['status'])}[/{st_style}]",
            tcnt,
            escape(i["target"]),
        )
    cs.print(table)


def _print_mcp_tools(server: str, refresh: bool = False) -> None:
    try:
        client = mcp_manager.get_client(server)
        tools = client.list_tools(refresh=refresh)
    except Exception as e:
        print(f"{YELLOW}MCP error: {e}{RESET}")
        return
    table = Table(title=f"MCP Tools: {escape(server)} ({len(tools)})", show_lines=False, header_style="bold cyan")
    table.add_column("Tool", style="bold cyan")
    table.add_column("Params", style="green")
    table.add_column("Description")
    for t in tools:
        table.add_row(
            escape(str(t.get("name", "?"))),
            escape(_compact_param_sig(t.get("inputSchema"))),
            escape(" ".join(str(t.get("description") or "").split())[:100]),
        )
    cs.print(table)


def get_completions(buf: str) -> list[dict]:
    if not buf.startswith("/"):
        return []

    # Completing command name itself
    if " " not in buf:
        q = buf.lower()
        items = [
            {
                "insert": c["cmd"],
                "tab_insert": c["tab_insert"],
                "label": c["cmd"],
                "desc": c["desc"],
                "needs_arg": c["needs_arg"],
            }
            for c in COMMANDS
            if c["cmd"].startswith(q)
        ]
        if not items:
            items = [
                {
                    "insert": c["cmd"],
                    "tab_insert": c["tab_insert"],
                    "label": c["cmd"],
                    "desc": c["desc"],
                    "needs_arg": c["needs_arg"],
                }
                for c in COMMANDS
                if q[1:] in c["cmd"]
            ]
        return items

    cmd, rest = buf.split(" ", 1)
    cmd_l = cmd.lower()

    if cmd_l == "/model":
        q = rest.strip().lower()
        current = get_setting().get("model", "")
        catalog = _get_models()
        out = []
        for idx, m in enumerate(catalog, 1):
            mid = m["id"]
            desc = m.get("desc", "")
            if not q or q in mid.lower() or q in desc.lower() or q == str(idx):
                tag = "[active] " if mid == current else ""
                out.append({
                    "insert": f"/model {mid}",
                    "label": f"{idx}. {mid}",
                    "desc": f"{tag}{desc}",
                    "needs_arg": False,
                })
        return out

    if cmd_l == "/models":
        q = rest.strip().lower()
        opts = [
            ("refresh", "Re-fetch available models live from NVIDIA API"),
            ("all", "Show all raw models from NVIDIA API (including embeddings/guards)"),
        ]
        return [
            {"insert": f"/models {k}", "label": k, "desc": d, "needs_arg": False}
            for k, d in opts
            if not q or k.startswith(q)
        ]

    if cmd_l == "/mcp":
        sub_opts = [
            ("list", "Show configured MCP servers and status", False),
            ("add", "Add stdio/HTTP MCP server (/mcp add <name> <cmd_or_url> [args])", True),
            ("connect", "Connect to an MCP server and list tools", True),
            ("tools", "List tools exposed by an MCP server", True),
            ("disconnect", "Disconnect one or all MCP servers", False),
            ("remove", "Remove an MCP server from mcp.json", True),
            ("reload", "Reload mcp.json configuration", False),
        ]
        if " " not in rest:
            q = rest.strip().lower()
            return [
                {
                    "insert": f"/mcp {k}" + (" " if needs else ""),
                    "tab_insert": f"/mcp {k}" + (" " if needs else ""),
                    "label": k,
                    "desc": d,
                    "needs_arg": needs,
                }
                for k, d, needs in sub_opts
                if not q or k.startswith(q)
            ]
        sub, srest = rest.split(" ", 1)
        sub_l = sub.strip().lower()
        if sub_l in ("connect", "tools", "remove", "disconnect"):
            sq = srest.strip().lower()
            return [
                {
                    "insert": f"/mcp {sub_l} {i['name']}",
                    "label": i["name"],
                    "desc": f"[{i['transport']}, {i['status']}] {i['target']}",
                    "needs_arg": False,
                }
                for i in mcp_manager.list_servers_info()
                if not sq or sq in i["name"].lower()
            ]
        return []

    if cmd_l in ("/load_chat", "/save_chat"):
        q = rest.strip().lower()
        chats = list_saved_chats()
        if cmd_l == "/load_chat":
            return [
                {
                    "insert": f"/load_chat {c['name']}",
                    "label": c["name"],
                    "desc": f"{c['count']} msg(s)" + (f" | {c['saved_at']}" if c.get("saved_at") else ""),
                    "needs_arg": False,
                }
                for c in chats
                if not q or q in c["name"].lower()
            ]
        return [
            {
                "insert": f"/save_chat {c['name']}",
                "label": c["name"],
                "desc": f"Overwrite ({c['count']} msg(s))",
                "needs_arg": False,
            }
            for c in chats
            if not q or q in c["name"].lower()
        ]

    if cmd_l == "/set":
        if " " not in rest:
            q = rest.lower()
            flat = flat_settings()
            out = []
            for key, val in flat.items():
                if not q or q in key.lower():
                    desc = SETTING_SPECS.get(key, (str, ""))[1]
                    out.append({
                        "insert": f"/set {key} ",
                        "label": key,
                        "desc": f"= {val} | {desc}",
                        "needs_arg": True,
                    })
            return out

        key_part, val_part = rest.split(" ", 1)
        key = key_part.strip()
        vq = val_part.strip().lower()
        spec = SETTING_SPECS.get(key)
        expected_type = spec[0] if spec else None
        if expected_type is None:
            try:
                expected_type = type(get_setting_value(key))
            except KeyError:
                return []

        if expected_type is bool:
            return [
                {"insert": f"/set {key} {b}", "label": b, "desc": f"Set {key} to {b}", "needs_arg": False}
                for b in ("true", "false")
                if not vq or b.startswith(vq)
            ]
        if key == "model":
            current = get_setting().get("model", "")
            return [
                {
                    "insert": f"/set model {m['id']}",
                    "label": m["id"],
                    "desc": ("[active] " if m["id"] == current else "") + m.get("desc", ""),
                    "needs_arg": False,
                }
                for m in _get_models()
                if not vq or vq in m["id"].lower() or vq in m.get("desc", "").lower()
            ]
        return []

    return []


def _toggle_bool_setting(key: str) -> None:
    new_val = not bool(get_setting()[key])
    save_setting(**{key: new_val})
    sync_runtime_settings()
    print(f"{key}: {new_val}")


def command_fit(msg: str) -> bool:
    raw = str(msg).strip()
    if not raw.startswith("/"):
        return False

    parts = raw.split(None, 2)
    cmd = parts[0].lower()

    if cmd == "/quit":
        mcp_manager.close_all()
        sys.exit(0)
    if cmd == "/help":
        _print_help()
        return True
    if cmd == "/mcp":
        tokens = raw.split()
        sub = tokens[1].lower() if len(tokens) > 1 else "list"
        if sub == "list":
            _print_mcp_servers()
            return True
        if sub == "reload":
            mcp_manager.reload()
            refresh_system_prompt()
            print(f"{GREEN}Reloaded mcp.json ({len(mcp_manager.configured_servers())} server(s)).{RESET}")
            return True
        if sub == "add":
            if len(tokens) < 4:
                print(f"{YELLOW}Usage: /mcp add <name> <http_url_or_command> [args...]{RESET}")
                return True
            sname = tokens[2]
            rest_after_name = raw.split(None, 3)[3].strip()
            if rest_after_name.startswith(("http://", "https://")):
                spec = {"url": rest_after_name.split()[0]}
            else:
                spec = _normalize_stdio_spec(rest_after_name, None)
            out = mcp_manager.add_server(sname, spec)
            refresh_system_prompt()
            color = GREEN if not out.startswith("Error:") else YELLOW
            print(f"{color}{out}{RESET}")
            return True
        if sub == "remove":
            if len(tokens) < 3:
                print(f"{YELLOW}Usage: /mcp remove <name>{RESET}")
                return True
            out = mcp_manager.remove_server(tokens[2])
            refresh_system_prompt()
            color = GREEN if not out.startswith("Error:") else YELLOW
            print(f"{color}{out}{RESET}")
            return True
        if sub in ("connect", "tools"):
            if len(tokens) < 3:
                print(f"{YELLOW}Usage: /mcp {sub} <name>{RESET}")
                return True
            _print_mcp_tools(tokens[2], refresh=(sub == "connect"))
            return True
        if sub == "disconnect":
            sname = tokens[2] if len(tokens) > 2 else ""
            print(mcp_manager.disconnect(sname))
            return True
        print(f"{YELLOW}Unknown /mcp subcommand '{sub}'. Try: list, add, remove, connect, tools, disconnect, reload.{RESET}")
        return True
    if cmd == "/config":
        _print_settings()
        return True
    if cmd in ("/thinking", "/show_thinking", "/animation", "/allow_all", "/auto_continue"):
        _toggle_bool_setting(cmd[1:])
        return True
    if cmd == "/clear":
        clear_history()
        print("Conversation history cleared.")
        return True
    if cmd == "/save_chat":
        if len(parts) == 1:
            chats = list_saved_chats()
            print("Usage: /save_chat <name>")
            if chats:
                print("Saved chats: " + ", ".join(f"{c['name']} ({c['count']})" for c in chats))
            return True
        name = raw.split(None, 1)[1].strip()
        ok, msg_out = save_chat(name)
        color = GREEN if ok else YELLOW
        print(f"{color}{msg_out}{RESET}")
        return True
    if cmd == "/load_chat":
        if len(parts) == 1:
            chats = list_saved_chats()
            if not chats:
                print(f"{YELLOW}No saved chats found in chats/.{RESET}")
            else:
                print("Saved chats: " + ", ".join(f"{c['name']} ({c['count']} msgs)" for c in chats))
                print("Usage: /load_chat <name>")
            return True
        name = raw.split(None, 1)[1].strip()
        ok, msg_out = load_chat(name)
        color = GREEN if ok else YELLOW
        print(f"{color}{msg_out}{RESET}")
        return True
    if cmd == "/reset_settings":
        reset_settings()
        sync_runtime_settings()
        print("All settings reset to defaults.")
        return True
    if cmd == "/model":
        if len(parts) == 1:
            print(f"Current model: {get_setting()['model']}")
            _print_models(_get_models())
            return True
        query = raw.split(None, 1)[1].strip()
        catalog = _get_models()
        resolved, err = resolve_model(query, catalog)
        if not resolved:
            print(f"{YELLOW}Model switch error: {err}{RESET}")
            return True
        save_setting(model=resolved)
        sync_runtime_settings()
        desc = NVIDIA_MODELS.get(resolved, {}).get("desc", "Custom / provider model")
        print(f"{GREEN}Switched model -> {resolved}{RESET}")
        print(f"{DIM}{desc}{RESET}")
        return True
    if cmd == "/set":
        if len(parts) == 1:
            _print_settings()
            return True
        key = parts[1]
        if len(parts) == 2:
            try:
                cur = get_setting_value(key)
                desc = SETTING_SPECS.get(key, (type(cur), ""))[1]
                print(f"{key} = {cur} ({type(cur).__name__})")
                if desc:
                    print(f"{DIM}{desc}{RESET}")
            except KeyError:
                print(f"{YELLOW}Unknown setting '{key}'. Use /set to list all keys.{RESET}")
            return True
        raw_val = parts[2]
        try:
            new_val = set_setting_value(key, raw_val)
            sync_runtime_settings()
            print(f"{GREEN}Saved {key} = {new_val}{RESET}")
        except Exception as e:
            print(f"{YELLOW}Setting error: {e}{RESET}")
        return True

    print(f"{YELLOW}Unknown command '{parts[0]}'. Type /help or / to see commands.{RESET}")
    return True
