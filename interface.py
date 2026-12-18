import os,threading,shutil,sys,random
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
