import os
import sys

if hasattr(sys.stdin, "reconfigure"):
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from rich.console import Console
from rich.markdown import Markdown
from rich.markup import escape
from rich.table import Table

import interface
from api_call import chat, clear_history, list_saved_chats, load_chat, refresh_system_prompt, save_chat, sync_runtime_settings
from mcp_client import _compact_param_sig, mcp_manager
from models import NVIDIA_MODELS, fetch_live_models, get_model_catalog, resolve_model
from settings import (
    SETTING_SPECS,
    flat_settings,
    get_setting,
    get_setting_value,
    reset_settings,
    save_setting,
    set_setting_value,
)

cs = Console()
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

COMMANDS = [
    {"cmd": "/help", "desc": "Show all slash commands and usage", "tab_insert": "/help", "needs_arg": False},
    {"cmd": "/model", "desc": "Switch model or list free NVIDIA models (/model <id|#>)", "tab_insert": "/model ", "needs_arg": False},
    {"cmd": "/models", "desc": "Show NVIDIA models table (/models [refresh|all])", "tab_insert": "/models ", "needs_arg": False},
    {"cmd": "/mcp", "desc": "Manage MCP servers (/mcp [list|add|remove|connect|tools|disconnect|reload])", "tab_insert": "/mcp ", "needs_arg": False},
    {"cmd": "/set", "desc": "Configure any setting (/set <key> <value>)", "tab_insert": "/set ", "needs_arg": True},
    {"cmd": "/config", "desc": "Show all current settings and descriptions", "tab_insert": "/config", "needs_arg": False},
    {"cmd": "/thinking", "desc": "Toggle model reasoning/thinking mode", "tab_insert": "/thinking", "needs_arg": False},
    {"cmd": "/show_thinking", "desc": "Toggle displaying model reasoning blocks", "tab_insert": "/show_thinking", "needs_arg": False},
    {"cmd": "/animation", "desc": "Toggle waiting spinner animation", "tab_insert": "/animation", "needs_arg": False},
    {"cmd": "/allow_all", "desc": "Toggle auto-approving file & command prompts", "tab_insert": "/allow_all", "needs_arg": False},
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
            print(f"{interface.YELLOW}Note: live model refresh failed ({err}); using cached catalog.{interface.RESET}")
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
    print(f"{interface.DIM}Switch with: /model <id or #>  |  Refresh live list: /models refresh{interface.RESET}")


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
        print(f"{interface.YELLOW}No MCP servers configured in mcp.json.{interface.RESET}")
        print(f"{interface.DIM}Add one: /mcp add <name> <http_url_or_cmd> [args...]{interface.RESET}")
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
        print(f"{interface.YELLOW}MCP error: {e}{interface.RESET}")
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
            print(f"{interface.GREEN}Reloaded mcp.json ({len(mcp_manager.configured_servers())} server(s)).{interface.RESET}")
            return True
        if sub == "add":
            if len(tokens) < 4:
                print(f"{interface.YELLOW}Usage: /mcp add <name> <http_url_or_command> [args...]{interface.RESET}")
                return True
            sname = tokens[2]
            target = tokens[3]
            extra = tokens[4:]
            if target.startswith(("http://", "https://")):
                spec = {"url": target}
            else:
                spec = {"command": target, "args": extra}
            out = mcp_manager.add_server(sname, spec)
            refresh_system_prompt()
            color = interface.GREEN if not out.startswith("Error:") else interface.YELLOW
            print(f"{color}{out}{interface.RESET}")
            return True
        if sub == "remove":
            if len(tokens) < 3:
                print(f"{interface.YELLOW}Usage: /mcp remove <name>{interface.RESET}")
                return True
            out = mcp_manager.remove_server(tokens[2])
            refresh_system_prompt()
            color = interface.GREEN if not out.startswith("Error:") else interface.YELLOW
            print(f"{color}{out}{interface.RESET}")
            return True
        if sub in ("connect", "tools"):
            if len(tokens) < 3:
                print(f"{interface.YELLOW}Usage: /mcp {sub} <name>{interface.RESET}")
                return True
            _print_mcp_tools(tokens[2], refresh=(sub == "connect"))
            return True
        if sub == "disconnect":
            sname = tokens[2] if len(tokens) > 2 else ""
            print(mcp_manager.disconnect(sname))
            return True
        print(f"{interface.YELLOW}Unknown /mcp subcommand '{sub}'. Try: list, add, remove, connect, tools, disconnect, reload.{interface.RESET}")
        return True
    if cmd == "/config":
        _print_settings()
        return True
    if cmd in ("/thinking", "/show_thinking", "/animation", "/allow_all"):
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
        color = interface.GREEN if ok else interface.YELLOW
        print(f"{color}{msg_out}{interface.RESET}")
        return True
    if cmd == "/load_chat":
        if len(parts) == 1:
            chats = list_saved_chats()
            if not chats:
                print(f"{interface.YELLOW}No saved chats found in chats/.{interface.RESET}")
            else:
                print("Saved chats: " + ", ".join(f"{c['name']} ({c['count']} msgs)" for c in chats))
                print("Usage: /load_chat <name>")
            return True
        name = raw.split(None, 1)[1].strip()
        ok, msg_out = load_chat(name)
        color = interface.GREEN if ok else interface.YELLOW
        print(f"{color}{msg_out}{interface.RESET}")
        return True
    if cmd == "/reset_settings":
        reset_settings()
        sync_runtime_settings()
        print("All settings reset to defaults.")
        return True
    if cmd == "/models":
        arg = parts[1].lower() if len(parts) > 1 else ""
        if arg == "refresh":
            _print_models(_get_models(force_refresh=True))
        elif arg == "all":
            _print_models(_get_models(force_refresh=True, include_all=True))
        else:
            _print_models(_get_models())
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
            print(f"{interface.YELLOW}Model switch error: {err}{interface.RESET}")
            return True
        save_setting(model=resolved)
        sync_runtime_settings()
        desc = NVIDIA_MODELS.get(resolved, {}).get("desc", "Custom / provider model")
        print(f"{interface.GREEN}Switched model -> {resolved}{interface.RESET}")
        print(f"{interface.DIM}{desc}{interface.RESET}")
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
                    print(f"{interface.DIM}{desc}{interface.RESET}")
            except KeyError:
                print(f"{interface.YELLOW}Unknown setting '{key}'. Use /set to list all keys.{interface.RESET}")
            return True
        raw_val = parts[2]
        try:
            new_val = set_setting_value(key, raw_val)
            sync_runtime_settings()
            print(f"{interface.GREEN}Saved {key} = {new_val}{interface.RESET}")
        except Exception as e:
            print(f"{interface.YELLOW}Setting error: {e}{interface.RESET}")
        return True

    print(f"{interface.YELLOW}Unknown command '{parts[0]}'. Type /help or / to see commands.{interface.RESET}")
    return True


def main() -> None:
    try:
        sys.stdout.write(f"{interface.SKY_BLUE}{banner}\n\n{interface.RESET}")
        sys.stdout.write(f"{interface.DIM}Type / for commands & dropdown autocomplete, or /model to switch NVIDIA models.{interface.RESET}\n\n")
        sys.stdout.flush()
        prompt_str = f"{interface.DEEP_SKY}{interface.BOLD}<user>: {interface.RESET}"
        while True:
            mes = interface.read_prompt_with_dropdown(prompt_str, 8, get_completions)
            if not mes.strip():
                continue
            if command_fit(mes):
                continue
            interface.play_animation()
            response = chat(mes)
            interface.stop_animation()
            if "content" not in response or "reasoning" not in response:
                continue
            if get_setting()["show_thinking"] and response["reasoning"]:
                sys.stdout.write(f"{interface.DIM}{response['reasoning']}{interface.RESET}\n")
                sys.stdout.flush()
            sys.stdout.write(f"{interface.CYAN}{interface.BOLD}<bot>: {interface.RESET}")
            sys.stdout.flush()
            cs.print(Markdown(response["content"]))
            sys.stdout.flush()
    except (EOFError, KeyboardInterrupt):
        interface.stop_animation()
        mcp_manager.close_all()
        print("\nbye")


if __name__ == "__main__":
    main()
