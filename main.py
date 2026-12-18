import sys

if hasattr(sys.stdin, "reconfigure"):
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from rich.console import Console
import interface
from api_call import chat
from mcp_client import mcp_manager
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


def main() -> None:
    try:
        sys.stdout.write(f"{interface.SKY_BLUE}{interface.banner}\n\n{interface.RESET}")
        sys.stdout.write(f"{interface.DIM}Type / for commands, or /model to switch models.{interface.RESET}\n\n")
        sys.stdout.flush()
        prompt_str = f"{interface.DEEP_SKY}{interface.BOLD}<user>: {interface.RESET}"
        while True:
            mes = interface.read_prompt_with_dropdown(prompt_str, 8, interface.get_completions)
            if not mes.strip():
                continue
            if interface.command_fit(mes):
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
            cs.print(interface.Markdown(response["content"]))
            sys.stdout.flush()
    except (EOFError, KeyboardInterrupt):
        interface.stop_animation()
        mcp_manager.close_all()
        print("\nbye")


if __name__ == "__main__":
    main()
