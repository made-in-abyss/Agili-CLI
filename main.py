from api_call import chat, payload
from settings import get_setting, save_setting
from rich.console import Console
from rich.markdown import Markdown
import os,threading
import sys
import interface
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

def command_fit(msg):
    cmd_list = get_setting()["commands"]
    f = False
    split = str(msg).split()
    if split and split[0] in cmd_list:
        if split[0] == "/quit":
            exit(0)
        if split[0] == "/thinking":
            f = True
            get_setting()["thinking"] = not get_setting()["thinking"]
            payload["chat_template_kwargs"]["enable_thinking"] = get_setting()["thinking"]
            save_setting(thinking=get_setting()["thinking"])
            print(f"thinking: {get_setting()['thinking']}")
        if split[0] == "/model":
            f = True
            print(f"model: {get_setting()['model']}")
    return f

try:
    sys.stdout.write(f"{interface.SKY_BLUE}{banner}\n\n{interface.RESET}")
    sys.stdout.flush
    while True:
        sys.stdout.write(f"{interface.DEEP_SKY}{interface.BOLD}<user>: {interface.RESET}")
        sys.stdout.flush()
        mes = str(input())
        f = command_fit(mes)
        if f: continue
        response = chat(mes)
        if "content" not in response or "reasoning" not in response: continue
        sys.stdout.write(f"{interface.DIM}{response["reasoning"]}{interface.RESET}\n")
        sys.stdout.flush()
        sys.stdout.write(f"{interface.CYAN}{interface.BOLD}<bot>: {interface.RESET}")
        cs.print(Markdown(response["content"]))
        sys.stdout.flush()
except (EOFError, KeyboardInterrupt):
    print("\nbye")