import os,threading
import sys
import time
from settings import get_setting
from rich.console import Console
from rich.markdown import Markdown
import random
if os.name == "nt":
    os.system("")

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
messages = ["'Cho doi la hanh phuc' - A quote.", "I am thinking hard.", "Doing stuff."]
debounce = 0
playing = False
_t = None
cur_mess = messages[1]
def _loop():
    global debounce,cur_mess
    idx = 0
    debounce = 0
    cur_mess = ""
    sys.stdout.write(HIDE_CURSOR)
    sys.stdout.flush()
    while playing:
        if debounce <= 0:
            cur_mess = random.choice(messages)
            debounce = random.randint(10, 20)
        sys.stdout.write(f"\r{CYAN}{frame[idx]}{RESET}\n\r{DIM}{cur_mess}{RESET}")
        sys.stdout.flush()
        idx = (idx + 1) % len(frame)
        debounce -= 1
        time.sleep(0.2)
        sys.stdout.write(f"\r{CLEAR_LINE}\033[1A\r{CLEAR_LINE}")
    sys.stdout.write(SHOW_CURSOR)
    sys.stdout.flush()

def play_animation():
    global playing, _t
    if not get_setting().get("animation", True) or playing:
        return
    playing = True
    _t = threading.Thread(target=_loop, daemon=True)
    _t.start()

def stop_animation():
    global playing
    playing = False
    if _t:
        _t.join()
