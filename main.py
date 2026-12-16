from api_call import chat, payload
from settings import SETTING, save_setting
from rich.console import Console
from rich.markdown import Markdown
import os
import sys
import interface
cs = Console()
banner = r"""
 $$$$$$\            $$\ $$\ $$\          $$$$$$\  $$\       $$$$$$\ 
$$  __$$\           \__|$$ |\__|        $$  __$$\ $$ |      \_$$  _|
$$ /  $$ | $$$$$$\  $$\ $$ |$$\         $$ /  \__|$$ |        $$ |  
$$$$$$$$ |$$  __$$\ $$ |$$ |$$ |$$$$$$\ $$ |      $$ |        $$ |  
$$  __$$ |$$ /  $$ |$$ |$$ |$$ |\______|$$ |      $$ |        $$ |  
$$ |  $$ |$$ |  $$ |$$ |$$ |$$ |        $$ |  $$\ $$ |        $$ |  
$$ |  $$ |\$$$$$$$ |$$ |$$ |$$ |        \$$$$$$  |$$$$$$$$\ $$$$$$\ 
\__|  \__| \____$$ |\__|\__|\__|         \______/ \________|\______|
          $$\   $$ |                                                
          \$$$$$$  |                                                
           \______/                                                 
"""

def command_fit(msg):
    cmd_list = SETTING["commands"]
    f = False
    split = str(msg).split()
    if split and split[0] in cmd_list:
        if split[0] == "/quit":
            exit(0)
        if split[0] == "/thinking":
            f = True
            SETTING["thinking"] = not SETTING["thinking"]
            save_setting(thinking=SETTING["thinking"])
            payload["chat_template_kwargs"]["enable_thinking"] = SETTING["thinking"]
            print(f"thinking: {SETTING['thinking']}")
        if split[0] == "/model":
            f = True
            print(f"model: {SETTING['model']}")
    return f

try:
    sys.stdout.write(f"{interface.CYAN}{banner}\n\n-by firlance.\n\n{interface.RESET}")
    sys.stdout.flush
    while True:
        sys.stdout.write(f"{interface.GREEN}<user>: {interface.RESET}")
        sys.stdout.flush()
        mes = str(input())
        f = command_fit(mes)
        if f: continue
        response = chat(mes)
        sys.stdout.write(f"\n{interface.DIM}{response["reasoning"]}{interface.RESET}\n")
        sys.stdout.flush()
        sys.stdout.write(f"{interface.CYAN}<bot>: {interface.RESET}")
        cs.print(Markdown(response["content"]))
        sys.stdout.flush()
except (EOFError, KeyboardInterrupt):
    print("\nbye")